#!/usr/bin/env python3
"""Root-level CLI entry point forwarding to scripts/export_artwork.py.

Usage:
    python export_artwork.py <requirements.json> <plot_script.py> <output_dir>
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent
SCRIPTS_DIR = ROOT_DIR / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from export_artwork import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())
