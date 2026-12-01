"""The tests import the package from src/, as the `mothership` program at the repo root does."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
