"""Rule-based meeting coach.

The coach reads one spoken sentence at a time and decides whether the attendee should be nudged
(their name was called, the floor opened on their topic, their topic was settled, a sensitive
subject came up, or their topic was merely mentioned) and which notes to keep (action items,
decisions, risks). It is fast, offline and deterministic. A language model can improve the
wording of a suggested question afterwards (see ``llm.py``), but is never required.
"""

from __future__ import annotations

import re
import time
from collections.abc import Callable, Iterable
from dataclasses import asdict, dataclass, field

_WORD = re.compile(r"[^\W_]+(?:'[^\W_]+)?")

_STOP_WORDS = frozenset(
    """a about after all also am an and any are as at be been being but by can could did do does
    for from get go had has have how i if in into is it its just me my of on or our please should
    so some than that the their them then there these they this to up us was we were what when
    where which who will with would you your about ask meeting talk""".split()
)

QUESTION_PHRASES = (
    "any question", "any doubt", "any thoughts", "any concerns", "does anyone", "anyone have",
    "what do you think", "do you agree", "make sense", "is that clear", "who wants to", "feedback",
)
ACTION_PHRASES = (
    "action item", "deadline", "need to", "needs to", "i will", "we will", "will send",
    "follow up", "assigned", "submit", "by tomorrow", "by monday", "by tuesday", "by wednesday",
    "by thursday", "by friday", "end of day", "end of the week",
)
DECISION_PHRASES = (
    "we decided", "decision is", "agreed", "approved", "finalized", "finalised", "let's go with",
    "all set", "signed off", "resolved",
)
RISK_TOPICS: dict[str, tuple[str, ...]] = {
    "legal": ("nda", "non-disclosure", "lawsuit", "liability", "legal", "compliance", "contract"),
    "money": ("salary", "compensation", "bonus", "pay cut", "raise"),
    "people": ("layoff", "laid off", "fired", "terminated", "resign", "resignation"),
    "security": ("password", "passcode", "api key", "credentials", "secret key"),
    "confidential": ("confidential", "off the record", "between us", "don't share", "do not share"),
}


@dataclass(frozen=True)
class Note:
    kind: str  # "action", "decision" or "risk"
    text: str
    time: str


@dataclass(frozen=True)
class Nudge:
    kind: str  # "called", "ask", "resolved", "risk" or "mention"
    title: str
    detail: str
    question: str = ""


@dataclass(frozen=True)
class Insight:
    nudge: Nudge | None = None
    notes: list[Note] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {"nudge": asdict(self.nudge) if self.nudge else None,
                "notes": [asdict(n) for n in self.notes]}


def _tokens(text: str) -> list[str]:
    return _WORD.findall(text.lower())


def _stem(word: str) -> str:
    """Crude English stemmer, enough to match "deadline" with "deadlines" or "approve" with "approved"."""
    for suffix in ("ing", "ed", "es", "s"):
        if word.endswith(suffix) and len(word) - len(suffix) >= 3 and not word.endswith("ss"):
            word = word[: -len(suffix)]
            break
    return word[:-1] if word.endswith("e") and len(word) > 3 else word


def _has_phrase(text: str, phrases: Iterable[str]) -> bool:
    """True when any phrase occurs in `text` as whole words ("raise" does not match "praise")."""
    return any(re.search(rf"(?<!\w){re.escape(p)}(?!\w)", text, re.IGNORECASE) for p in phrases)


class Coach:
    """Evaluates sentences against one attendee's goal and name."""

    def __init__(self, goal: str = "", name: str = "", cooldown: float = 30.0,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self._goal_terms: dict[str, str] = {}
        self._name_tokens: frozenset[str] = frozenset()
        self._cooldown = cooldown
        self._clock = clock
        self._last_fired: dict[tuple[str, str], float] = {}
        self.configure(goal, name)

    def configure(self, goal: str, name: str) -> None:
        """Set the topics the attendee cares about and the name that should wake them."""
        self._goal_terms = {}
        for token in _tokens(goal):
            if len(token) > 2 and token not in _STOP_WORDS:
                self._goal_terms.setdefault(_stem(token), token)
        self._name_tokens = frozenset(t for t in _tokens(name) if len(t) > 1)

    def evaluate(self, sentence: str) -> Insight:
        text = sentence.strip()
        if not text:
            return Insight()
        tokens = _tokens(text)
        stems = {_stem(t) for t in tokens}
        topic = next((word for stem, word in self._goal_terms.items() if stem in stems), "")
        called = bool(self._name_tokens.intersection(tokens))
        asking = "?" in text or _has_phrase(text, QUESTION_PHRASES)
        settled = _has_phrase(text, DECISION_PHRASES)
        risk = next((label for label, words in RISK_TOPICS.items() if _has_phrase(text, words)), "")

        return Insight(
            nudge=self._pick_nudge(text, topic, called, asking, settled, risk),
            notes=self._notes(text, settled, risk),
        )

    def _pick_nudge(self, text: str, topic: str, called: bool, asking: bool, settled: bool,
                    risk: str) -> Nudge | None:
        if called:
            title = "You may be being asked something" if asking else "Someone mentioned you"
            nudge = Nudge("called", title, text)
            key = ""
        elif topic and asking:
            nudge = Nudge("ask", "The floor is open on your topic", text,
                          question=f"Could you clarify what this means for {topic}?")
            key = topic
        elif topic and settled:
            nudge = Nudge("resolved", "Your topic looks settled", text)
            key = topic
        elif risk:
            nudge = Nudge("risk", f"Sensitive topic: {risk}", text)
            key = risk
        elif topic:
            nudge = Nudge("mention", f'"{topic}" came up', text)
            key = topic
        else:
            return None
        return nudge if self._cooled_down(nudge.kind, key) else None

    def _cooled_down(self, kind: str, key: str) -> bool:
        """Record and allow a nudge, or refuse it when the same one fired recently."""
        now = self._clock()
        last = self._last_fired.get((kind, key))
        if last is not None and now - last < self._cooldown:
            return False
        self._last_fired[(kind, key)] = now
        return True

    @staticmethod
    def _notes(text: str, settled: bool, risk: str) -> list[Note]:
        stamp = time.strftime("%H:%M")
        notes = []
        if "?" not in text:  # a question is not yet a commitment or a decision
            if _has_phrase(text, ACTION_PHRASES):
                notes.append(Note("action", text, stamp))
            elif settled:
                notes.append(Note("decision", text, stamp))
        if risk:
            notes.append(Note("risk", f"{risk}: {text}", stamp))
        return notes
