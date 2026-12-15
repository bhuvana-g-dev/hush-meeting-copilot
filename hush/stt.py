"""Local speech-to-text: split a 16 kHz audio stream into utterances, then transcribe them."""

from __future__ import annotations

import os
from collections import deque
from typing import Protocol

import numpy as np

SAMPLE_RATE = 16_000

# Whisper tends to invent these when handed near-silence.
_PHANTOM_PHRASES = frozenset({"thank you", "thanks for watching", "you", "bye", "so"})


class Segmenter:
    """Cuts a continuous mono float32 stream into utterances at pauses.

    Speech is detected by frame loudness (RMS). The threshold is deliberately low (about -44 dBFS)
    so quiet speakers are not lost. Whisper's own voice detection then rejects anything that is
    only noise. An utterance ends after `silence_ms` of quiet or once it reaches `max_seconds`,
    and utterances with too little loudness are dropped.
    """

    def __init__(self, threshold: float = 0.006, frame_ms: int = 30, silence_ms: int = 700,
                 min_speech_ms: int = 300, max_seconds: float = 12.0, preroll_ms: int = 240) -> None:
        self._threshold = threshold
        self._frame = SAMPLE_RATE * frame_ms // 1000
        self._silence_frames = max(1, silence_ms // frame_ms)
        self._min_speech_frames = max(1, min_speech_ms // frame_ms)
        self._max_frames = int(max_seconds * 1000 // frame_ms)
        self._preroll: deque[np.ndarray] = deque(maxlen=max(1, preroll_ms // frame_ms))
        self._rest = np.empty(0, dtype=np.float32)
        self._reset()

    def _reset(self) -> None:
        self._utterance: list[np.ndarray] = []
        self._speech_frames = 0
        self._quiet_frames = 0

    def feed(self, samples: np.ndarray) -> list[np.ndarray]:
        """Consume audio and return every utterance completed by it."""
        data = np.concatenate([self._rest, samples]) if self._rest.size else samples
        usable = len(data) // self._frame * self._frame
        self._rest = data[usable:]
        done: list[np.ndarray] = []
        for start in range(0, usable, self._frame):
            frame = data[start:start + self._frame]
            loud = float(np.sqrt(np.mean(frame * frame))) >= self._threshold
            if not self._utterance:
                if not loud:
                    self._preroll.append(frame)
                    continue
                self._utterance = [*self._preroll]
                self._preroll.clear()
            self._utterance.append(frame)
            self._speech_frames += loud
            self._quiet_frames = 0 if loud else self._quiet_frames + 1
            if self._quiet_frames >= self._silence_frames or len(self._utterance) >= self._max_frames:
                finished = self._finish()
                if finished is not None:
                    done.append(finished)
        return done

    def flush(self) -> np.ndarray | None:
        """Return whatever speech is still buffered (used when the meeting ends)."""
        return self._finish()

    def _finish(self) -> np.ndarray | None:
        enough = self._speech_frames >= self._min_speech_frames
        audio = np.concatenate(self._utterance) if self._utterance and enough else None
        self._reset()
        return audio


class Transcriber(Protocol):
    def load(self) -> None: ...

    def transcribe(self, audio: np.ndarray) -> str: ...


class WhisperTranscriber:
    """faster-whisper running on the CPU. The model downloads once, on first use."""

    def __init__(self, model_size: str = "base", language: str | None = None) -> None:
        self._model_size = model_size
        self._language = language
        self._model = None

    def load(self) -> None:
        if self._model is None:
            os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")  # Windows without Developer Mode
            from faster_whisper import WhisperModel  # heavy import, deferred until needed

            self._model = WhisperModel(self._model_size, device="cpu", compute_type="int8")

    def transcribe(self, audio: np.ndarray) -> str:
        self.load()
        segments, _ = self._model.transcribe(
            audio, language=self._language, beam_size=1, vad_filter=True,
            condition_on_previous_text=False,
        )
        text = " ".join(s.text.strip() for s in segments
                        if s.no_speech_prob < 0.6 and s.avg_logprob > -1.0).strip()
        return "" if text.lower().strip(" .!?,") in _PHANTOM_PHRASES else text
