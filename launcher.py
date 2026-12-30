"""Entry point for installed copies of Orca Pod. The `orcapod` (and `orch`) command runs this file.

It runs the version named in ./current from ./versions/<version>/, so the updater can install a new version next
to the old one and switch by rewriting one small file. Keep this file tiny and stable: older launchers must be able
to start newer versions.
"""

from __future__ import annotations
import sys
from pathlib import Path

APP = Path(__file__).resolve().parent
version = (APP / "current").read_text(encoding="utf-8").strip()
sys.path.insert(0, str(APP / "versions" / version))

from orch.cli import main  # noqa: E402

main()
