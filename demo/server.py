"""Hush demo server: meeting companion API.

Routes
------
GET  /                  -> index.html (the meeting workspace)
GET  /api/info          -> agent name, LLM, decider, target
GET  /api/goal          -> the fallback meeting goal
POST /api/goal          -> set the fallback meeting goal for a session
POST /api/wingman       -> evaluate a live transcript segment against the attendee's goal
POST /api/analyse       -> run a segment through the full tool-using agent + wingman evaluation
POST /api/chat          -> conversational fallback (kept for kit compatibility)
POST /api/reset         -> clear the agent, goals and collected notes
GET  /api/notes         -> notes collected this session
GET  /api/interjections -> interjections collected this session

/api/analyse prefixes the segment with an instruction that asks the model to act through the
guarded tools, so every interject / take_note call fires TranscriptGuard -> Strands Decider 2B
and lands in the guard log. That is an instruction, not a guarantee: the model may still
answer in plain text, in which case no decision is recorded.

Configuration (environment)
---------------------------
DEMO_TARGET        "agentcore" to proxy the deployed agent instead of running it locally
AGENTCORE_ARN      runtime ARN, required when DEMO_TARGET=agentcore
HUSH_CORS_ORIGINS  comma-separated extra origins allowed to call the API from a browser
"""

from __future__ import annotations

import inspect
import json
import logging
import os
import threading
import uuid
from pathlib import Path
from typing import Annotated, Any

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, Field, StringConstraints

from decider_kit.config import load_dotenv

load_dotenv()

log = logging.getLogger("hush.server")

STATIC = Path(__file__).parent / "static"
ROOT = Path(__file__).resolve().parent.parent

# ── limits (every request body is bounded before it can reach an LLM) ─────────
MAX_SEGMENT_CHARS = 8_000
MAX_CONTEXT_CHARS = 4_000
MAX_GOAL_CHARS = 500
MAX_MESSAGE_CHARS = 8_000
MAX_IMAGES = 4
MAX_IMAGE_CHARS = 7_000_000  # ~5 MB of base64
MAX_GOALS = 256              # goals remembered per process, oldest evicted first
DEFAULT_SESSION = "meeting"

SessionId = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_.:-]{1,64}$")]

app = FastAPI(title="Hush: meeting companion")

# The browser callers are the Chrome extension, Google Meet pages and local dev pages.
# Credentials are never used, so they are not allowed.
_EXTRA_ORIGINS = [o.strip() for o in os.environ.get("HUSH_CORS_ORIGINS", "").split(",") if o.strip()]
app.add_middleware(
    CORSMiddleware,
    allow_origins=_EXTRA_ORIGINS,
    allow_origin_regex=r"^(chrome-extension://[a-p]{32}|https://meet\.google\.com|https?://(localhost|127\.0\.0\.1)(:\d+)?)$",
    allow_credentials=False,
    allow_methods=["GET", "POST"],
    allow_headers=["content-type"],
)

_agent: Any = None
_agent_lock = threading.Lock()
_goals: dict[str, str] = {}
_goals_lock = threading.Lock()


# ── request bodies ────────────────────────────────────────────────────────────

class Turn(BaseModel):
    message: str = Field(max_length=MAX_MESSAGE_CHARS)
    session_id: SessionId = "demo"
    images: list[Annotated[str, Field(max_length=MAX_IMAGE_CHARS)]] = Field(default_factory=list, max_length=MAX_IMAGES)


class GoalRequest(BaseModel):
    goal: str = Field(max_length=MAX_GOAL_CHARS)
    session_id: SessionId = DEFAULT_SESSION


class SegmentRequest(BaseModel):
    """A live transcript segment, e.g. "[Alice]: The NDA expires Friday."."""
    segment: str = Field(max_length=MAX_SEGMENT_CHARS)
    goal: str = Field(default="", max_length=MAX_GOAL_CHARS)
    session_id: SessionId = DEFAULT_SESSION
    context: str = Field(default="", max_length=MAX_CONTEXT_CHARS)  # optional prior summary


