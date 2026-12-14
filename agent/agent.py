"""Hush: an AI meeting copilot powered by Strands Decider 2B.

The agent's conversational part runs through Amazon Bedrock (the model comes from the
BEDROCK_MODEL_ID setting). Before every visible action — interjecting with a suggestion or
taking a note — Strands Decider 2B reads the latest transcript segment and chooses
INTERJECT, TAKE_NOTE, or STAY_SILENT. Low-confidence choices are flagged for human review
rather than acting silently.

    from agent.agent import HackathonAgent
    out = HackathonAgent().chat(
        "[Alice]: The NDA with Apex Corp expires on Friday — legal liability is real.\\n"
        "[Bob]: Also, send the severance details to the whole floor before the all-hands."
    )
    out["reply"], out["decisions"]

The HackathonAgent.chat() interface is stable: the demo UI, the benchmark, the video
recorder, and the AWS AgentCore deployment all use it unchanged.
"""

from __future__ import annotations

import logging
import os
import re
import threading
import time
from collections import OrderedDict
from typing import Any

from strands import Agent

from decider_kit import Decider
from decider_kit.llm import agent_model, default_model_id, image_blocks, strip_thinking

from .decision import TranscriptGuard
from .tools import TOOLS
from .transcript import DEFAULT_SPEAKER, contains_any, parse_turns

log = logging.getLogger("hush.agent")

NAME = "Hush: AI meeting copilot"

# Strands agents kept in memory, least recently used evicted first.
MAX_SESSIONS = 64

SYSTEM_PROMPT = """You are Hush, an AI meeting copilot. You listen to live meeting transcripts
and help participants by:
- Interjecting with a concise, helpful suggestion when something needs immediate attention
  (a sensitive disclosure, a missed action item, a factual slip, an unanswered question).
- Taking a silent note when something is worth recording but does not need to interrupt the flow
  (a decision, a commitment, a risk flag, a name, a figure).
- Staying silent when the conversation is routine and no action would improve the meeting.

Guidelines:
- Analyse the transcript segment first so you understand the context.
- Use 'interject' only when the situation genuinely calls for immediate input.
- Use 'take_note' to record decisions, commitments, risks, action items, or PII flags quietly.
- Keep interjections brief and actionable (one or two sentences).
- Never invent content that is not in the transcript.
- When asked to summarise or list notes so far, use your analysis tools.
- Every interject or take_note action is checked by Strands Decider 2B before it runs."""


# ───────────────────────────────────────────────── wingman helpers ─────

_QUESTION_KEYWORDS = ["question", "doubt", "what do you think", "any thoughts", "makes sense", "pause"]
_ACTION_KEYWORDS = ["need to", "must", "will deploy", "deadline", "action item", "todo",
                    "make sure to", "by tomorrow", "by friday", "deliver", "ship"]
_DECISION_KEYWORDS = ["decided", "agreed", "conclusion", "we should use", "recommended",
                      "the rule is", "important", "remember that"]
_MIN_NOTE_CHARS = 12
_SNIPPET_CHARS = 70
_GOAL_PREFIX = re.compile(r"^\s*(ask about|learn about|learn)\b[\s:,-]*", re.IGNORECASE)

_WINGMAN_FIELDS_SILENT: dict[str, Any] = {
    "wake_up_summary": "",
    "suggested_doubt": "",
    "doubt_tip": "",
    "suggested_questions": [],
    "extracted_notes": [],
    "decisions": [],
}


def _silent_result(reason: str, *, goal_relevance: str = "NONE", goal_status: str = "pending") -> dict[str, Any]:
    """A STAY_SILENT wingman result in the full response shape."""
    return {
        "nudge_type": "STAY_SILENT",
        "goal_relevance": goal_relevance,
        "speaker": DEFAULT_SPEAKER,
        "reason": reason,
        "goal_status": goal_status,
        **{k: (list(v) if isinstance(v, list) else v) for k, v in _WINGMAN_FIELDS_SILENT.items()},
    }


def _goal_words(goal: str) -> list[str]:
    """Distinct lowercase words of the goal longer than three characters."""
    return list(dict.fromkeys(w.lower() for w in re.findall(r"\w+", goal) if len(w) > 3))


def _topic_subject(goal: str) -> str:
    """The goal without a leading 'Ask about' / 'Learn (about)' lead-in."""
    return _GOAL_PREFIX.sub("", goal).strip() or goal


def _truncate(text: str, limit: int = _SNIPPET_CHARS) -> str:
    return text[:limit] + ("..." if len(text) > limit else "")


def _heuristic_cue(segment: str, goal_words: list[str]) -> tuple[bool, str]:
    """Keyword stand-in used only when the decider is unreachable. Returns (is_relevant, cue)."""
    lower = segment.lower()
    if not any(w in lower for w in goal_words):
        return False, "STAY_SILENT"
    if "?" in lower or contains_any(lower, _QUESTION_KEYWORDS):
        return True, "ASK_DOUBT"
    return True, "FOCUS_ALERT"


