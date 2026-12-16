"""The permission floor reads ``hooks`` from the live cache entry and decides as a full load.

``permission_floor.refusal_for`` needs only the config's ``hooks`` section on each tool
call. ``config.floor_hooks.live_hooks_section`` serves that section
from the one validated-data cache entry the next ``KiroCrewConfig.load()`` would serve,
and runs the full ``load()`` on anything else. Each test compares the floor's decision
with a reference that forces the read back to ``KiroCrewConfig.load().hooks``, after one
input change at a time, asking the floor first so a read it kept from before the change
would show. The fingerprint is scripted where the case depends on it, so nothing here
waits on a clock.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable, Iterator
from pathlib import Path
from types import SimpleNamespace

import pytest

from kiro_crew import permission_floor
from kiro_crew.acp.types import AcpEvent
from kiro_crew.atomic_write import replace_with_retry
from kiro_crew.config import floor_hooks, loader, loosening_provenance, paths, resolution
from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.config.validation import _CONFIG_CACHE


def _shell(command: str) -> AcpEvent:
    return AcpEvent(
        kind="permission",
        title=f"Running: {command}",
        tool_kind="execute",
        raw_tool_params={"command": command},
        is_shell=True,
        raw_params_trusted=True,
        request_id="r1",
    )


_EVENTS = (
    _shell("ls -la"),
    _shell("frobnicate --now"),
    _shell("rm -rf /tmp/floor-probe"),
    AcpEvent(
        kind="permission", title="Running: @probesrv/do_it", tool_kind="other", request_id="r2"
    ),
)

_DENY_FROB = {"auto_deny_tools": ["frobnicate*", "Running: frob*"]}
_DENY_LS = {"auto_deny_tools": ["ls*", "Running: ls*"]}


def _floor() -> list[str | None]:
    """The floor's answer for every event, in both modes."""
    return [
        permission_floor.refusal_for(event, security_only=mode, session_key="" if mode else "p:1")
        for event in _EVENTS
        for mode in (True, False)
    ]


def _reference(monkeypatch: pytest.MonkeyPatch) -> list[str | None]:
    """The same answers with the floor's read forced to ``KiroCrewConfig.load().hooks``."""
    with monkeypatch.context() as m:
        m.setattr(floor_hooks, "live_hooks_section", lambda load: load().hooks)
        return _floor()


def _same(monkeypatch: pytest.MonkeyPatch, step: str) -> list[str | None]:
    floor = _floor()
    reference = _reference(monkeypatch)
    assert floor == reference, step
    return floor


@pytest.fixture(autouse=True)
def _fabric_on(_floor_monkeypatch: pytest.MonkeyPatch) -> None:
    """The section read is the runtime fabric's; off, the floor reads ``load().hooks``."""
    _floor_monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "1")


