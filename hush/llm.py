"""Optional local language model (Ollama) that polishes Hush's output.

Hush works without it. When `HUSH_OLLAMA_MODEL` is set and Ollama is running, the model writes a
more natural suggested question and a short end-of-meeting summary. Every call fails soft: on any
error the caller keeps the rule-based text.
"""

from __future__ import annotations

import logging

import httpx

log = logging.getLogger("hush.llm")

_QUESTION_PROMPT = (
    "You help a meeting attendee speak up. Their goal: {goal}\n"
    "Recent conversation:\n{context}\n\n"
    "Write ONE short, polite question (under 20 words) they could ask right now. "
    "Reply with the question only."
)
_SUMMARY_PROMPT = (
    "Summarise this meeting transcript in at most 4 short bullet points. "
    "Mention decisions and who must do what.\n\n{transcript}"
)
_MAX_TRANSCRIPT_CHARS = 6000


class Ollama:
    def __init__(self, url: str, model: str, timeout: float = 20.0,
                 transport: httpx.AsyncBaseTransport | None = None) -> None:
        self.model = model
        self._client = httpx.AsyncClient(base_url=url, timeout=timeout, transport=transport)

    async def available(self) -> bool:
        """True when the server is reachable and the configured model is installed."""
        try:
            response = await self._client.get("/api/tags")
            response.raise_for_status()
            names = {m.get("name", "") for m in response.json().get("models", [])}
        except (httpx.HTTPError, ValueError):
            return False
        return any(n == self.model or n.split(":")[0] == self.model for n in names)

    async def suggest_question(self, goal: str, recent: list[str]) -> str | None:
        prompt = _QUESTION_PROMPT.format(goal=goal or "stay informed", context="\n".join(recent[-6:]))
        return await self._chat(prompt, max_tokens=60)

    async def summarise(self, transcript: list[str]) -> str | None:
        text = "\n".join(transcript)[-_MAX_TRANSCRIPT_CHARS:]
        return await self._chat(_SUMMARY_PROMPT.format(transcript=text), max_tokens=250)

    async def _chat(self, prompt: str, max_tokens: int) -> str | None:
        body = {"model": self.model, "stream": False,
                "messages": [{"role": "user", "content": prompt}],
                "options": {"temperature": 0.3, "num_predict": max_tokens}}
        try:
            response = await self._client.post("/api/chat", json=body)
            response.raise_for_status()
            return response.json()["message"]["content"].strip().strip('"') or None
        except (httpx.HTTPError, KeyError, ValueError):
            log.warning("Ollama request failed; using rule-based text", exc_info=True)
            return None

    async def aclose(self) -> None:
        await self._client.aclose()