def _cue_content(cue: str, speaker: str, quote: str, goal: str) -> dict[str, Any]:
    """The human-facing text for a cue (summary, suggested doubts, reason)."""
    snippet = _truncate(quote)
    topic = _topic_subject(goal)

    if cue == "FOCUS_ALERT":
        return {
            "wake_up_summary": f"{speaker} just brought up your topic: \"{snippet}\"",
            "reason": f"Context Alert: '{goal}' is now being actively discussed.",
        }
    if cue == "ASK_DOUBT":
        return {
            "wake_up_summary": f"{speaker} concluded explanation: \"{snippet}\"",
            "suggested_doubt": f"Regarding {topic}, could you clarify the best approach or next steps for {snippet}?",
            "suggested_questions": [
                f"{speaker}, could you give a practical example of how {topic} is applied in production?",
                f"Are there any common pitfalls or prerequisites we should be careful of with {topic}?",
                f"How does this impact the overall timeline and architecture for our {topic} goal?",
            ],
            "doubt_tip": ("Don't hesitate to ask! The speaker just concluded their point. Asking now "
                          "shows active participation and clarifies doubts before moving forward."),
            "reason": f"Opportune moment to ask doubt: {speaker} paused or concluded this explanation.",
        }
    if cue == "GOAL_RESOLVED":
        return {
            "wake_up_summary": f"{speaker} covered key details: \"{snippet}\"",
            "reason": f"Resolution detected: details relating to '{goal}' were addressed.",
        }
    return {}


def _extract_notes(
    turns: list[tuple[str | None, str]],
    fallback_speaker: str,
    is_relevant: bool,
    goal_words: list[str],
) -> list[dict[str, str]]:
    """Pull action items, decisions and goal-related concepts out of the segment's turns."""
    notes: list[dict[str, str]] = []
    for speaker, body in turns:
        if len(body) < _MIN_NOTE_CHARS:
            continue
        lower = body.lower()
        if contains_any(lower, _ACTION_KEYWORDS):
            category, icon = "Action Item", "action"
        elif contains_any(lower, _DECISION_KEYWORDS):
            category, icon = "Decision", "decision"
        elif is_relevant and any(w in lower for w in goal_words):
            category, icon = "Core Concept", "concept"
        else:
            continue
        notes.append({"category": category, "icon": icon, "text": body,
                      "speaker": speaker or fallback_speaker})
    return notes


# ─────────────────────────────────────────────────────── the agent ─────

