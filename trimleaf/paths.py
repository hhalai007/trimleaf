"""Where Trimleaf keeps its files."""
from __future__ import annotations

import os
import sys
from pathlib import Path

PACKAGE = Path(__file__).resolve().parent
ASSETS = PACKAGE / "assets"


def _home() -> Path:
    if os.environ.get("TRIMLEAF_HOME"):
        return Path(os.environ["TRIMLEAF_HOME"])
    if not getattr(sys, "frozen", False) and (PACKAGE.parent / "pyproject.toml").is_file():
        return PACKAGE.parent  # running from source: keep everything in the project folder
    if os.name == "nt":
        return Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData/Local") / "Trimleaf"
    if sys.platform == "darwin":
        return Path.home() / "Library/Application Support/Trimleaf"
    return Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share") / "trimleaf"


HOME = _home()
