"""A Merge judges each archive Bot against ``config.json`` with ``config.local.json`` over it.

The same import home as ``test_portability_bot_roster`` (its fixture and helpers are
reused), with an overlay beside its ``config.json``: a name, slug, ``member_id``, store
or workspace the overlay holds is taken, the overlay is never written, nothing only it
holds reaches ``config.json``, and its lock is held until the base file is in place.
"""

from __future__ import annotations

import contextlib
import json
from pathlib import Path

import pytest
import test_portability_bot_roster
from test_portability_bot_roster import _archive, _bot, _carry, _read, _reasons, _store

from conftest import requires_symlinks
from kiro_crew import portability_bot_roster as roster
from kiro_crew.config import loader, loader_document
from kiro_crew.config.loader import (
    WorkspaceConfig,
    _config_write_lock,
    _invalidate_config_cache,
    update_config_locked,
)
from kiro_crew.member_workspace import MemberWorkspaceUnavailable, publish_member_workspace

#: The import home those tests use, registered here under the same name.
home = test_portability_bot_roster.home

NOVA = _bot("nova", "nova-mem", "member-nova")
VEGA = _bot("vega", "vega-mem", "member-vega")


def _overlay(mc: Path, doc: object) -> None:
    (mc / "config.local.json").write_text(json.dumps(doc), encoding="utf-8")


def _merge_nova(mc: Path) -> roster.RosterMerge:
    return roster.merge_roster(
        _archive(Nova=(NOVA, _store("nova"))), mc, stores_added=_carry(mc, "nova-mem")
    )


def test_an_overlay_bot_of_the_name_with_another_identity_is_name_taken(home):
    _overlay(home, {"agents": {"Nova": _bot("other", "other-mem", "member-o")}})
    before = (home / "config.json").read_bytes()

    result = _merge_nova(home)

    assert _reasons(result) == {"Nova": "name_taken"}
    assert (home / "config.json").read_bytes() == before


def test_the_same_bot_in_the_overlay_is_kept(home):
    _overlay(home, {"agents": {"Nova": _bot("nova", "nova-mem", "member-nova")}})
    before = (home / "config.json").read_bytes()

    result = _merge_nova(home)

    assert (result.kept, result.added, result.skipped) == (["Nova"], [], [])
    assert (home / "config.json").read_bytes() == before


@pytest.mark.parametrize(
    ("overlay", "reason"),
    [
        ({"agents": {"Nova!": {"kiro_agent": "kirocrew"}}}, "slug_taken"),
        ({"memory_stores": {"x-mem": _store("nova")}}, "member_id_taken"),
        ({"memory_stores": {"nova-mem": {}}}, "store_taken"),
        ({"workspaces": {"member-nova": {"dir": "workspace-x"}}}, "workspace_taken"),
    ],
    ids=["slug", "member-id", "store", "workspace"],
)
def test_what_the_overlay_holds_is_taken(home, overlay, reason):
    _overlay(home, overlay)

    assert _reasons(_merge_nova(home)) == {"Nova": reason}


@pytest.mark.parametrize(
    "body", ["{not json", '["Nova"]', '{"agents": []}'], ids=["not-json", "list", "agents-list"]
)
def test_an_overlay_that_does_not_read_skips_every_bot(home, body):
    (home / "config.local.json").write_text(body, encoding="utf-8")
    before = (home / "config.json").read_bytes()

    result = _merge_nova(home)

    assert (result.kept, result.added) == ([], [])
    assert _reasons(result) == {"Nova": "config_rejected"}
    assert (home / "config.json").read_bytes() == before


def test_no_overlay_adds_the_bot_and_makes_no_overlay(home):
    result = _merge_nova(home)

    assert result.added == ["Nova"]
    assert "Nova" in _read(home)["agents"]
    assert not (home / "config.local.json").exists()


@requires_symlinks
def test_a_linked_overlay_is_read_through(home, tmp_path):
    target = tmp_path / "elsewhere.json"
    target.write_text(json.dumps({"agents": {"Nova": _bot("x", "x-mem", "member-x")}}))
    (home / "config.local.json").symlink_to(target)

    assert _reasons(_merge_nova(home)) == {"Nova": "name_taken"}


@pytest.mark.parametrize(
    ("overlay", "reason"),
    [
        ({"workspaces": {"member-vega": {"dir": "workspace-x"}}}, "workspace_taken"),
        ({"memory_stores": {"x-mem": _store("vega")}}, "member_id_taken"),
    ],
    ids=["workspace", "member-id"],
)
def test_a_second_bot_is_judged_against_the_overlay_after_an_add(home, overlay, reason):
    _overlay(home, overlay)
    archive = _archive(Nova=(NOVA, _store("nova")), Vega=(VEGA, _store("vega")))

    result = roster.merge_roster(archive, home, stores_added=_carry(home, "nova-mem", "vega-mem"))

    assert result.added == ["Nova"]
    assert _reasons(result) == {"Vega": reason}


def test_nothing_only_the_overlay_holds_reaches_config_json(home):
    _overlay(
        home,
        {
            "agents": {"Local": _bot("local", "local-mem", "member-local")},
            "memory_stores": {"local-mem": _store("local")},
            "workspaces": {"member-local": {"dir": "workspace-local"}},
            "overlay_only": 1,
        },
    )

    assert _merge_nova(home).added == ["Nova"]
    after = _read(home)
    assert "overlay_only" not in after
    assert "Local" not in after["agents"]
    assert "local-mem" not in after["memory_stores"]
    assert "member-local" not in after["workspaces"]


