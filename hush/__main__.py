"""Command line entry point: ``python -m hush`` (or the ``hush`` command)."""

from __future__ import annotations

import argparse
from dataclasses import replace

import uvicorn

from .config import load_settings
from .server import create_app


def main() -> None:
    defaults = load_settings()
    parser = argparse.ArgumentParser(prog="hush", description="Local meeting wingman for Google Meet.")
    parser.add_argument("--port", type=int, default=defaults.port)
    parser.add_argument("--whisper-model", default=defaults.whisper_model,
                        help="tiny, base, small ... (default: %(default)s)")
    parser.add_argument("--ollama-model", default=defaults.ollama_model,
                        help="optional local model for better suggestions, e.g. qwen2.5:3b")
    args = parser.parse_args()

    settings = replace(defaults, port=args.port, whisper_model=args.whisper_model,
                       ollama_model=args.ollama_model)
    print(f"Hush is running at http://localhost:{settings.port}  (Ctrl+C to stop)")
    uvicorn.run(create_app(settings), host=settings.host, port=settings.port, log_level="warning")


if __name__ == "__main__":
    main()
