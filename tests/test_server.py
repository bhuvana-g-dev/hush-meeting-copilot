import numpy as np
import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from hush.config import Settings
from hush.server import create_app
from hush.stt import SAMPLE_RATE


class FakeTranscriber:
    """Stands in for Whisper: every utterance 'says' the same sentence."""

    def __init__(self, text="Any questions about the budget?", fail_load=False):
        self.text = text
        self.fail_load = fail_load

    def load(self):
        if self.fail_load:
            raise RuntimeError("no model")

    def transcribe(self, audio):
        return self.text


def pcm_bytes(seconds: float, amplitude: float = 0.3) -> bytes:
    t = np.arange(int(SAMPLE_RATE * seconds)) / SAMPLE_RATE
    wave = amplitude * np.sin(2 * np.pi * 220 * t)
    return (wave * 32767).astype("<i2").tobytes()


def silence_bytes(seconds: float) -> bytes:
    return bytes(int(SAMPLE_RATE * seconds) * 2)


def client(transcriber=None) -> TestClient:
    return TestClient(create_app(Settings(), transcriber or FakeTranscriber()))


def read_until(ws, kind):
    """Return the next message of `kind`, skipping others."""
    for _ in range(20):
        message = ws.receive_json()
        if message["type"] == kind:
            return message
    raise AssertionError(f"no {kind} message arrived")


def test_serves_the_ui():
    response = client().get("/")
    assert response.status_code == 200
    assert "Hush" in response.text


def test_typed_segment_produces_transcript_nudge_and_summary():
    with client().websocket_connect("/ws") as ws:
        ws.send_json({"type": "start", "goal": "deadline", "name": "Asha"})
        assert read_until(ws, "status")["stt"] == "loading"
        assert read_until(ws, "status")["stt"] == "ready"

        ws.send_json({"type": "segment", "text": "Asha, can you confirm the deadline?"})
        assert read_until(ws, "transcript")["text"].startswith("Asha")
        assert read_until(ws, "insight")["nudge"]["kind"] == "called"

        ws.send_json({"type": "segment", "text": "I will send the report by Friday."})
        read_until(ws, "transcript")
        assert read_until(ws, "insight")["notes"][0]["kind"] == "action"

        ws.send_json({"type": "stop"})
        markdown = read_until(ws, "summary")["markdown"]
        assert "Your goal:** deadline" in markdown
        assert "## Action items" in markdown
        assert "## Transcript" in markdown


def test_audio_is_segmented_transcribed_and_coached():
    with client().websocket_connect("/ws") as ws:
        ws.send_json({"type": "start", "goal": "budget", "name": ""})
        read_until(ws, "status")
        ws.send_bytes(pcm_bytes(1.0) + silence_bytes(1.0))
        assert read_until(ws, "transcript")["text"] == "Any questions about the budget?"
        assert read_until(ws, "insight")["nudge"]["kind"] == "ask"


def test_stop_flushes_speech_that_has_not_ended():
    with client().websocket_connect("/ws") as ws:
        ws.send_json({"type": "start", "goal": "", "name": ""})
        ws.send_bytes(pcm_bytes(1.0))
        ws.send_json({"type": "stop"})
        assert "Any questions about the budget?" in read_until(ws, "summary")["markdown"]


def test_speech_model_failure_is_reported_and_typed_lines_still_work():
    with client(FakeTranscriber(fail_load=True)).websocket_connect("/ws") as ws:
        status = read_until(ws, "status")
        status = read_until(ws, "status")
        assert status["stt"] == "error"
        assert "no model" in status["detail"]
        ws.send_json({"type": "segment", "text": "We agreed on option B."})
        assert read_until(ws, "insight")["notes"][0]["kind"] == "decision"


def test_malformed_and_oversized_input_is_handled():
    with client().websocket_connect("/ws") as ws:
        ws.send_text("not json")
        assert read_until(ws, "error")["message"] == "Malformed message"
        ws.send_json({"type": "segment", "text": "x" * 10_000})
        assert len(read_until(ws, "transcript")["text"]) == 2000
        ws.send_bytes(b"\x01")  # odd-sized frame must not crash the server
        ws.send_json({"type": "stop"})
        read_until(ws, "summary")


def test_cross_site_websocket_is_rejected():
    with pytest.raises(WebSocketDisconnect):
        with client().websocket_connect("/ws", headers={"origin": "https://evil.example"}):
            pass


def test_same_origin_websocket_is_accepted():
    with client().websocket_connect("/ws", headers={"origin": "http://testserver"}) as ws:
        ws.send_json({"type": "stop"})
        assert read_until(ws, "summary")["markdown"].startswith("# Meeting notes")
