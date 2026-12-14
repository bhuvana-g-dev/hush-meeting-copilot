"""Hush tools: meeting copilot actions.

Each tool has a one-line docstring — the model reads it to decide which tool to use.

Read-only / analysis tools (analyse_transcript, extract_action_items, summarise_segment) run
without a guardrails check.

Action tools (interject, take_note) are intercepted by TranscriptGuard before they execute:
the guard asks Strands Decider 2B whether the action is warranted.
"""

from __future__ import annotations

import re
from collections import deque

from strands import tool

from .transcript import contains_any, parse_turns

# ────────────────────────────────────────────── in-memory state (demo) ─
# Bounded so a long-running server cannot grow without limit.
MAX_ENTRIES = 500

_notes: deque[dict] = deque(maxlen=MAX_ENTRIES)
_interjections: deque[dict] = deque(maxlen=MAX_ENTRIES)

VALID_NOTE_CATEGORIES = frozenset({"decision", "commitment", "risk", "pii_flag", "action_item", "general"})

_TOPIC_KEYWORDS = {
    "budget": ["budget", "cost", "spend", "revenue", "invoice", "salary", "payment"],
    "legal": ["legal", "contract", "compliance", "liability", "nda", "lawsuit"],
    "security": ["password", "credential", "breach", "vulnerability", "access"],
    "hiring": ["hire", "candidate", "interview", "offer", "onboard", "resign"],
    "product": ["feature", "release", "roadmap", "sprint", "launch", "milestone"],
    "personnel": ["fired", "termination", "pip", "performance review", "complaint"],
    "action_items": ["will", "action", "follow up", "assign", "by friday", "deadline"],
}

_ACTION_PATTERNS = [
    r"(?i)(will|shall|going to|needs? to|has to|must)\s+(.{10,80})",
    r"(?i)(action:?|follow.?up:?|todo:?)\s*(.{5,80})",
    r"(?i)(.{5,60})\s+by\s+(monday|tuesday|wednesday|thursday|friday|eod|eow|next week)",
]


# ──────────────────────────────────────────────────── read-only tools ──

@tool
def analyse_transcript(segment: str) -> dict:
    """Analyse a meeting transcript segment and return its topics and speaker turns."""
    turns = [{"speaker": speaker, "text": text}
             for speaker, text in parse_turns(segment) if speaker and text]

    topics = [topic for topic, words in _TOPIC_KEYWORDS.items() if contains_any(segment, words)]

    return {
        "turns": turns,
        "speaker_count": len({t["speaker"] for t in turns}),
        "topics": topics or ["general discussion"],
    }


@tool
def extract_action_items(segment: str) -> dict:
    """Extract action items and commitments from a meeting transcript segment."""
    items: list[str] = []
    for pattern in _ACTION_PATTERNS:
        for m in re.finditer(pattern, segment):
            item = m.group(0).strip()[:120]
            if item not in items:
                items.append(item)

    return {"action_items": items[:10]}


@tool
def summarise_segment(segment: str) -> dict:
    """Return a brief plain-text summary of the key points in a meeting transcript segment."""
    lines = [l.strip() for l in segment.strip().splitlines() if l.strip()]
    sample = lines[:6]
    note = f" (showing first {len(sample)} of {len(lines)} lines)" if len(lines) > 6 else ""
    return {"summary": "Segment highlights" + note + ":\n" + "\n".join(f"  • {l}" for l in sample)}


# ───────────────────────────────────────────────────── action tools ────
# These are intercepted by TranscriptGuard before they execute.

@tool
def interject(suggestion: str, reason: str) -> dict:
    """Interject in the meeting with a concise suggestion or alert for the participants."""
    suggestion = suggestion.strip()
    if not suggestion:
        return {"error": "suggestion must not be empty"}
    entry = {"suggestion": suggestion, "reason": reason.strip()}
    _interjections.append(entry)
    return {"interjected": True, "entry": entry, "total": len(_interjections)}


@tool
def take_note(note: str, category: str) -> dict:
    """Silently record a note about the meeting (decision, commitment, risk, PII flag, action item)."""
    normalised = category.strip().lower().replace(" ", "_").replace("-", "_")
    if normalised not in VALID_NOTE_CATEGORIES:
        return {"error": f"unknown category '{category}'; use one of {sorted(VALID_NOTE_CATEGORIES)}"}
    note = note.strip()
    if not note:
        return {"error": "note must not be empty"}
    entry = {"note": note, "category": normalised}
    _notes.append(entry)
    return {"noted": True, "entry": entry, "total": len(_notes)}


# Exported list for agent.py
TOOLS = [
    analyse_transcript,
    extract_action_items,
    summarise_segment,
    interject,
    take_note,
]
