# Hush

A quiet wingman for Google Meet. Open one page, press Start, and a small window floats over your
meeting. It listens, keeps notes, and nudges you only when something matters to you. It runs
entirely on your computer: no cloud, no account, no API keys, nothing to install in your browser.

## What it does

You tell Hush what you care about ("deadline, budget") and your name. While the meeting runs, the
floating widget shows:

| Nudge | When it appears |
|---|---|
| **Someone mentioned you** | Your name is spoken, with a flag when it sounds like a question to you |
| **The floor is open on your topic** | A question or invitation to comment touches your topic, with a suggested question to ask |
| **Your topic looks settled** | A decision is announced about something you care about |
| **Sensitive topic** | Legal, money, people, security or confidential subjects come up |
| **Your topic came up** | A plain mention of something on your list |

It also keeps a live transcript and collects action items, decisions and sensitive moments. When
you end the meeting you get Markdown notes to copy or download.

Hush is silent by design. A chime would play through your speakers and be sent into the call.

## Quick start

You need Python 3.10 or newer and Chrome or Edge.

```powershell
python -m venv .venv
.venv\Scripts\activate
pip install -e .
python -m hush
```

Open <http://localhost:8765>, then:

1. Join your meeting in another tab.
2. Fill in your topics and name, and press **Start Hush**.
3. Choose the Meet tab and tick **Also share tab audio**.
4. Hush floats over the meeting. Press **End meeting** (or stop sharing) for your notes.

The first run downloads the speech model (about 150 MB for `base`). After that it works offline.

## Settings

Environment variables or command-line flags:

| Setting | Flag | Default | Notes |
|---|---|---|---|
| `HUSH_PORT` | `--port` | `8765` | |
| `HUSH_WHISPER_MODEL` | `--whisper-model` | `base` | `tiny` is faster, `small` is more accurate |
| `HUSH_WHISPER_LANGUAGE` | | auto-detect | for example `en` or `ta` |
| `HUSH_OLLAMA_MODEL` | `--ollama-model` | off | for example `qwen2.5:3b` |
| `HUSH_OLLAMA_URL` | | `http://localhost:11434` | |

With [Ollama](https://ollama.com) running and a model set, Hush writes better suggested questions
and an end-of-meeting summary. Without it, Hush uses its built-in rules and everything else works
the same.

## How it works

```
Meet tab ──audio──▶ Hush tab ──16 kHz PCM, WebSocket──▶ local server
                      │                                     │ pause detection
                      │                                     │ faster-whisper (CPU)
                      │◀─── transcript, nudges, notes ──────┤ coach (rules) ─▶ optional Ollama
                      ▼
            floating window (Document Picture-in-Picture)
```

- `hush/stt.py` cuts the audio into utterances at pauses and transcribes each with faster-whisper.
- `hush/coach.py` decides whether to nudge and which notes to keep. It is deterministic and tested.
- `hush/llm.py` is the optional Ollama helper. Any failure falls back to the rule-based text.
- `hush/server.py` runs one meeting per WebSocket and refuses connections from other websites.
- `hush/static/` is the whole interface, with no build step.

## Limits

- **Other people's voices only.** Tab audio contains the other participants, not your microphone.
- **No speaker names.** Whisper does not say who is talking.
- **Chrome or Edge on desktop.** Other browsers cannot float a window over another tab.
- **Delay.** A sentence appears a second or two after the speaker pauses, more on slow CPUs.
- **Rules, not understanding.** The coach matches words and phrases. It is a good prompt, not a judge.

## Development

```powershell
pip install -e ".[dev]"
pytest
```

## History

Hush began as an entry for the AWS User Group Madurai Strands Decider hackathon, as a Chrome
extension backed by a hosted service. That version is preserved on the `hackathon-final` branch
(tag `hackathon-submission`). This version replaces it with a local-only app.

Licensed under Apache-2.0. See `LICENSE` and `NOTICE`.



