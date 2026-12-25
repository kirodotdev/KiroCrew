"""Every reader of ``memory.pinned_memory`` gives the runtime's answer, over real files.

The runtime (``configured_mode``), the Memory settings GET (which the Memory page's
switch reads back), the ``setting.change`` card read, the All Settings body,
``diagnose_settings`` (``non_default_settings``) and ``kirocrew config get`` all go
through ``pinned_memory.effective_mode``. Each row writes real ``config.json`` /
``config.local.json`` files into a temporary home and loads them through
``KiroCrewConfig.load()``, so a broken file reaches every reader the way it does in
a running gateway.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import re
from pathlib import Path

import pytest
from aiohttp.test_utils import make_mocked_request

from kiro_crew import pinned_memory as pm
from kiro_crew.config import load_memo, loader_document
from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.dashboard import change_cards_settings as cards
from kiro_crew.dashboard.handlers import memory as memory_handlers
from kiro_crew.dashboard.handlers.change_cards import _config_before
from kiro_crew.dashboard.handlers.core_config_view import _config_body

_ABSENT = object()


def _doc(value: object) -> bytes | object:
    if value is _ABSENT or isinstance(value, bytes):
        return value
    return json.dumps(value).encode("utf-8")


#: (id, config.json, config.local.json, expected mode). ``_ABSENT`` writes no file;
#: bytes are written as they are.
_ROWS = [
    ("no-config-files", _ABSENT, _ABSENT, "enforce"),
    ("base-without-memory-key", {"memory": {"history_max_days": 7}}, _ABSENT, "enforce"),
    ("base-stored-off", {"memory": {"pinned_memory": "off"}}, _ABSENT, "off"),
    ("base-stored-enforce", {"memory": {"pinned_memory": "enforce"}}, _ABSENT, "enforce"),
    ("base-invalid-json", b'{"memory": {"pinned_memory": "off"', _ABSENT, "off"),
    ("base-not-an-object", ["memory"], _ABSENT, "off"),
    ("base-memory-not-object", {"memory": "off"}, _ABSENT, "off"),
    (
        "base-memory-list-overlay-object",
        {"memory": []},
        {"memory": {"pinned_memory": "enforce"}},
        "enforce",
    ),
    (
        "healthy-overlay-without-memory",
        {"memory": {"pinned_memory": "off"}},
        {"timezone": "UTC"},
        "off",
    ),
    ("overlay-invalid-json", {"memory": {"pinned_memory": "off"}}, b"{not json", "off"),
    ("overlay-memory-null", {"memory": {"pinned_memory": "off"}}, {"memory": None}, "off"),
    ("overlay-not-utf8", {"memory": {"pinned_memory": "off"}}, b'{"a": "\xff\xfe"}', "off"),
    (
        "overlay-enforce-over-base-off",
        {"memory": {"pinned_memory": "off"}},
        {"memory": {"pinned_memory": "enforce"}},
        "enforce",
    ),
]


@pytest.fixture
def home(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    monkeypatch.setenv("KIRO_HOME", str(tmp_path / "kiro"))
    loader_document._invalidate_config_cache()
    load_memo.forget("pinned_memory.mode")
    yield home
    loader_document._invalidate_config_cache()
    load_memo.forget("pinned_memory.mode")


def _settings_get() -> str:
    request = make_mocked_request("GET", "/api/memory/settings")
    response = asyncio.run(memory_handlers.api_memory_settings(request))
    assert response.status == 200
    return json.loads(response.body)["pinned_memory"]


def _diagnose_non_default() -> str:
    for row in cards.non_default_settings():
        if row["key"] == "memory.pinned_memory":
            return row["current"]
    return KiroCrewConfig().memory.pinned_memory


def _cli_config_get(capsys) -> str:
    from kiro_crew.cli_config import _run_config_cmd

    capsys.readouterr()
    _run_config_cmd(argparse.Namespace(config_action="get", key="memory.pinned_memory"))
    return capsys.readouterr().out.strip()


def _write(home, base: object, overlay: object) -> None:
    for name, value in (("config.json", _doc(base)), ("config.local.json", _doc(overlay))):
        if value is not _ABSENT:
            (home / name).write_bytes(value)  # type: ignore[arg-type]


def _readers(capsys) -> dict[str, str]:
    """Every reader of the mode, the runtime first; each loads the config itself."""
    return {
        "runtime": pm.configured_mode(),
        "settings_get": _settings_get(),
        "setting_card": cards.read_setting_value(
            cards.resolve_setting({"path": "memory.pinned_memory"})
        ),
        "all_settings": _config_body(KiroCrewConfig.load())["memory"]["pinned_memory"],
        "diagnose_non_default": _diagnose_non_default(),
        "cli_config_get": _cli_config_get(capsys),
        # The before value a PATCH of this key records for the change line.
        "patch_before": _config_before(
            ("PATCH", "/api/config/kirocrew"), {"path": "memory.pinned_memory"}
        ),
    }


@pytest.mark.parametrize(
    ("base", "overlay", "expected"),
    [row[1:] for row in _ROWS],
    ids=[row[0] for row in _ROWS],
)
def test_every_reader_gives_the_runtime_mode(home, capsys, base, overlay, expected) -> None:
    _write(home, base, overlay)
    loader_document._invalidate_config_cache()
    load_memo.forget("pinned_memory.mode")

    cfg = KiroCrewConfig.load()
    assert pm.effective_mode(cfg) == expected
    # The same load the first assertion used, so the comparison is exact.
    assert _config_body(cfg)["memory"]["pinned_memory"] == expected
    readers = _readers(capsys)
    assert readers == dict.fromkeys(readers, expected)


def test_a_repaired_overlay_reads_the_base_value_again_without_a_restart(home, capsys) -> None:
    # The sticky degraded set is NOT reset between the two reads: a repaired overlay
    # must give the base value back on the next read, memoized runtime included.
    _write(home, {"memory": {"pinned_memory": "enforce"}}, {"memory": None})
    loader_document._invalidate_config_cache()
    load_memo.forget("pinned_memory.mode")
    broken = _readers(capsys)
    assert broken == dict.fromkeys(broken, "off")

    _write(home, _ABSENT, {})
    loader_document._invalidate_config_cache()
    healed = _readers(capsys)
    assert healed == dict.fromkeys(healed, "enforce")


_SRC = Path(__file__).resolve().parent.parent / "src" / "kiro_crew"
#: Files that may read the stored mode directly: the one decider and the loader
#: that builds the section. Every other reader goes through ``effective_mode``.
#: The direct reads allowed, as (file, stripped line): the decider's one read, the
#: helper's definition and the loader that builds the section.
_DIRECT_READ_ALLOWED = {
    (
        "pinned_memory.py",
        'return pinned_memory_mode_from(getattr(config.memory, "pinned_memory", None))',
    ),
    ("config/memory_sections.py", "def pinned_memory_mode_from(raw: object) -> str:"),
    (
        "config/section_builders.py",
        'pinned_memory=pinned_memory_mode_from(section.get("pinned_memory")),',
    ),
}
_DIRECT_READ = re.compile(
    r"\.memory\.pinned_memory\b"
    r"|getattr\([^,()]*memory[^,()]*,\s*[\"']pinned_memory[\"']"
    r"|pinned_memory_mode_from\("
)


def test_no_reader_outside_effective_mode_reads_the_stored_mode() -> None:
    hits = []
    for path in sorted(_SRC.rglob("*.py")):
        rel = path.relative_to(_SRC).as_posix()
        for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if _DIRECT_READ.search(line) and (rel, line.strip()) not in _DIRECT_READ_ALLOWED:
                hits.append(f"{rel}:{lineno}: {line.strip()}")
    assert hits == [], "read the mode through pinned_memory.effective_mode:\n" + "\n".join(hits)
