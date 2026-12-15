"""Web server: serves the UI and runs one live Meeting per WebSocket connection.

Protocol (JSON text frames unless noted)
  client -> server
    {"type": "start", "goal": str, "name": str}   begin a meeting
    {"type": "goal", "goal": str, "name": str}    change goal or name mid-meeting
    {"type": "segment", "text": str}              a typed line, handled like transcribed speech
    {"type": "stop"}                              end the meeting and request the write-up
    <binary frame>                                16 kHz mono signed 16-bit little-endian audio
  server -> client
    {"type": "status", "stt": "loading"|"ready"|"error", "detail": str, "llm": str}
    {"type": "transcript", "time": str, "text": str}
    {"type": "insight", "nudge": {...}|null, "notes": [...]}
    {"type": "refine", "question": str}           a better suggested question for the last nudge
    {"type": "summary", "markdown": str}
"""

from __future__ import annotations

import asyncio
import json
import logging
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlparse

import numpy as np
from fastapi import FastAPI, WebSocket
from fastapi.staticfiles import StaticFiles
from starlette.websockets import WebSocketDisconnect

from .config import Settings, load_settings
from .llm import Ollama
from .session import Session
from .stt import Segmenter, Transcriber, WhisperTranscriber

log = logging.getLogger("hush.server")

STATIC = Path(__file__).parent / "static"
MAX_TEXT = 2000
MAX_GOAL = 300
MAX_QUEUE = 50


class Engine:
    """Models shared by every meeting. The speech model loads once, on first use."""

    def __init__(self, transcriber: Transcriber, llm: Ollama | None) -> None:
        self.transcriber = transcriber
        self.llm = llm
        self._lock = asyncio.Lock()
        self._loaded = False

    async def ensure_loaded(self) -> str | None:
        """Load the speech model. Returns an error message, or None on success."""
        async with self._lock:
            if self._loaded:
                return None
            try:
                await asyncio.get_running_loop().run_in_executor(None, self.transcriber.load)
            except Exception as exc:  # noqa: BLE001 - surface any load failure to the user
                log.exception("speech model failed to load")
                return f"Could not load the speech model: {exc}"
            self._loaded = True
            return None


class Meeting:
    def __init__(self, ws: WebSocket, engine: Engine) -> None:
        self._ws = ws
        self._engine = engine
        self._session = Session()
        self._segmenter = Segmenter()
        self._queue: asyncio.Queue[np.ndarray | str] = asyncio.Queue(maxsize=MAX_QUEUE)
        self._background: set[asyncio.Task] = set()
        self._stt_error: str | None = None
        self._use_llm = False

    async def run(self) -> None:
        await self._ws.accept()
        worker = asyncio.create_task(self._work())
        try:
            while True:
                message = await self._ws.receive()
                if message["type"] == "websocket.disconnect":
                    break
                if message.get("bytes") is not None:
                    self._on_audio(message["bytes"])
                elif message.get("text") is not None:
                    await self._on_command(message["text"])
        except WebSocketDisconnect:
            pass
        finally:
            for task in (worker, *self._background):
                task.cancel()

    # -- incoming ----------------------------------------------------------------------------

    def _on_audio(self, data: bytes) -> None:
        pcm = np.frombuffer(data[: len(data) // 2 * 2], dtype="<i2").astype(np.float32) / 32768.0
        for utterance in self._segmenter.feed(pcm):
            self._enqueue(utterance)

    async def _on_command(self, raw: str) -> None:
        try:
            command = json.loads(raw)
            kind = command["type"]
        except (ValueError, KeyError, TypeError):
            await self._send({"type": "error", "message": "Malformed message"})
            return

        if kind in ("start", "goal"):
            self._session.configure(str(command.get("goal", ""))[:MAX_GOAL].strip(),
                                    str(command.get("name", ""))[:MAX_GOAL].strip())
        elif kind == "segment":
            text = str(command.get("text", "")).strip()[:MAX_TEXT]
            if text:
                self._enqueue(text)
        elif kind == "stop":
            await self._finish()

    def _enqueue(self, item: np.ndarray | str) -> None:
        try:
            self._queue.put_nowait(item)
        except asyncio.QueueFull:
            log.warning("transcription is falling behind; dropping input")

    async def _finish(self) -> None:
        leftover = self._segmenter.flush()
        if leftover is not None:
            self._enqueue(leftover)
        await self._queue.join()
        summary = None
        if self._use_llm and self._session.lines:
            summary = await self._engine.llm.summarise([l.text for l in self._session.lines])
        await self._send({"type": "summary", "markdown": self._session.to_markdown(summary)})

    # -- background work ---------------------------------------------------------------------

    async def _work(self) -> None:
        await self._send({"type": "status", "stt": "loading", "detail": "Loading the speech model. "
                          "The first run downloads it.", "llm": "rules"})
        self._stt_error = await self._engine.ensure_loaded()
        llm = self._engine.llm
        self._use_llm = bool(llm and await llm.available())
        await self._send({"type": "status",
                          "stt": "error" if self._stt_error else "ready",
                          "detail": self._stt_error or "",
                          "llm": llm.model if self._use_llm else "rules"})
        loop = asyncio.get_running_loop()
        while True:
            item = await self._queue.get()
            try:
                if isinstance(item, str):
                    text = item
                elif self._stt_error:
                    text = ""
                else:
                    text = await loop.run_in_executor(None, self._engine.transcriber.transcribe, item)
                if text:
                    await self._hear(text)
            except Exception:  # noqa: BLE001 - one bad utterance must not end the meeting
                log.exception("failed to process an utterance")
            finally:
                self._queue.task_done()

    async def _hear(self, text: str) -> None:
        line, insight = self._session.hear(text)
        await self._send({"type": "transcript", "time": line.time, "text": line.text})
        await self._send({"type": "insight", **insight.to_dict()})
        if self._use_llm and insight.nudge and insight.nudge.question:
            self._spawn(self._refine_question(insight.nudge.kind))

    async def _refine_question(self, kind: str) -> None:
        question = await self._engine.llm.suggest_question(self._session.goal,
                                                           self._session.recent_text())
        if question:
            await self._send({"type": "refine", "question": question, "for": kind})

    def _spawn(self, coro) -> None:
        task = asyncio.create_task(coro)
        self._background.add(task)
        task.add_done_callback(self._background.discard)

    async def _send(self, payload: dict) -> None:
        try:
            await self._ws.send_json(payload)
        except (RuntimeError, WebSocketDisconnect, OSError):
            pass  # the browser went away; the receive loop will notice and clean up


def _same_origin(ws: WebSocket) -> bool:
    """Reject pages from other sites that try to drive the local server (cross-site hijacking)."""
    origin = ws.headers.get("origin")
    return origin is None or urlparse(origin).netloc == ws.headers.get("host")


def create_app(settings: Settings | None = None, transcriber: Transcriber | None = None,
               llm: Ollama | None = None) -> FastAPI:
    settings = settings or load_settings()
    transcriber = transcriber or WhisperTranscriber(settings.whisper_model, settings.whisper_language)
    if llm is None and settings.ollama_model:
        llm = Ollama(settings.ollama_url, settings.ollama_model)
    engine = Engine(transcriber, llm)

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        yield
        if llm is not None:
            await llm.aclose()

    app = FastAPI(title="Hush", lifespan=lifespan)

    @app.websocket("/ws")
    async def meeting(ws: WebSocket) -> None:
        if not _same_origin(ws):
            await ws.close(code=1008)
            return
        await Meeting(ws, engine).run()

    app.mount("/", StaticFiles(directory=STATIC, html=True), name="ui")
    return app
