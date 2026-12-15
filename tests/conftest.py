import sys
from pathlib import Path

# Lets test modules share helpers (e.g. `from test_server import FakeTranscriber`).
sys.path.insert(0, str(Path(__file__).parent))
