"""Backend application package.

Adds the repository's ``src`` directory to ``sys.path`` so the backend can
import the existing ``algorithms`` package regardless of the working directory.
"""
from __future__ import annotations

import sys
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[2]
_SRC = _REPO_ROOT / "src"
for _p in (str(_REPO_ROOT), str(_SRC)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

# Load local `.env` (repo root) if present; real environment variables win.
try:
    from dotenv import load_dotenv

    load_dotenv(_REPO_ROOT / ".env", override=False)
except ImportError:  # python-dotenv is optional
    pass
