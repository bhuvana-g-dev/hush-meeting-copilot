import numpy as np

from hush.stt import SAMPLE_RATE, Segmenter


def tone(seconds: float, amplitude: float = 0.3) -> np.ndarray:
    t = np.arange(int(SAMPLE_RATE * seconds)) / SAMPLE_RATE
    return (amplitude * np.sin(2 * np.pi * 220 * t)).astype(np.float32)


def silence(seconds: float) -> np.ndarray:
    return np.zeros(int(SAMPLE_RATE * seconds), dtype=np.float32)


def test_splits_speech_at_pauses():
    out = Segmenter().feed(np.concatenate([tone(1), silence(1), tone(1), silence(1)]))
    assert len(out) == 2
    assert all(len(u) >= SAMPLE_RATE for u in out)


def test_ignores_silence_and_faint_noise():
    noise = (np.random.default_rng(0).normal(0, 0.001, SAMPLE_RATE * 3)).astype(np.float32)
    assert Segmenter().feed(np.concatenate([silence(2), noise])) == []


def test_drops_clicks_shorter_than_minimum_speech():
    assert Segmenter().feed(np.concatenate([tone(0.1), silence(1)])) == []


def test_accepts_audio_in_arbitrary_chunk_sizes():
    audio = np.concatenate([tone(1), silence(1)])
    segmenter = Segmenter()
    out = []
    for start in range(0, len(audio), 777):
        out += segmenter.feed(audio[start:start + 777])
    assert len(out) == 1


def test_long_speech_is_cut_at_the_maximum():
    out = Segmenter(max_seconds=2.0).feed(tone(5))
    assert len(out) == 2


def test_flush_returns_unfinished_speech_once():
    segmenter = Segmenter()
    assert segmenter.feed(tone(1)) == []
    assert len(segmenter.flush()) >= SAMPLE_RATE * 0.95  # whole 30 ms frames only
    assert segmenter.flush() is None
