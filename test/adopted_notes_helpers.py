"""An adopted Notes (``md-notebook``) record, for the sandbox tests of its state carve-out.

Notes ships no wheel copy: a host runs the tree its adoption pin names, installed under
``<data home>/apps/md-notebook/``. Its backend's spawn gets back what that installed
manifest declares in ``credentialMasks`` (``"state/"``), read through the installed leg
(``app_declared_mask_targets(..., builtin=False)``), while the pin row's frozen copy keeps
the mask on every other spawn. These helpers write that manifest into a data home and ask
the lift, so the sandbox tests pin the spawn a real host makes.
"""

from __future__ import annotations

import json
from pathlib import Path

from real_data_home import refuse_real_home

from kiro_crew import sandbox
from kiro_crew.config.paths import config_dir

NOTES = "md-notebook"

#: The parts of the adopted tree's ``app.json`` the mask readers read.
NOTES_MANIFEST = {"name": NOTES, "version": "1.0.3", "credentialMasks": ["state/"]}


def install_adopted_notes(home: Path | None = None) -> Path:
    """Write the adopted Notes manifest under *home* (the live data home by default)."""
    if home is None:
        refuse_real_home()  # before ``config_dir()``, which creates the data home
        home = config_dir()
    app = home / "apps" / NOTES
    manifest = app / "app.json"
    refuse_real_home(manifest)
    app.mkdir(parents=True, exist_ok=True)
    manifest.write_text(json.dumps(NOTES_MANIFEST), encoding="utf-8")
    return manifest


def adopted_notes_lift(mode: str = "standard", home: Path | None = None) -> tuple[str, ...]:
    """What the adopted Notes backend's spawn gets back: its installed manifest's masks."""
    install_adopted_notes(home)
    return sandbox.app_declared_mask_targets(NOTES, builtin=False, mode=mode)
