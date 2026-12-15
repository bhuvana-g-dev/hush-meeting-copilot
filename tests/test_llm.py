import asyncio

import httpx
from fastapi.testclient import TestClient

from hush.config import Settings
from hush.llm import Ollama
from hush.server import create_app
from test_server import FakeTranscriber, read_until


def ollama(handler) -> Ollama:
    return Ollama("http://ollama.test", "qwen2.5:3b", transport=httpx.MockTransport(handler))


def run(coro):
    return asyncio.run(coro)


def test_available_when_model_is_installed():
    handler = lambda request: httpx.Response(200, json={"models": [{"name": "qwen2.5:3b"}]})
    assert run(ollama(handler).available()) is True


def test_unavailable_when_model_missing_or_server_down():
    other = lambda request: httpx.Response(200, json={"models": [{"name": "llama3:8b"}]})
    assert run(ollama(other).available()) is False

    def down(request):
        raise httpx.ConnectError("refused")

    assert run(ollama(down).available()) is False


def test_question_is_cleaned_and_prompt_mentions_goal():
    seen = {}

    def handler(request):
        seen["body"] = request.read().decode()
        return httpx.Response(200, json={"message": {"content": ' "When is the deadline?" '}})

    assert run(ollama(handler).suggest_question("deadline", ["We ship soon."])) == "When is the deadline?"
    assert "deadline" in seen["body"]


def test_failures_fall_back_to_none():
    assert run(ollama(lambda r: httpx.Response(500)).suggest_question("g", [])) is None
    assert run(ollama(lambda r: httpx.Response(200, json={"oops": 1})).summarise(["hi"])) is None


def test_server_sends_refined_question_after_the_nudge():
    def handler(request):
        if request.url.path == "/api/tags":
            return httpx.Response(200, json={"models": [{"name": "qwen2.5:3b"}]})
        return httpx.Response(200, json={"message": {"content": "Does Friday still hold?"}})

    app = create_app(Settings(), FakeTranscriber(), ollama(handler))
    with TestClient(app).websocket_connect("/ws") as ws:
        ws.send_json({"type": "start", "goal": "deadline", "name": ""})
        read_until(ws, "status")
        assert read_until(ws, "status")["llm"] == "qwen2.5:3b"
        ws.send_json({"type": "segment", "text": "Any questions on the deadline?"})
        assert read_until(ws, "insight")["nudge"]["question"].startswith("Could you clarify")
        refine = read_until(ws, "refine")
        assert refine["question"] == "Does Friday still hold?"
        assert refine["for"] == "ask"
