"""One meeting: its goal, transcript and notes, and the Markdown write-up."""

from __future__ import annotations

import time
from dataclasses import dataclass

from .coach import Coach, Insight, Note

_SECTIONS = (("action", "Action items"), ("decision", "Decisions"), ("risk", "Sensitive moments"))


@dataclass(frozen=True)
class Line:
    time: str
    text: str


class Session:
    def __init__(self, goal: str = "", name: str = "") -> None:
        self.goal = goal
        self.coach = Coach(goal, name)
        self.lines: list[Line] = []
        self.notes: list[Note] = []
        self._started = time.strftime("%Y-%m-%d %H:%M")

    def configure(self, goal: str, name: str) -> None:
        self.goal = goal
        self.coach.configure(goal, name)

    def hear(self, text: str) -> tuple[Line, Insight]:
        """Record a spoken sentence and return it with the coach's verdict."""
        line = Line(time.strftime("%H:%M"), text)
        self.lines.append(line)
        insight = self.coach.evaluate(text)
        self.notes.extend(insight.notes)
        return line, insight

    def recent_text(self, count: int = 6) -> list[str]:
        return [line.text for line in self.lines[-count:]]

    def to_markdown(self, summary: str | None = None) -> str:
        parts = [f"# Meeting notes, {self._started}"]
        if self.goal:
            parts.append(f"**Your goal:** {self.goal}")
        if summary:
            parts.append(f"## Summary\n{summary}")
        for kind, title in _SECTIONS:
            items = [f"- [{n.time}] {n.text}" for n in self.notes if n.kind == kind]
            if items:
                parts.append(f"## {title}\n" + "\n".join(items))
        if self.lines:
            parts.append("## Transcript\n" + "\n".join(f"[{l.time}] {l.text}" for l in self.lines))
        return "\n\n".join(parts) + "\n"