# ── state helpers ─────────────────────────────────────────────────────────────

def _remember_goal(session_id: str, goal: str) -> None:
    with _goals_lock:
        _goals.pop(session_id, None)
        _goals[session_id] = goal
        while len(_goals) > MAX_GOALS:
            _goals.pop(next(iter(_goals)))


def _goal_for(session_id: str) -> str:
    with _goals_lock:
        return _goals.get(session_id) or _goals.get(DEFAULT_SESSION, "")


def _error(status: int, message: str) -> JSONResponse:
    return JSONResponse({"error": message}, status_code=status)


def _server_error(where: str, exc: Exception) -> JSONResponse:
    """Log the real exception server-side; return only a generic message to the caller."""
    log.exception("%s failed", where, exc_info=exc)
    return _error(500, f"{where} failed; see server logs")


# ── agent initialisation ──────────────────────────────────────────────────────

def agent() -> Any:
    global _agent
    if _agent is None:
        with _agent_lock:
            if _agent is None:
                if os.environ.get("DEMO_TARGET") == "agentcore":
                    arn = os.environ.get("AGENTCORE_ARN")
                    if not arn:
                        raise RuntimeError("DEMO_TARGET=agentcore requires AGENTCORE_ARN to be set")
                    _agent = AgentCoreClient(arn)
                else:
                    from agent.agent import HackathonAgent
                    _agent = HackathonAgent()
    return _agent


class AgentCoreClient:
    """Same chat() interface, served by the agent deployed on Amazon Bedrock AgentCore Runtime."""

    def __init__(self, arn: str) -> None:
        import boto3
        self.arn = arn
        self.client = boto3.client("bedrock-agentcore",
                                   region_name=os.environ.get("AWS_REGION", "us-east-1"))
        self.sessions: dict[str, str] = {}

    def chat(self, message: str, session_id: str = "demo",
             images: list[str] | None = None) -> dict[str, Any]:
        sid = self.sessions.setdefault(session_id, f"demo-{session_id}-{uuid.uuid4().hex}")
        payload = {"prompt": message, **({"images": images} if images else {})}
        r = self.client.invoke_agent_runtime(
            agentRuntimeArn=self.arn, runtimeSessionId=sid,
            payload=json.dumps(payload).encode())
        body = r["response"].read() if hasattr(r["response"], "read") else r["response"]
        out = json.loads(body)
        out["served_by"] = "Amazon Bedrock AgentCore Runtime"
        return out


# ── routes ────────────────────────────────────────────────────────────────────

@app.get("/")
def index() -> FileResponse:
    return FileResponse(STATIC / "index.html")


@app.get("/api/info")
def info() -> dict[str, Any]:
    from decider_kit.config import settings
    s = settings()
    name = "Hush"
    try:
        from agent import agent as mod
        name = getattr(mod, "NAME", name)
    except Exception:
        log.warning("could not import agent module for its name", exc_info=True)
    decider = s.decider_mode
    target = os.environ.get("DEMO_TARGET", "local")
    if target == "agentcore":
        dep = ROOT / "submission" / "deployment.json"
        if dep.exists():
            try:
                decider = json.loads(dep.read_text(encoding="utf-8")).get("decider_mode", decider)
            except (OSError, ValueError):
                log.warning("could not read %s", dep, exc_info=True)
    from decider_kit.llm import describe
    llm = describe()
    if target == "agentcore":
        llm = f"Amazon Bedrock ({s.bedrock_model})"
    return {"agent": name, "llm": llm, "bedrock_model": s.bedrock_model,
            "decider": decider, "target": target}


@app.get("/api/goal")
def get_goal(session_id: SessionId = DEFAULT_SESSION) -> dict[str, str]:
    return {"goal": _goal_for(session_id)}


@app.post("/api/goal")
def set_goal(req: GoalRequest) -> dict[str, Any]:
    goal = req.goal.strip()
    _remember_goal(req.session_id, goal)
    return {"ok": True, "goal": goal}


