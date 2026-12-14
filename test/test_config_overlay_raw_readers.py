"""Raw config readers merge config.local.json over config.json, as the loader does.

``config.local.json`` is an overlay whose keys win; the loader and Settings report the
merged value. A reader that parses the files itself must use the same merge, or a
setting placed only in the overlay is shown but not used.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest


def read_merged_config_files(*paths: Path) -> dict:
    from kiro_crew.config.loader import read_merged_config_files as read

    return read(*paths)


def _write(path: Path, document: object) -> Path:
    path.write_text(json.dumps(document), encoding="utf-8")
    return path


class TestTheSharedRead:
    def test_the_overlay_wins_key_by_key(self, tmp_path: Path) -> None:
        base = _write(tmp_path / "config.json", {"a": {"x": 1, "y": 1}, "b": 1})
        local = _write(tmp_path / "config.local.json", {"a": {"y": 2}})

        assert read_merged_config_files(base, local) == {"a": {"x": 1, "y": 2}, "b": 1}

    def test_a_null_overlay_section_replaces_the_base_section(
        self, tmp_path: Path
    ) -> None:
        base = _write(
            tmp_path / "config.json", {"dashboard": {"terminal": {"enabled": False}}}
        )
        local = _write(tmp_path / "config.local.json", {"dashboard": None})

        assert read_merged_config_files(base, local) == {"dashboard": None}

    @pytest.mark.parametrize(
        "bad",
        ["{not json", "[1, 2]", "", pytest.param("[" * 100_000, id="nested-too-deep")],
    )
    def test_an_unusable_file_contributes_nothing(
        self, tmp_path: Path, bad: str
    ) -> None:
        base = _write(tmp_path / "config.json", {"b": 1})
        (tmp_path / "config.local.json").write_text(bad, encoding="utf-8")

        assert read_merged_config_files(base, tmp_path / "config.local.json") == {
            "b": 1
        }

    def test_absent_files_give_an_empty_document(self, tmp_path: Path) -> None:
        assert (
            read_merged_config_files(tmp_path / "config.json", tmp_path / "nope.json")
            == {}
        )


def test_the_knowledge_pool_reads_the_overlay(tmp_path: Path, monkeypatch) -> None:
    from kiro_crew.knowledge import llm_pool

    monkeypatch.setattr(llm_pool, "config_dir", lambda: tmp_path)
    _write(
        tmp_path / "config.json", {"knowledge": {"a": 1}, "agent": {"model": "base"}}
    )
    _write(tmp_path / "config.local.json", {"agent": {"model": "local"}})

    data = llm_pool._read_config()

    assert data["agent"]["model"] == "local"
    assert data["knowledge"] == {"a": 1}


def test_the_terminal_settings_read_the_overlay(tmp_path: Path, monkeypatch) -> None:
    from kiro_crew.dashboard.handlers import terminal_session

    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    _write(tmp_path / "config.json", {"dashboard": {"terminal": {"enabled": True}}})
    _write(
        tmp_path / "config.local.json", {"dashboard": {"terminal": {"enabled": False}}}
    )

    assert terminal_session._read_terminal_config() == {"enabled": False}


@pytest.mark.parametrize(
    ("key", "base", "local"),
    [
        pytest.param(
            "read_buffer_limit_bytes", None, 5_000_000, id="read-limit-overlay-only"
        ),
        pytest.param(
            "read_buffer_limit_bytes",
            2_000_000,
            9_000_000,
            id="read-limit-overlay-wins",
        ),
        pytest.param(
            "read_buffer_limit_bytes", 2_000_000, None, id="read-limit-base-only"
        ),
        pytest.param("read_buffer_limit_bytes", None, None, id="read-limit-default"),
        pytest.param(
            "response_spill_threshold_bytes", None, 0, id="spill-overlay-zero"
        ),
        pytest.param(
            "response_spill_threshold_bytes", None, 123_456, id="spill-overlay-only"
        ),
        pytest.param(
            "response_spill_threshold_bytes", 100_000, 0, id="spill-overlay-zero-wins"
        ),
        pytest.param(
            "response_spill_threshold_bytes", 100_000, None, id="spill-base-only"
        ),
        pytest.param("response_spill_threshold_bytes", None, None, id="spill-default"),
    ],
)
def test_the_mcp_broker_tunables_read_the_overlay(
    tmp_path: Path, monkeypatch, key, base, local
) -> None:
    # Imported before the case's files exist, so pool's import-time read cannot see them.
    from kiro_crew.mcp_gateway import pool, read_limits

    reader, default = {
        "read_buffer_limit_bytes": (
            read_limits.config_read_buffer_limit,
            read_limits._DEFAULT_READ_BUFFER_LIMIT,
        ),
        "response_spill_threshold_bytes": (
            lambda: pool._resolve_spill_threshold(read_config=True),
            pool._DEFAULT_SPILL_THRESHOLD,
        ),
    }[key]
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    monkeypatch.delenv("KIROCREW_MCP_SPILL_THRESHOLD", raising=False)
    for name, value in (("config.json", base), ("config.local.json", local)):
        if value is not None:
            _write(tmp_path / name, {"mcp_gateway": {key: value}})
    expected = next((v for v in (local, base) if v is not None), default)

    assert reader() == expected


def test_the_voice_fallback_reads_the_overlay(tmp_path: Path, monkeypatch) -> None:
    import dataclasses

    from kiro_crew.slack import handler as handler_mod

    # The live voice state is process-wide: every field is restored by monkeypatch,
    # patched in place because the handler and its owners hold the same object.
    for field in dataclasses.fields(handler_mod._vc):
        monkeypatch.setattr(
            handler_mod._vc, field.name, getattr(handler_mod._vc, field.name)
        )
    base = _write(tmp_path / "config.json", {"voice_reply": {"enabled": False}})
    local = _write(
        tmp_path / "config.local.json", {"voice_reply": {"auto_speak": True}}
    )
    monkeypatch.setattr(handler_mod, "config_path", lambda: base)
    monkeypatch.setattr(handler_mod, "config_local_path", lambda: local)

    handler_mod.load_voice_reply_config(None)

    assert handler_mod._vc.auto_speak is True


@pytest.mark.parametrize(
    ("base", "local", "expected"),
    [
        pytest.param(None, 7, 7, id="overlay-only"),
        pytest.param(5, 7, 7, id="overlay-wins"),
        pytest.param(5, None, 5, id="base-only"),
        pytest.param(None, None, 3, id="default"),
    ],
)
def test_the_background_turn_cap_reads_the_overlay(
    tmp_path: Path, monkeypatch, base, local, expected
) -> None:
    from kiro_crew.dashboard.state_parts import dashboard_services

    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    for name, value in (("config.json", base), ("config.local.json", local)):
        if value is not None:
            _write(tmp_path / name, {"dashboard": {"max_background_turns": value}})

    class _State:
        MAX_BACKGROUND_TURNS = 3
        MAX_BACKGROUND_TURNS_CEIL = 16
        _log = __import__("logging").getLogger("test")
        background_turn_sizing = dashboard_services.background_turn_sizing

    assert dashboard_services.effective_max_background_turns(_State()) == expected


@pytest.mark.parametrize(
    ("base", "local", "expected"),
    [
        pytest.param(None, 2, 2, id="overlay-only"),
        pytest.param(4, 2, 2, id="overlay-wins"),
        pytest.param(4, None, 4, id="base-only"),
        pytest.param(None, None, -1, id="default"),
    ],
)
def test_the_xdist_auto_cap_reads_the_overlay(
    tmp_path: Path, monkeypatch, base, local, expected
) -> None:
    from kiro_crew import resource_status

    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    for name, value in (("config.json", base), ("config.local.json", local)):
        if value is not None:
            _write(tmp_path / name, {"resource_limits": {"xdist_auto_cap": value}})

    assert resource_status._xdist_cap_config() == expected
