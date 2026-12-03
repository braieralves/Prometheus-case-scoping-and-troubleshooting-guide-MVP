"""Where the tool reads its bundled files and where it writes its data.

From the source tree both are the project folder. In the packaged exe the bundled files (web UI, playbook, translations) are
inside the executable and the data (generated cases, wiki and documentation caches) goes to a user folder that survives updates:
%LOCALAPPDATA%\\PrometheusGuide, or the folder in PROMETHEUS_GUIDE_HOME.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

FROZEN = bool(getattr(sys, "frozen", False))
BUNDLE_DIR = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent.parent))


def _data_dir() -> Path:
    if not FROZEN and not os.environ.get("PROMETHEUS_GUIDE_HOME"):
        return BUNDLE_DIR
    custom = os.environ.get("PROMETHEUS_GUIDE_HOME", "").strip()
    base = Path(custom) if custom else Path(os.environ.get("LOCALAPPDATA") or Path.home() / ".local" / "share") / "PrometheusGuide"
    base.mkdir(parents=True, exist_ok=True)
    return base


DATA_DIR = _data_dir()
