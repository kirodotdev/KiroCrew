"""The setup steps of an app backend hide the audit signing key at both of its locations.

An npm install, a pip source build and the interpreter probe run before the log settles
where its key lives: ``sel_hmac_key_path()`` names the ``trust/`` path before the log is
built and the legacy path after a failed move. Hiding only the one it names leaves the
other readable to app-controlled code.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import pytest
from sel_helpers import reset_singleton  # noqa: F401  (autouse fixture)

from kiro_crew.apps.setup_mask import app_setup_mask_targets
from kiro_crew.sel import SecurityEventLog


def _both(base: Path) -> set[str]:
    return {str(base / "trust" / "sel_hmac.key"), str(base / "sel_hmac.key")}


def test_a_log_whose_key_moved_hides_the_trust_path_and_the_legacy_leaf(tmp_path: Path) -> None:
    SecurityEventLog(base_dir=tmp_path, sync=True)  # a fresh key goes to trust/

    assert _both(tmp_path) <= set(app_setup_mask_targets())


def test_a_log_whose_move_failed_hides_the_legacy_path_and_the_trust_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "sel_hmac.key").write_bytes(b"K" * 32)
    real_replace = os.replace

    def _refuse(src: Any, dst: Any, *a: Any, **kw: Any) -> None:
        if str(src).endswith("sel_hmac.key"):
            raise OSError("read-only file system")
        real_replace(src, dst, *a, **kw)

    monkeypatch.setattr(os, "replace", _refuse)
    SecurityEventLog(base_dir=tmp_path, sync=True)

    assert _both(tmp_path) <= set(app_setup_mask_targets())


def test_before_any_log_exists_it_hides_the_default_trust_path_and_its_legacy_leaf() -> None:
    from kiro_crew.sel import sel_hmac_key_path

    assert SecurityEventLog._instance is None
    default = sel_hmac_key_path()  # the trust/ path of the data home, no log built yet
    legacy = default.parent.parent / "sel_hmac.key"

    assert {str(default), str(legacy)} <= set(app_setup_mask_targets())
