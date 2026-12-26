"""The AutoNudge store's first-start seed is written whole or not at all.

The first locked read creates ``autonudge.json`` when it is absent. A seed the disk
cannot hold must leave no store, so the next start seeds it again, and a seed whose link
finds a store another start made first keeps that store.
"""

from __future__ import annotations

import errno
import json
import os
from pathlib import Path

import pytest

from kiro_crew.autonudge import AutoNudgeService
from kiro_crew.autonudge_service import store as store_module


@pytest.mark.parametrize("kept", [0.0, 0.5], ids=["nothing-written", "half-written"])
def test_a_first_start_the_disk_cuts_short_leaves_no_store_and_the_next_start_seeds_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kept: float
) -> None:
    real_write = store_module.write_text_owner_only_in_home

    def disk_full(path: Path, text: str, *, encoding: str = "utf-8") -> None:
        # The open makes the file and the disk takes part of the text, as when it fills.
        real_write(path, text[: int(len(text) * kept)], encoding=encoding)
        raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC), str(path))

    with monkeypatch.context() as patched:
        patched.setattr(store_module, "write_text_owner_only_in_home", disk_full)
        with pytest.raises(OSError) as raised:
            AutoNudgeService(base_dir=tmp_path)._load()
    assert raised.value.errno == errno.ENOSPC
    assert list(tmp_path.iterdir()) == []

    AutoNudgeService(base_dir=tmp_path)._load()
    stored = json.loads((tmp_path / "autonudge.json").read_text(encoding="utf-8"))
    assert stored == {"version": 1, "loops": []}


def test_a_seed_keeps_the_store_another_start_made_first(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = tmp_path / "autonudge.json"
    theirs = {"version": 1, "loops": [{"id": "made-by-the-other-start"}]}
    real_write = store_module.write_text_owner_only_in_home

    def other_start_wins(path: Path, text: str, *, encoding: str = "utf-8") -> None:
        # The other start also found no store and made its own before this write.
        store.write_text(json.dumps(theirs), encoding="utf-8")
        real_write(path, text, encoding=encoding)

    monkeypatch.setattr(store_module, "write_text_owner_only_in_home", other_start_wins)
    with store_module._locked_file(store, "r") as fh:
        assert json.load(fh) == theirs
    assert [p.name for p in tmp_path.iterdir()] == ["autonudge.json"]