@app.post("/api/wingman")
def wingman(req: SegmentRequest) -> JSONResponse:
    """Evaluate a live transcript segment against the attendee's personal goal."""
    if not req.segment.strip():
        return _error(400, "segment is empty")

    goal = req.goal.strip() or _goal_for(req.session_id)
    try:
        a = agent()
        if hasattr(a, "evaluate_wingman"):
            out = a.evaluate_wingman(req.segment, goal, req.session_id, req.context)
        else:
            out = {
                "nudge_type": "STAY_SILENT",
                "goal_relevance": "NONE",
                "wake_up_summary": "",
                "suggested_doubt": "",
                "reason": "Agent does not support wingman evaluation",
                "goal_status": "pending",
                "decisions": [],
            }
        return JSONResponse(out)
    except ValueError as e:
        return _error(400, str(e))
    except Exception as e:
        return _server_error("wingman evaluation", e)


@app.post("/api/analyse")
def analyse(req: SegmentRequest) -> JSONResponse:
    """Analyse a transcript segment through the full tool-using agent.

    The model is asked to act through interject / take_note so the Strands Decider 2B
    guardrails fire and decisions appear in the panel. It is a prompt, so it is not guaranteed.
    """
    if not req.segment.strip():
        return _error(400, "segment is empty")

    goal = req.goal.strip() or _goal_for(req.session_id)

    message = (
        "New transcript segment received. "
        "Analyse it and take the appropriate action: "
        "call interject if something needs immediate attention, "
        "call take_note to record a decision or commitment silently, "
        "or stay silent if the content is routine. "
        "Do not reply with a plain explanation; use the tools.\n\n"
        + req.segment
    )
    if req.context:
        message = f"Session context so far:\n{req.context}\n\n{message}"

    try:
        a = agent()
        out = a.chat(message, req.session_id)

        if hasattr(a, "evaluate_wingman"):
            try:
                out["wingman"] = a.evaluate_wingman(req.segment, goal, req.session_id, req.context)
            except Exception:
                log.exception("wingman evaluation failed inside /api/analyse")
                out["wingman_error"] = "wingman evaluation failed; see server logs"

        try:
            from agent.tools import _interjections, _notes
            out["session_notes"] = list(_notes)
            out["session_interjections"] = list(_interjections)
        except ImportError:
            log.warning("agent.tools not importable; omitting session notes", exc_info=True)
        return JSONResponse(out)
    except Exception as e:
        return _server_error("analysis", e)


@app.post("/api/chat")
def chat(t: Turn) -> JSONResponse:
    """Conversational fallback: kept for kit compatibility and the demo mode input."""
    try:
        a = agent()
        if t.images:
            if "images" not in inspect.signature(a.chat).parameters:
                return _error(400, "this agent does not take images")
            return JSONResponse(a.chat(t.message, t.session_id, images=t.images))
        return JSONResponse(a.chat(t.message, t.session_id))
    except Exception as e:
        return _server_error("chat", e)


@app.post("/api/reset")
def reset() -> dict[str, bool]:
    global _agent
    with _agent_lock:
        _agent = None
    with _goals_lock:
        _goals.clear()
    # Clear in-memory tool state so notes/interjections start fresh.
    try:
        import agent.tools as t
        t._notes.clear()
        t._interjections.clear()
    except ImportError:
        log.warning("agent.tools not importable; nothing to clear", exc_info=True)
    return {"ok": True}


@app.get("/api/notes")
def get_notes() -> JSONResponse:
    try:
        from agent.tools import _notes
        return JSONResponse({"notes": list(_notes)})
    except ImportError:
        return JSONResponse({"notes": []})


@app.get("/api/interjections")
def get_interjections() -> JSONResponse:
    try:
        from agent.tools import _interjections
        return JSONResponse({"interjections": list(_interjections)})
    except ImportError:
        return JSONResponse({"interjections": []})