@pytest.mark.parametrize(
    "entry",
    [
        {"dir": "workspace-member-nova"},
        {"dir": "./workspace-member-nova"},
        "absolute",
        "workspace-member-nova",
    ],
    ids=["relative", "dot-relative", "absolute", "flat-string"],
)
def test_a_folder_an_overlay_workspace_names_is_taken(home, entry):
    folder = home / "workspace-member-nova"
    if entry == "absolute":
        entry = {"dir": str(folder)}
    _overlay(home, {"workspaces": {"other": entry}})
    before = (home / "config.json").read_bytes()

    result = _merge_nova(home)

    assert _reasons(result) == {"Nova": "workspace_taken"}
    assert (home / "config.json").read_bytes() == before
    assert not folder.exists()


def test_a_folder_a_config_json_flat_string_names_is_taken_when_the_overlay_overrides_it(home):
    def plant(data: dict) -> dict:
        data.setdefault("workspaces", {})["other"] = "workspace-member-nova"
        return data

    update_config_locked(home / "config.json", mutate=plant)
    _invalidate_config_cache()
    _overlay(home, {"workspaces": {"other": {"dir": "workspace-b"}}})
    before = (home / "config.json").read_bytes()

    result = _merge_nova(home)

    assert _reasons(result) == {"Nova": "workspace_taken"}
    assert (home / "config.json").read_bytes() == before
    assert not (home / "workspace-member-nova").exists()


def test_an_overlay_workspace_on_another_folder_leaves_the_bot_addable(home):
    _overlay(home, {"workspaces": {"other": {"dir": "workspace-other"}}})

    assert _merge_nova(home).added == ["Nova"]
    assert (home / "workspace-member-nova").is_dir()


@pytest.mark.parametrize(
    "extra", [{"dir": "workspace-member-zed"}, "workspace-member-zed"], ids=["mapping", "string"]
)
def test_publish_refuses_a_folder_an_extra_entry_names(home, extra):
    entry = WorkspaceConfig(dir="workspace-member-zed")

    with pytest.raises(MemberWorkspaceUnavailable) as caught:
        publish_member_workspace({}, "member-zed", entry, also_declared=[extra])

    assert caught.value.code == "workspace_dir_in_use"
    assert not (home / "workspace-member-zed").exists()


def test_publish_skips_an_extra_entry_that_names_another_folder_or_none(home):
    doc: dict = {}

    publish_member_workspace(
        doc,
        "member-zed",
        WorkspaceConfig(dir="workspace-member-zed"),
        also_declared=[3, None, "elsewhere", {"dir": "elsewhere-2"}, {}],
    )

    assert doc["workspaces"] == {"member-zed": {"dir": "workspace-member-zed"}}
    assert (home / "workspace-member-zed").is_dir()


def _overlay_lock_free(mc: Path) -> bool:
    try:
        with _config_write_lock(mc / "config.local.json", wait=False):
            return True
    except OSError:
        return False


def test_the_overlay_lock_is_held_until_config_json_is_written(home, monkeypatch):
    _overlay(home, {})
    free_during_write: list[bool] = []
    real_write = loader.write_config_atomically

    def probe(*args, **kwargs):
        free_during_write.append(_overlay_lock_free(home))
        return real_write(*args, **kwargs)

    monkeypatch.setattr(loader, "write_config_atomically", probe)

    assert _merge_nova(home).added == ["Nova"]
    assert free_during_write == [False]
    assert _overlay_lock_free(home)


def _sidecar(path: Path) -> Path:
    """The lock file beside config file *path*, with its directory resolved."""
    return path.parent.resolve() / (path.name + ".lock")


def _refuse_a_second_lock(monkeypatch) -> list[Path]:
    """Make a lock this thread already holds fail at once; returns the paths refused.

    The real sidecar lock waits on its own holder until it times out. The stand-in asks
    the product's record of the locks this thread holds and raises where the real one
    would wait, so a test of that case takes no time. Every other lock is the real one.
    """
    real_lock = loader._config_write_lock
    relocked: list[Path] = []

    @contextlib.contextmanager
    def lock_once(path, **kwargs):
        held = {_sidecar(Path(key).with_suffix("")) for key in loader_document._held_lock_paths()}
        if _sidecar(Path(path)) in held:
            relocked.append(Path(path))
            raise OSError("this thread already holds that lock")
        with real_lock(path, **kwargs):
            yield

    monkeypatch.setattr(loader, "_config_write_lock", lock_once)
    return relocked


@requires_symlinks
def test_an_overlay_linked_to_config_json_takes_no_second_lock(home, monkeypatch):
    # A hand-made ``config.local.json`` link to ``config.json`` is covered by the config's
    # own sidecar lock, which the mutation already holds. A second lock on it waits on
    # this thread's own until the lock times out, and the Bot is then skipped
    # ``write_failed``.
    (home / "config.local.json").symlink_to(home / "config.json")
    relocked = _refuse_a_second_lock(monkeypatch)

    result = _merge_nova(home)

    assert relocked == []
    assert result.added == ["Nova"] and result.skipped == []
    assert "Nova" in _read(home)["agents"]
    # The link is the person's own: it is still a link, and config.json is still a file.
    assert (home / "config.local.json").is_symlink()
    assert not (home / "config.json").is_symlink()


@requires_symlinks
def test_an_overlay_linked_to_config_json_is_judged_as_that_document(home, monkeypatch):
    # The linked overlay holds what config.json holds, so a Bot already here is still
    # found there: the archive's Bot of that name with another identity is name_taken.
    (home / "config.local.json").symlink_to(home / "config.json")
    relocked = _refuse_a_second_lock(monkeypatch)

    result = roster.merge_roster(
        _archive(Atlas=(_bot("other", "other-mem", "member-other"), _store("other"))),
        home,
        stores_added=_carry(home, "other-mem"),
    )

    assert relocked == []
    assert result.added == []
    assert _reasons(result) == {"Atlas": "name_taken"}