@pytest.fixture
def home(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[Path]:
    data_home = tmp_path / "data-home"
    data_home.mkdir()
    monkeypatch.setenv("KIROCREW_HOME", str(data_home))
    monkeypatch.setattr(paths, "_resolved_home", None, raising=False)
    # The process-wide degraded set, fresh for this test and bound where the loader reads it.
    degraded: set[str] = set()
    monkeypatch.setattr(resolution, "_OBSERVED_DEGRADED_SECTIONS", degraded)
    monkeypatch.setattr(loader, "_OBSERVED_DEGRADED_SECTIONS", degraded)
    loader._invalidate_config_cache()
    # A file the write-back has nothing left to add to, so a load leaves the cache entry
    # it filled in place instead of rewriting the file and clearing it.
    (data_home / "config.json").write_text("{}", encoding="utf-8")
    KiroCrewConfig.load()
    (data_home / _SETTLED).write_text((data_home / "config.json").read_text(encoding="utf-8"))
    (data_home / "config.json").unlink()
    loader._invalidate_config_cache()
    yield data_home
    loader._invalidate_config_cache()


_SETTLED = "settled-template.json"


def _write(home: Path, doc: object, name: str = "config.json", *, in_place: bool = False) -> None:
    if isinstance(doc, dict) and name == "config.json":
        doc = {**json.loads((home / _SETTLED).read_text(encoding="utf-8")), **doc}
    text = doc if isinstance(doc, str) else json.dumps(doc)
    target = home / name
    if in_place and target.exists():
        with open(target, "r+", encoding="utf-8") as handle:
            handle.write(text)
            handle.truncate()
        return
    staged = home / f"{name}.tmp"
    staged.write_text(text, encoding="utf-8")
    replace_with_retry(staged, target)


def _script_fingerprint(monkeypatch: pytest.MonkeyPatch) -> Callable[[str], None]:
    """Replace the files' fingerprint with a value the test sets; returns the setter."""
    current = ["A"]
    monkeypatch.setattr(loader, "_config_fingerprint", lambda: ("scripted", current[0]))

    def set_to(value: str) -> None:
        current[0] = value

    return set_to


def test_every_input_changed_one_at_a_time_gives_the_full_loads_decision(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = home / "config.json"
    local = home / "config.local.json"
    denied = home / "denied_commands.json"
    steps: list[tuple[str, Callable[[], object]]] = [
        ("no config files", lambda: None),
        ("config.json with hooks", lambda: _write(home, {"hooks": _DENY_FROB})),
        ("hooks changed in place", lambda: _write(home, {"hooks": _DENY_LS}, in_place=True)),
        ("confirm_tools named", lambda: _write(home, {"hooks": {"confirm_tools": ["@probesrv*"]}})),
        (
            "auto_approve_tools",
            lambda: _write(home, {"hooks": {"auto_approve_tools": ["@probesrv/*"]}}),
        ),
        ("hooks not an object", lambda: _write(home, {"hooks": "not-an-object"})),
        ("hooks an object again", lambda: _write(home, {"hooks": _DENY_FROB})),
        (
            "overlay created",
            lambda: _write(home, {"hooks": {"auto_deny_tools": []}}, "config.local.json"),
        ),
        (
            "overlay confirms all",
            lambda: _write(home, {"hooks": {"confirm_tools": ["*"]}}, "config.local.json"),
        ),
        ("overlay torn", lambda: _write(home, "{ torn", "config.local.json")),
        ("overlay deleted", lambda: local.unlink()),
        ("config.json torn", lambda: _write(home, "{ torn")),
        ("config.json repaired", lambda: _write(home, {"hooks": _DENY_FROB})),
        ("config.json unreadable", lambda: config.chmod(0)),
        ("config.json readable", lambda: config.chmod(0o600)),
        (
            "keystone deny rule",
            lambda: _write(home, {"user_added": [{"id": "u1", "pattern": "^ls\\b"}]}, denied.name),
        ),
        ("keystone disable_all", lambda: _write(home, {"disable_all": True}, denied.name)),
        ("keystone deleted", lambda: denied.unlink()),
        ("in-process save", lambda: _save_hooks(_DENY_LS)),
        ("config.json deleted", lambda: config.unlink()),
        ("config.json back", lambda: _write(home, {"hooks": _DENY_FROB})),
    ]
    for step, change in steps:
        change()
        _same(monkeypatch, step)
    other = home.parent / "other-home"
    other.mkdir()
    (other / _SETTLED).write_text((home / _SETTLED).read_text(encoding="utf-8"))
    _write(other, {"hooks": _DENY_LS})
    monkeypatch.setenv("KIROCREW_HOME", str(other))
    _same(monkeypatch, "data home switched")
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    _same(monkeypatch, "data home switched back")


def _save_hooks(hooks: dict) -> None:
    cfg = KiroCrewConfig.load()
    cfg.hooks = hooks
    cfg.save()


def test_a_held_edit_under_the_seal_gives_the_full_loads_decision(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write(home, {"hooks": _DENY_FROB})
    monkeypatch.setattr(loosening_provenance, "enforcement_active", lambda: True)
    endorsed = loosening_provenance._endorsed_path("config.json")
    endorsed.parent.mkdir(parents=True, exist_ok=True)
    endorsed.write_text(json.dumps({"hooks": _DENY_FROB}), encoding="utf-8")
    loader._invalidate_config_cache()
    _same(monkeypatch, "endorsed copy equals the file")
    _write(home, {"hooks": _DENY_LS})
    held = _same(monkeypatch, "file differs from its endorsed copy")
    _write(home, {"hooks": {}})
    assert _same(monkeypatch, "another held edit") == held


def test_a_fingerprint_that_returns_to_an_earlier_value_is_read_again(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    set_to = _script_fingerprint(monkeypatch)
    _write(home, {"hooks": _DENY_FROB})
    first = _same(monkeypatch, "A")
    set_to("B")
    _write(home, {"hooks": {}})
    KiroCrewConfig.load()  # another reader caches B
    assert _CONFIG_CACHE.section(("scripted", "B"), "hooks") == {"hooks": {}}
    set_to("A")
    _write(home, {"hooks": _DENY_LS})
    after = _same(monkeypatch, "A again, other bytes")
    assert after != first  # the bytes written last decide, not the first read under A


def test_a_rewrite_the_fingerprint_does_not_show_stays_as_stale_as_the_load(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _script_fingerprint(monkeypatch)
    _write(home, {"hooks": _DENY_FROB})
    before = _same(monkeypatch, "first bytes")
    assert _CONFIG_CACHE.section(("scripted", "A"), "hooks") == {"hooks": _DENY_FROB}
    _write(home, {"hooks": _DENY_LS})
    # The cache keeps the first bytes under the unchanged fingerprint; so does the floor.
    assert _same(monkeypatch, "rewrite under one fingerprint") == before


def test_a_replaced_loader_is_the_one_the_floor_reads(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write(home, {"hooks": {}})
    KiroCrewConfig.load()  # a live entry the double must not be bypassed for
    assert _CONFIG_CACHE.section(loader._config_fingerprint(), "hooks") == {"hooks": {}}
    double = SimpleNamespace(load=lambda: SimpleNamespace(hooks=_DENY_FROB))
    monkeypatch.setattr(permission_floor, "KiroCrewConfig", double)
    reasons = _floor()
    assert reasons[2] is not None and reasons[3] is not None  # frobnicate, both modes


def test_hooks_not_an_object_on_a_hit_warns_and_marks_the_section_degraded(
    home: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    _write(home, {"hooks": "not-an-object"})
    KiroCrewConfig.load()  # fills the cache entry the floor then hits
    assert _CONFIG_CACHE.section(loader._config_fingerprint(), "hooks") is not None
    resolution._OBSERVED_DEGRADED_SECTIONS.discard("hooks")  # the fixture's own set
    from kiro_crew.config.floor_hooks import live_hooks_section

    with caplog.at_level(logging.WARNING, logger=resolution.logger.name):
        assert live_hooks_section(KiroCrewConfig.load) == {}
    assert "hooks" in resolution._OBSERVED_DEGRADED_SECTIONS
    assert any("'hooks' section is not a JSON object" in r.getMessage() for r in caplog.records)
    _same(monkeypatch, "hooks not an object")


def test_a_miss_runs_the_full_load_and_its_write_back(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write(home, {"hooks": _DENY_FROB})
    KiroCrewConfig.load()  # settles the write-back (default crew), so only the adoption is due
    settled = json.loads((home / "config.json").read_text(encoding="utf-8"))
    settled.setdefault("agent", {})["chat_turn_timeout_secs"] = 7200
    _write(home, settled)
    permission_floor.refusal_for(_EVENTS[0])
    on_disk = json.loads((home / "config.json").read_text(encoding="utf-8"))
    # The superseded 7200 is adopted only by a load that read the file from disk.
    assert "chat_turn_timeout_secs" not in on_disk["agent"]


def test_a_raise_inside_the_read_refuses_the_call(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write(home, {"hooks": {}})
    KiroCrewConfig.load()

    def _broken(*_args: object) -> None:
        raise RuntimeError("cache unreadable")

    monkeypatch.setattr(_CONFIG_CACHE, "section", _broken)
    assert set(_floor()) == {permission_floor.REASON_GATE_UNAVAILABLE}


def test_a_cached_document_with_no_hooks_key_is_a_hit_that_decides_as_the_load(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write(home, "{}")
    KiroCrewConfig.load()  # the write-back seeds the default crew
    KiroCrewConfig.load()  # reads the settled file and caches it
    assert "hooks" not in json.loads((home / "config.json").read_text(encoding="utf-8"))
    assert _CONFIG_CACHE.section(loader._config_fingerprint(), "hooks") == {}
    assert set(_same(monkeypatch, "no hooks key, cache hit")) == {None}


def test_the_section_handed_out_is_a_copy_the_entry_does_not_share(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write(home, {"hooks": _DENY_FROB})
    KiroCrewConfig.load()
    fingerprint = loader._config_fingerprint()
    before = _same(monkeypatch, "before the handed-out copy is changed")
    handed = _CONFIG_CACHE.section(fingerprint, "hooks")
    assert handed == {"hooks": _DENY_FROB}
    handed["hooks"]["auto_deny_tools"].extend(_DENY_LS["auto_deny_tools"])
    handed["hooks"]["confirm_tools"] = ["*"]
    handed["extra"] = True
    assert _CONFIG_CACHE.section(fingerprint, "hooks") == {"hooks": _DENY_FROB}
    assert _same(monkeypatch, "after the handed-out copy is changed") == before


def test_a_first_floor_call_on_a_hit_does_not_pin_that_entry_after_the_files_change(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    set_to = _script_fingerprint(monkeypatch)
    _write(home, {"hooks": _DENY_FROB})
    KiroCrewConfig.load()
    assert _CONFIG_CACHE.section(("scripted", "A"), "hooks") == {"hooks": _DENY_FROB}
    first = _floor()  # the floor's first read in this test is a hit
    set_to("B")
    _write(home, {"hooks": _DENY_LS})
    after = _same(monkeypatch, "files changed after a first call on a hit")
    assert after != first


def test_off_the_floor_reads_the_full_load_and_never_the_cache_section(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    _write(home, {"hooks": {}})
    KiroCrewConfig.load()

    def _broken(*_args: object) -> None:
        raise RuntimeError("cache unreadable")

    monkeypatch.setattr(_CONFIG_CACHE, "section", _broken)
    assert permission_floor.REASON_GATE_UNAVAILABLE not in set(_floor())
