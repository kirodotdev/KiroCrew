"""A profile file cut short after its ``bind`` still denies what it binds.

A partial write or a full disk can leave a profile whose JSON does not parse but
whose ``bind`` object is complete. On a first load there is no earlier entry to
take the bind from, so the bind is read from the text: the bound task or surface
resolves to the deny-all fallback instead of dropping to a wider profile. The file
stays unrecoverable, so a governed fleet still aborts at boot.
"""

from __future__ import annotations

import json

import pytest

from kiro_crew.platform import governance_profiles as gp
from kiro_crew.platform.governance import parse_policy, resolve

_TASK = {
    "name": "researcher",
    "bind": {"type": "task", "id": "researcher"},
    "capabilities": {"spawn": {"enabled": False}},
}
_SURFACE = {
    "name": "subagents",
    "bind": {"type": "surface", "id": "subagent"},
    "tools": {"mode": "allow", "allow": ["read"]},
}


@pytest.fixture
def profiles_dir(tmp_path, monkeypatch):
    d = tmp_path / "profiles"
    d.mkdir()
    monkeypatch.setattr(gp, "_PROFILES_DIR", d)
    gp.reset_store()
    yield d
    gp.reset_store()


def _write(d, name, body):
    (d / f"{name}.json").write_text(json.dumps(body), encoding="utf-8")


def _cut_after_bind(body: dict) -> str:
    """The profile's JSON cut off right after its ``bind`` object."""
    text = json.dumps(body)
    end = text.index("}", text.index('"bind"')) + 1
    return text[:end] + ', "capabilities": {"spa'


def _spawn_permitted(prof) -> bool:
    return resolve(None, prof, "capabilities.spawn", "spawn").permitted


class TestACutFileKeepsItsBind:
    def test_a_cut_task_profile_denies_its_task_on_first_load(self, profiles_dir):
        _write(profiles_dir, "subagents", _SURFACE)
        (profiles_dir / "researcher.json").write_text(_cut_after_bind(_TASK), encoding="utf-8")
        prof = gp.resolve_active_scope("subagent:abc", agent="researcher")
        assert prof is not None and prof.name != "subagents"
        assert not _spawn_permitted(prof)

    def test_a_cut_surface_profile_denies_its_surface(self, profiles_dir):
        (profiles_dir / "subagents.json").write_text(_cut_after_bind(_SURFACE), encoding="utf-8")
        prof = gp.resolve_active_scope("subagent:abc")
        assert prof is not None
        assert not resolve(None, prof, "tools", "read").permitted

    def test_a_bom_before_a_cut_file_is_read_as_json_is(self, profiles_dir):
        _write(profiles_dir, "subagents", _SURFACE)
        (profiles_dir / "researcher.json").write_text(
            "\ufeff" + _cut_after_bind(_TASK), encoding="utf-8"
        )
        prof = gp.resolve_active_scope("subagent:abc", agent="researcher")
        assert prof is not None and prof.name != "subagents"


class TestWhatStaysAsItWas:
    def test_a_valid_task_profile_still_loads_and_decides(self, profiles_dir):
        _write(profiles_dir, "subagents", _SURFACE)
        _write(profiles_dir, "researcher", _TASK)
        prof = gp.resolve_active_scope("subagent:abc", agent="researcher")
        assert prof is not None and prof.name == "researcher"
        assert not _spawn_permitted(prof)
        assert gp._store().unrecoverable_files() == ()

    def test_a_parseable_but_invalid_profile_keeps_its_bind(self, profiles_dir):
        body = dict(_TASK, tools={"mode": "bogus"})
        _write(profiles_dir, "subagents", _SURFACE)
        _write(profiles_dir, "researcher", body)
        prof = gp.resolve_active_scope("subagent:abc", agent="researcher")
        assert prof is not None and prof.name != "subagents"
        assert gp._store().unrecoverable_files() == ()

    def test_a_cut_file_with_no_readable_bind_stays_unbound(self, profiles_dir):
        # No bind is guessed from the file name.
        _write(profiles_dir, "subagents", _SURFACE)
        (profiles_dir / "researcher.json").write_text(
            '{"name": "researcher", "bind": {"ty', encoding="utf-8"
        )
        prof = gp.resolve_active_scope("subagent:abc", agent="researcher")
        assert prof is not None and prof.name == "subagents"
        assert gp._store().unrecoverable_files() == ("researcher.json",)

    def test_a_bind_word_inside_a_string_or_nested_object_is_not_read(self, profiles_dir):
        _write(profiles_dir, "subagents", _SURFACE)
        text = (
            '{"name": "researcher", "note": "\\"bind\\": {\\"type\\": \\"task\\"}", '
            '"x": {"bind": {"type": "task", "id": "researcher"}}, "tools": {'
        )
        (profiles_dir / "researcher.json").write_text(text, encoding="utf-8")
        prof = gp.resolve_active_scope("subagent:abc", agent="researcher")
        assert prof is not None and prof.name == "subagents"

    def test_a_standalone_host_with_a_cut_file_still_starts(self, profiles_dir):
        (profiles_dir / "researcher.json").write_text(_cut_after_bind(_TASK), encoding="utf-8")
        gp.assert_profiles_within_ceiling(None)

    def test_a_governed_fleet_still_aborts_boot(self, profiles_dir):
        from kiro_crew.platform.context import PlatformCompositionError

        (profiles_dir / "researcher.json").write_text(_cut_after_bind(_TASK), encoding="utf-8")
        with pytest.raises(PlatformCompositionError):
            gp.assert_profiles_within_ceiling(
                parse_policy({"version": 1, "boot": {"fail_closed": True}})
            )
        assert gp._store().unrecoverable_files() == ("researcher.json",)
