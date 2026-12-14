"""Run the full test suite with the project's virtualenv Python when one exists.

    python run_tests.py                    # whole suite
    python run_tests.py tests/test_x.py -k name   # any pytest arguments
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def venv_python() -> str:
    """The venv interpreter on Windows or POSIX, else the current interpreter."""
    for candidate in (ROOT / ".venv" / "Scripts" / "python.exe", ROOT / ".venv" / "bin" / "python"):
        if candidate.exists():
            return str(candidate)
    return sys.executable


def main(argv: list[str]) -> int:
    args = argv or ["tests/", "-q", "--tb=short", "-p", "no:cacheprovider"]
    return subprocess.run([venv_python(), "-m", "pytest", *args], cwd=ROOT).returncode


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
