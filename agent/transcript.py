"""Transcript parsing shared by the agent and its tools.

A transcript line looks like ``[Alice]: text`` (what the Chrome extension sends) or
``Alice: text``. Anything else is an untagged line with no speaker.
"""

from __future__ import annotations

import re

# Brackets are unambiguous, so the speaker may hold digits and punctuation and the colon is optional.
_BRACKETED = re.compile(r"^\s*\[(?P<speaker>[^\]\n]{1,40})\]\s*:?\s*(?P<text>.*)$")
# Without brackets, only a short run of letters (any script), spaces, dots, apostrophes or hyphens,
# followed by a colon and a space, counts as a speaker. That keeps "see you at 10:30" untagged.
_PLAIN = re.compile(r"^\s*(?P<speaker>[^\W\d_](?:[^\W\d_]|[ .'\-]){0,39}):\s+(?P<text>.*)$")

DEFAULT_SPEAKER = "The speaker"


def parse_turn(line: str) -> tuple[str | None, str]:
    """Split one transcript line into ``(speaker, text)``; speaker is None when untagged."""
    for pattern in (_BRACKETED, _PLAIN):
        m = pattern.match(line)
        if m:
            return m.group("speaker").strip(), m.group("text").strip()
    return None, line.strip()


def parse_turns(segment: str) -> list[tuple[str | None, str]]:
    """Parse every non-empty line of a segment."""
    return [parse_turn(line) for line in segment.splitlines() if line.strip()]


def contains_phrase(text: str, phrase: str) -> bool:
    """True when `phrase` occurs in `text` as whole words (``will`` does not match ``willing``)."""
    return re.search(rf"(?<!\w){re.escape(phrase)}(?!\w)", text, re.IGNORECASE) is not None


def contains_any(text: str, phrases: list[str] | tuple[str, ...]) -> bool:
    return any(contains_phrase(text, p) for p in phrases)