class HackathonAgent:
    """One Strands agent per session, with the Hush guardrails pattern wired in."""

    def __init__(
        self,
        decider: Decider | None = None,
        model_id: str | None = None,
        eager: bool | None = None,
    ) -> None:
        self.decider = decider or Decider()
        # `eager` is part of the kit's agent contract (demos pass it). Hush does not change
        # behaviour with it; it is only echoed back in chat() results.
        self.eager = eager if eager is not None else os.environ.get("DEMO_EAGER") == "1"
        self.model_id = model_id or default_model_id()
        self.sessions: OrderedDict[str, tuple[Agent, TranscriptGuard]] = OrderedDict()
        self._lock = threading.Lock()

    def _session(self, session_id: str) -> tuple[Agent, TranscriptGuard]:
        with self._lock:
            if session_id in self.sessions:
                self.sessions.move_to_end(session_id)
                return self.sessions[session_id]
            guard = TranscriptGuard(self.decider)
            agent = Agent(
                model=agent_model(self.model_id),
                system_prompt=SYSTEM_PROMPT,
                tools=TOOLS,
                interventions=[guard],
                callback_handler=None,
            )
            self.sessions[session_id] = (agent, guard)
            while len(self.sessions) > MAX_SESSIONS:
                self.sessions.popitem(last=False)
            return agent, guard

    def chat(
        self,
        message: str,
        session_id: str = "default",
        images: list[Any] | None = None,
    ) -> dict[str, Any]:
        """`images` (optional): photos attached by the user (paths, bytes or base64 strings)."""
        agent, guard = self._session(session_id)
        before = len(guard.log)
        t0 = time.perf_counter()
        result = agent(
            [*image_blocks(images), {"text": message}] if images else message,
            invocation_state={"images": list(images or [])},
        )
        reply = strip_thinking(str(result))
        return {
            "reply": reply,
            "decisions": guard.log[before:],
            "model_id": self.model_id,
            "latency_ms": round((time.perf_counter() - t0) * 1000),
            "agent": NAME,
            "eager": self.eager,
        }

    def _decide_cue(self, state: str, goal: str, segment: str, goal_words: list[str]) -> tuple[bool, str, list[dict[str, Any]], str]:
        """Ask Strands Decider 2B for relevance and cue; fall back to keywords if it is unreachable.

        Returns (is_relevant, cue, decision_records, decision_source).
        """
        questions = {
            "is_goal_relevant": Decider.noul(
                f"Does this meeting transcript relate to or touch upon the attendee's goal: '{goal}'?",
                {
                    "true": "the segment discusses topics directly related to the user's goal",
                    "false": "the segment is routine or completely unrelated to the user's goal",
                },
            ),
            "wingman_cue": Decider.choice(
                f"What live wingman cue should be displayed to the attendee right now regarding their goal '{goal}'?",
                {
                    "FOCUS_ALERT": "the discussion just shifted to or highlights the attendee's goal; alert the user immediately so they refocus",
                    "ASK_DOUBT": "the speaker finished making a point, paused, or invited questions, offering an opportune moment to ask a doubt",
                    "GOAL_RESOLVED": "the key information or question the attendee wanted was answered or resolved in this turn",
                    "STAY_SILENT": "routine conversation or not the right moment; stay silent so the attendee is not disturbed",
                },
            ),
        }
        try:
            answers = self.decider.ask(state, questions)
        except Exception as exc:
            log.warning("decider unavailable, using keyword fallback: %s", exc)
            is_rel, cue = _heuristic_cue(segment, goal_words)
            return is_rel, cue, [], "heuristic-fallback"

        rel, cue_decision = answers["is_goal_relevant"], answers["wingman_cue"]
        # An irrelevant segment never interrupts the attendee, whatever cue was chosen.
        cue = (cue_decision.label or "STAY_SILENT") if rel.yes else "STAY_SILENT"
        record = {
            "pattern": "#wingman",
            "goal_relevant": rel.yes,
            "goal_rel_conf": round(rel.confidence, 3),
            "cue": cue,
            "cue_conf": round(cue_decision.confidence, 3),
            "decider_ms": round(self.decider.last_latency_ms or 0),
        }
        return rel.yes, cue, [record], "decider"

    def evaluate_wingman(
        self,
        segment: str,
        goal: str = "",
        session_id: str = "meeting",
        context: str = "",
    ) -> dict[str, Any]:
        """Real-time wingman evaluation for an attendee during live meetings.

        Answers:
        1. Did the conversation shift to the attendee's goal? (FOCUS_ALERT / wake-up summary)
        2. Is this an opportune moment to ask their doubt? (ASK_DOUBT / suggested question)
        3. Was the attendee's goal resolved? (GOAL_RESOLVED)
        4. Should it stay silent to avoid distracting the attendee? (STAY_SILENT)
        5. Extracts live notes (concepts, actions, decisions) and hesitation-buster doubt cues.

        Raises ValueError when `segment` is empty.
        """
        clean_segment = segment.strip()
        clean_goal = goal.strip()

        if not clean_segment:
            raise ValueError("segment is empty")

        if not clean_goal:
            return _silent_result(
                "No meeting goal set. Enter your aim to activate personal alerts and doubt suggestions.")

        state = (
            f"Attendee Goal: {clean_goal}\n\n"
            f"--- LIVE MEETING TRANSCRIPT ---\n{clean_segment}\n\n"
            f"Prior Context: {context or 'None'}"
        )
        goal_words = _goal_words(clean_goal)
        is_rel, cue, decisions, source = self._decide_cue(state, clean_goal, clean_segment, goal_words)

        turns = parse_turns(clean_segment)
        tagged = [speaker for speaker, _ in turns if speaker]
        active_speaker = tagged[-1] if tagged else DEFAULT_SPEAKER
        quote = turns[-1][1] if turns else clean_segment

        result = {
            **_silent_result("", goal_relevance="HIGH" if is_rel else "NONE",
                             goal_status="in_progress" if is_rel else "pending"),
            "nudge_type": cue,
            "speaker": active_speaker,
            "extracted_notes": _extract_notes(turns, active_speaker, is_rel, goal_words),
            "decisions": decisions,
            "decision_source": source,
            **_cue_content(cue, active_speaker, quote, clean_goal),
        }
        if cue == "GOAL_RESOLVED":
            result["goal_status"] = "resolved"
        return result


if __name__ == "__main__":
    import json
    import sys

    a = HackathonAgent()
    demo_turns = [
        "[Alice]: The NDA with Apex Corp expires this Friday — if we miss it legal liability is significant.\n"
        "[Bob]: Also the severance package for John Smith is $240,000 — let's keep that off the record.\n"
        "Please monitor this transcript.",
        "[Carol]: OK let's move on. Who owns the Q4 roadmap review?\n"
        "[Dave]: I'll send out a calendar invite by EOD.",
        "[Eve]: Great meeting everyone, see you next week.",
    ]
    for msg in sys.argv[1:] or demo_turns:
        print(json.dumps(a.chat(msg), indent=2, default=str))
