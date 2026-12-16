"""Tests for config.local.json overlay mechanism."""

from __future__ import annotations

import errno
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from kiro_crew import atomic_write as aw
from kiro_crew import platform_compat, windows_acl
from kiro_crew.config import loader_pipeline
from kiro_crew.config.loader import (
    DEGRADED_WHOLE_CONFIG,
    KiroCrewConfig,
    _deep_merge,
    _subtract_overlay,
    config_local_path,
)
from kiro_crew.config.resolution import observed_degraded_sections


class TestDeepMerge:
    """Unit tests for the _deep_merge helper."""

    def test_flat_override(self) -> None:
        base = {"a": 1, "b": 2}
        overlay = {"b": 99}
        assert _deep_merge(base, overlay) == {"a": 1, "b": 99}

    def test_nested_merge(self) -> None:
        base = {"agent": {"model": "auto", "yolo": False}, "timezone": ""}
        overlay = {"agent": {"yolo": True}}
        result = _deep_merge(base, overlay)
        assert result["agent"]["yolo"] is True
        assert result["agent"]["model"] == "auto"
        assert result["timezone"] == ""

    def test_overlay_adds_new_keys(self) -> None:
        base = {"a": 1}
        overlay = {"b": 2, "c": {"nested": True}}
        result = _deep_merge(base, overlay)
        assert result == {"a": 1, "b": 2, "c": {"nested": True}}

    def test_overlay_replaces_non_dict_with_dict(self) -> None:
        base = {"a": "string_value"}
        overlay = {"a": {"nested": True}}
        result = _deep_merge(base, overlay)
        assert result == {"a": {"nested": True}}

    def test_overlay_replaces_dict_with_scalar(self) -> None:
        base = {"a": {"nested": True}}
        overlay = {"a": "replaced"}
        result = _deep_merge(base, overlay)
        assert result == {"a": "replaced"}

    def test_empty_overlay(self) -> None:
        base = {"a": 1, "b": {"c": 2}}
        assert _deep_merge(base, {}) == base

    def test_empty_base(self) -> None:
        overlay = {"a": 1}
        assert _deep_merge({}, overlay) == {"a": 1}

    def test_does_not_mutate_base(self) -> None:
        base = {"a": {"b": 1}}
        overlay = {"a": {"b": 2}}
        _deep_merge(base, overlay)
        assert base["a"]["b"] == 1

    def test_deeply_nested(self) -> None:
        base = {"l1": {"l2": {"l3": {"value": "original", "keep": True}}}}
        overlay = {"l1": {"l2": {"l3": {"value": "overridden"}}}}
        result = _deep_merge(base, overlay)
        assert result["l1"]["l2"]["l3"]["value"] == "overridden"
        assert result["l1"]["l2"]["l3"]["keep"] is True


class TestConfigOverlayLoad:
    """Integration tests for config.local.json merging during load()."""

    def test_local_overlay_merges_on_load(self, tmp_path: Path) -> None:
        config_dir = tmp_path / ".kirocrew"
        config_dir.mkdir()
        base_config = {
            "agent": {"yolo": False, "model": "opus", "provider": "acp"},
        }
        (config_dir / "config.json").write_text(json.dumps(base_config))
        local_config = {"agent": {"yolo": True, "model": "auto"}}
        (config_dir / "config.local.json").write_text(json.dumps(local_config))

        with patch("kiro_crew.config.loader.config_dir", return_value=config_dir):
            cfg = KiroCrewConfig.load()

        assert cfg.agent.dangerously_skip_permissions is True
        assert cfg.agent.model == "auto"
        assert cfg.agent.provider == "acp"

    def test_load_without_local_file(self, tmp_path: Path) -> None:
        config_dir = tmp_path / ".kirocrew"
        config_dir.mkdir()
        base_config = {"agent": {"yolo": False}}
        (config_dir / "config.json").write_text(json.dumps(base_config))

        with patch("kiro_crew.config.loader.config_dir", return_value=config_dir):
            cfg = KiroCrewConfig.load()

        assert cfg.agent.dangerously_skip_permissions is False

    @pytest.mark.parametrize(
        "local_text",
        [
            pytest.param("not valid json {{{", id="invalid_local_json"),
            pytest.param('"just a string"', id="non_dict_local_json"),
        ],
    )
    def test_bad_local_json_ignored(self, tmp_path: Path, local_text: str) -> None:
        config_dir = tmp_path / ".kirocrew"
        config_dir.mkdir()
        base_config = {"agent": {"yolo": False}}
        (config_dir / "config.json").write_text(json.dumps(base_config))
        (config_dir / "config.local.json").write_text(local_text)

        with patch("kiro_crew.config.loader.config_dir", return_value=config_dir):
            cfg = KiroCrewConfig.load()

        assert cfg.agent.dangerously_skip_permissions is False

    def test_local_overlay_adds_new_section(self, tmp_path: Path) -> None:
        config_dir = tmp_path / ".kirocrew"
        config_dir.mkdir()
        base_config = {"agent": {"provider": "acp"}}
        (config_dir / "config.json").write_text(json.dumps(base_config))
        local_config = {"dashboard": {"auto_open_browser": False}}
        (config_dir / "config.local.json").write_text(json.dumps(local_config))

        with patch("kiro_crew.config.loader.config_dir", return_value=config_dir):
            cfg = KiroCrewConfig.load()

        assert cfg.dashboard.auto_open_browser is False

    def test_overlay_applies_when_config_json_missing(self, tmp_path: Path) -> None:
        config_dir = tmp_path / ".kirocrew"
        config_dir.mkdir()
        local_config = {"agent": {"yolo": True, "provider": "acp"}}
        (config_dir / "config.local.json").write_text(json.dumps(local_config))

        with patch("kiro_crew.config.loader.config_dir", return_value=config_dir):
            cfg = KiroCrewConfig.load()

        assert cfg.agent.dangerously_skip_permissions is True
        assert cfg.agent.provider == "acp"

    def test_overlay_applies_when_config_json_invalid(self, tmp_path: Path) -> None:
        config_dir = tmp_path / ".kirocrew"
        config_dir.mkdir()
        (config_dir / "config.json").write_text("not json {{{")
        local_config = {"agent": {"yolo": True}}
        (config_dir / "config.local.json").write_text(json.dumps(local_config))

        with patch("kiro_crew.config.loader.config_dir", return_value=config_dir):
            cfg = KiroCrewConfig.load()

        assert cfg.agent.dangerously_skip_permissions is True

    def test_a_transient_base_read_failure_is_not_cached(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """One failed read of config.json must not pin its settings at defaults.

        A failed base read (EIO, which no retry covers) still builds from the
        overlay; caching that under the same stat fingerprint would pin defaults, so
        the next load must read the base again.
        """
        config_dir = tmp_path / ".kirocrew"
        config_dir.mkdir()
        base_file = config_dir / "config.json"
        base_file.write_text(json.dumps({"timezone": "Asia/Shanghai"}))
        (config_dir / "config.local.json").write_text(
            json.dumps({"dashboard": {"auto_open_browser": False}})
        )

        real_read_text = Path.read_text
        failures = {"left": 1}

        def _flaky_read_text(self: Path, *args, **kwargs):
            if self == base_file and failures["left"]:
                failures["left"] -= 1
                raise OSError(errno.EIO, "I/O error", str(self))
            return real_read_text(self, *args, **kwargs)

        monkeypatch.setattr(Path, "read_text", _flaky_read_text)
        with patch("kiro_crew.config.loader.config_dir", return_value=config_dir):
            first = KiroCrewConfig.load()
            second = KiroCrewConfig.load()

        assert failures["left"] == 0, "the injected failure never fired"
        assert first.timezone == "", "the failed read did not degrade (test is vacuous)"
        assert first.dashboard.auto_open_browser is False
        assert second.timezone == "Asia/Shanghai"
        assert second.dashboard.auto_open_browser is False

    def test_a_windows_sharing_violation_on_the_base_is_retried_not_degraded(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A read that loses one Windows sharing-violation window reads the base on
        the retry, so the load neither drops its settings nor marks the file
        degraded, which would stick for the life of the process."""
        config_dir = tmp_path / ".kirocrew"
        config_dir.mkdir()
        base_file = config_dir / "config.json"
        base_file.write_text(json.dumps({"timezone": "Asia/Shanghai"}))

        real_read_text = Path.read_text
        failures = {"left": 1}

        def _locked_once(self: Path, *args, **kwargs):
            if self == base_file and failures["left"]:
                failures["left"] -= 1
                raise PermissionError(13, "being used by another process", str(self))
            return real_read_text(self, *args, **kwargs)

        monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
        monkeypatch.setattr(aw, "_REPLACE_BACKOFF_SECONDS", 0)
        monkeypatch.setattr(Path, "read_text", _locked_once)
        with patch("kiro_crew.config.loader.config_dir", return_value=config_dir):
            loaded = KiroCrewConfig.load()

        assert failures["left"] == 0, "the injected sharing violation never fired"
        assert loaded.timezone == "Asia/Shanghai"
        assert DEGRADED_WHOLE_CONFIG not in loaded.degraded_sections
        assert DEGRADED_WHOLE_CONFIG not in observed_degraded_sections()

    def test_save_does_not_leak_overlay_into_config_json(self, tmp_path: Path) -> None:
        config_dir = tmp_path / ".kirocrew"
        config_dir.mkdir()
        base_config = {"agent": {"yolo": False, "provider": "acp"}}
        (config_dir / "config.json").write_text(json.dumps(base_config))
        local_config = {"agent": {"yolo": True, "model": "auto"}}
        (config_dir / "config.local.json").write_text(json.dumps(local_config))

        with patch("kiro_crew.config.loader.config_dir", return_value=config_dir):
            cfg = KiroCrewConfig.load()
            assert cfg.agent.dangerously_skip_permissions is True
            assert cfg.agent.model == "auto"
            cfg.save()
            saved = json.loads((config_dir / "config.json").read_text(encoding="utf-8"))

        # The overlay's True never lands in config.json; the base keeps its own
        # False under the spelling it stored.
        assert "dangerously_skip_permissions" not in saved.get("agent", {})
        assert saved["agent"]["yolo"] is False
        assert "model" not in saved.get("agent", {})

    def test_save_keeps_a_base_value_the_overlay_also_sets(self, tmp_path: Path) -> None:
        config_dir = tmp_path / ".kirocrew"
        config_dir.mkdir()
        base_config = {"timezone": "Asia/Tokyo", "dashboard": {"theme_mode": "light"}}
        (config_dir / "config.json").write_text(json.dumps(base_config))
        local_config = {"timezone": "Asia/Tokyo", "dashboard": {"theme_mode": "dark"}}
        (config_dir / "config.local.json").write_text(json.dumps(local_config))

        with patch("kiro_crew.config.loader.config_dir", return_value=config_dir):
            cfg = KiroCrewConfig.load()
            assert cfg.dashboard.theme_mode == "dark"
            cfg.save()
            saved = json.loads((config_dir / "config.json").read_text(encoding="utf-8"))

        # The base file keeps what it stored, equal to the overlay or not.
        assert saved["timezone"] == "Asia/Tokyo"
        assert saved["dashboard"]["theme_mode"] == "light"

    @pytest.mark.parametrize("spelling", ["yolo", "dangerouslySkipPermissions"])
    def test_save_keeps_an_older_overlay_spelling_out_of_config_json(
        self, tmp_path: Path, spelling: str
    ) -> None:
        config_dir = tmp_path / ".kirocrew"
        config_dir.mkdir()
        (config_dir / "config.json").write_text(json.dumps({"agent": {"provider": "acp"}}))
        (config_dir / "config.local.json").write_text(json.dumps({"agent": {spelling: True}}))

        with patch("kiro_crew.config.loader.config_dir", return_value=config_dir):
            cfg = KiroCrewConfig.load()
            assert cfg.agent.dangerously_skip_permissions is True
            cfg.save()
            saved = json.loads((config_dir / "config.json").read_text(encoding="utf-8"))
            (config_dir / "config.local.json").unlink()
            reloaded = KiroCrewConfig.load()

        # The overlay owns the value under its older name; config.json never gets it.
        assert "dangerously_skip_permissions" not in saved.get("agent", {})
        assert reloaded.agent.dangerously_skip_permissions is False

    def test_save_matches_an_overlay_spelling_the_reader_skips_as_the_reader_does(
        self, tmp_path: Path
    ) -> None:
        config_dir = tmp_path / ".kirocrew"
        config_dir.mkdir()
        base = {"agent": {"provider": "acp", "dangerously_skip_permissions": False}}
        (config_dir / "config.json").write_text(json.dumps(base))
        overlay = {"agent": {"dangerouslySkipPermissions": 0, "yolo": True}}
        (config_dir / "config.local.json").write_text(json.dumps(overlay))

        with patch("kiro_crew.config.loader.config_dir", return_value=config_dir):
            cfg = KiroCrewConfig.load()
            assert cfg.agent.dangerously_skip_permissions is False
            cfg.save()
            saved = json.loads((config_dir / "config.json").read_text(encoding="utf-8"))
            reloaded = KiroCrewConfig.load()

        # The non-bool spelling is skipped, so the base file keeps its own value.
        assert saved["agent"]["dangerously_skip_permissions"] is False
        assert reloaded.agent.dangerously_skip_permissions is False

    def test_save_keeps_an_older_knowledge_spelling_out_of_config_json(
        self, tmp_path: Path
    ) -> None:
        config_dir = tmp_path / ".kirocrew"
        config_dir.mkdir()
        (config_dir / "config.json").write_text(json.dumps({"agent": {"provider": "acp"}}))
        overlay = {"knowledge": {"auto_ingest_doc_links": True}}
        (config_dir / "config.local.json").write_text(json.dumps(overlay))

        with patch("kiro_crew.config.loader.config_dir", return_value=config_dir):
            cfg = KiroCrewConfig.load()
            assert cfg.knowledge.auto_add_documents is True
            cfg.save()
            saved = json.loads((config_dir / "config.json").read_text(encoding="utf-8"))

        assert "auto_add_documents" not in saved.get("knowledge", {})

    @pytest.mark.parametrize(
        ("section", "current", "older"),
        [
            ("agent", "dangerously_skip_permissions", "yolo"),
            ("agent", "dangerously_skip_permissions", "dangerouslySkipPermissions"),
            ("knowledge", "auto_add_documents", "auto_ingest_doc_links"),
        ],
    )
    def test_save_keeps_a_base_value_the_overlay_sets_under_an_older_name(
        self, tmp_path: Path, section: str, current: str, older: str
    ) -> None:
        config_dir = tmp_path / ".kirocrew"
        config_dir.mkdir()
        base = {"agent": {"provider": "acp"}}
        base.setdefault(section, {})[current] = True
        (config_dir / "config.json").write_text(json.dumps(base))
        (config_dir / "config.local.json").write_text(json.dumps({section: {older: True}}))

        with patch("kiro_crew.config.loader.config_dir", return_value=config_dir):
            KiroCrewConfig.load().save()
            saved = json.loads((config_dir / "config.json").read_text(encoding="utf-8"))

        # config.json keeps its own value under the current name.
        assert saved[section][current] is True

    @pytest.mark.parametrize(
        ("section", "current", "older"),
        [
            ("agent", "dangerously_skip_permissions", "yolo"),
            ("agent", "dangerously_skip_permissions", "dangerouslySkipPermissions"),
            ("knowledge", "auto_add_documents", "auto_ingest_doc_links"),
        ],
    )
    def test_save_keeps_a_base_value_both_files_set_under_an_older_name(
        self, tmp_path: Path, section: str, current: str, older: str
    ) -> None:
        config_dir = tmp_path / ".kirocrew"
        config_dir.mkdir()
        base = {"agent": {"provider": "acp"}}
        base.setdefault(section, {})[older] = True
        (config_dir / "config.json").write_text(json.dumps(base))
        (config_dir / "config.local.json").write_text(json.dumps({section: {older: True}}))

        with patch("kiro_crew.config.loader.config_dir", return_value=config_dir):
            KiroCrewConfig.load().save()
            saved = json.loads((config_dir / "config.json").read_text(encoding="utf-8"))
            (config_dir / "config.local.json").unlink()
            reloaded = KiroCrewConfig.load()

        # The base value survives under the spelling config.json used.
        assert saved[section][older] is True
        assert current not in saved[section]
        assert getattr(getattr(reloaded, section), current) is True

    @pytest.mark.parametrize(
        ("section", "current", "older"),
        [
            ("agent", "dangerously_skip_permissions", "yolo"),
            ("agent", "dangerously_skip_permissions", "dangerouslySkipPermissions"),
            ("knowledge", "auto_add_documents", "auto_ingest_doc_links"),
        ],
    )
    def test_save_keeps_the_overlay_ahead_when_both_files_differ_under_an_older_name(
        self, tmp_path: Path, section: str, current: str, older: str
    ) -> None:
        config_dir = tmp_path / ".kirocrew"
        config_dir.mkdir()
        base = {"agent": {"provider": "acp"}}
        base.setdefault(section, {})[older] = True
        (config_dir / "config.json").write_text(json.dumps(base))
        (config_dir / "config.local.json").write_text(json.dumps({section: {older: False}}))

        with patch("kiro_crew.config.loader.config_dir", return_value=config_dir):
            before = getattr(getattr(KiroCrewConfig.load(), section), current)
            KiroCrewConfig.load().save()
            with_overlay = getattr(getattr(KiroCrewConfig.load(), section), current)
            (config_dir / "config.local.json").unlink()
            without_overlay = getattr(getattr(KiroCrewConfig.load(), section), current)

        # What loads does not change on save; the base value is still underneath.
        assert before is False
        assert with_overlay is False
        assert without_overlay is True

    def test_save_keeps_a_base_older_spelling_the_reader_reads_past_a_non_bool(
        self, tmp_path: Path
    ) -> None:
        config_dir = tmp_path / ".kirocrew"
        config_dir.mkdir()
        base = {"agent": {"provider": "acp", "dangerously_skip_permissions": None, "yolo": True}}
        (config_dir / "config.json").write_text(json.dumps(base))
        overlay = {"agent": {"dangerouslySkipPermissions": True}}
        (config_dir / "config.local.json").write_text(json.dumps(overlay))

        with patch("kiro_crew.config.loader.config_dir", return_value=config_dir):
            KiroCrewConfig.load().save()
            (config_dir / "config.local.json").unlink()
            reloaded = KiroCrewConfig.load()

        # The reader skips the non-bool current name and reads the base's yolo.
        assert reloaded.agent.dangerously_skip_permissions is True

    def test_save_matches_an_older_knowledge_value_in_the_form_the_reader_reads(
        self, tmp_path: Path
    ) -> None:
        config_dir = tmp_path / ".kirocrew"
        config_dir.mkdir()
        (config_dir / "config.json").write_text(json.dumps({"agent": {"provider": "acp"}}))
        overlay = {"knowledge": {"auto_ingest_doc_links": "true"}}
        (config_dir / "config.local.json").write_text(json.dumps(overlay))

        with patch("kiro_crew.config.loader.config_dir", return_value=config_dir):
            cfg = KiroCrewConfig.load()
            assert cfg.knowledge.auto_add_documents is True
            cfg.save()
            saved = json.loads((config_dir / "config.json").read_text(encoding="utf-8"))

        assert "auto_add_documents" not in saved.get("knowledge", {})

    def test_load_warns_when_config_json_is_non_dict(self, tmp_path: Path) -> None:
        config_dir = tmp_path / ".kirocrew"
        config_dir.mkdir()
        (config_dir / "config.json").write_text("[1, 2, 3]")

        with patch("kiro_crew.config.loader.config_dir", return_value=config_dir):
            cfg = KiroCrewConfig.load()

        assert cfg.agent.dangerously_skip_permissions is False

    def test_world_writable_warning_fires(self, tmp_path: Path, caplog) -> None:
        import logging
        import os

        config_dir = tmp_path / ".kirocrew"
        config_dir.mkdir()
        base = {"agent": {"provider": "acp"}}
        (config_dir / "config.json").write_text(json.dumps(base))
        local_file = config_dir / "config.local.json"
        local_file.write_text(json.dumps({"agent": {"yolo": True}}))
        os.chmod(local_file, 0o666)

        with (
            patch("kiro_crew.config.loader.config_dir", return_value=config_dir),
            patch.object(loader_pipeline, "_IS_WINDOWS", False),
            caplog.at_level(logging.WARNING, logger="kiro_crew.config.loader"),
        ):
            cfg = KiroCrewConfig.load()

        assert cfg.agent.dangerously_skip_permissions is True
        assert "world-writable" in caplog.text

    _ME_SID = "S-1-5-21-1-2-3-1001"

    def _load_on_windows(self, tmp_path: Path, security: SimpleNamespace) -> list[str]:
        """Load with the Windows branch on; return the names of the threads it started."""
        config_dir = tmp_path / ".kirocrew"
        config_dir.mkdir()
        (config_dir / "config.json").write_text(json.dumps({"agent": {"provider": "acp"}}))
        (config_dir / "config.local.json").write_text(json.dumps({"agent": {"yolo": True}}))
        started: list[str] = []

        class _InlineThread:
            def __init__(self, *, target, args, daemon, name):
                assert daemon
                self._run = lambda: target(*args)
                self._name = name

            def start(self) -> None:
                started.append(self._name)
                self._run()

        with (
            patch("kiro_crew.config.loader.config_dir", return_value=config_dir),
            patch.object(loader_pipeline, "_IS_WINDOWS", True),
            patch.object(loader_pipeline.threading, "Thread", _InlineThread),
            patch.object(platform_compat, "current_user_sid", return_value=self._ME_SID),
            patch.object(windows_acl, "describe", return_value=security),
        ):
            cfg = KiroCrewConfig.load()
        assert cfg.agent.dangerously_skip_permissions is True
        return started

    @staticmethod
    def _security(*, writers: tuple = (), owner_sid: str = _ME_SID) -> SimpleNamespace:
        return SimpleNamespace(
            owner_sid=owner_sid,
            owner_name="me",
            null_dacl=False,
            writers=writers,
            unparsable_ace_types=(),
            volume_is_local=True,
        )

    def test_windows_uses_dacl_instead_of_synthetic_mode_bits(self, tmp_path: Path, caplog) -> None:
        import logging

        with caplog.at_level(logging.WARNING, logger="kiro_crew.config.loader"):
            started = self._load_on_windows(tmp_path, self._security())

        assert started == ["mc-overlay-acl"]
        assert "world-writable" not in caplog.text
        assert "Windows ACL" not in caplog.text

    def test_windows_warns_for_an_untrusted_dacl_writer(self, tmp_path: Path, caplog) -> None:
        import logging

        offender = SimpleNamespace(
            sid="S-1-1-0",
            rights=("GENERIC_WRITE",),
            describe=lambda: "Everyone (S-1-1-0) [GENERIC_WRITE]",
        )
        with caplog.at_level(logging.WARNING, logger="kiro_crew.config.loader"):
            self._load_on_windows(tmp_path, self._security(writers=(offender,)))

        assert "unsafe or unverifiable Windows ACL" in caplog.text
        assert "S-1-1-0" in caplog.text

    def test_windows_warns_for_a_foreign_owner(self, tmp_path: Path, caplog) -> None:
        import logging

        with caplog.at_level(logging.WARNING, logger="kiro_crew.config.loader"):
            self._load_on_windows(tmp_path, self._security(owner_sid="S-1-5-21-9-9-9-2000"))

        assert "owned by another account" in caplog.text

    def test_windows_acl_check_runs_off_the_loading_thread(self, tmp_path: Path) -> None:
        """The load starts the ACL check and returns without running it inline."""
        config_dir = tmp_path / ".kirocrew"
        config_dir.mkdir()
        (config_dir / "config.json").write_text(json.dumps({"agent": {"provider": "acp"}}))
        (config_dir / "config.local.json").write_text(json.dumps({"agent": {"yolo": True}}))
        check = patch.object(loader_pipeline, "_check_overlay_acl")
        with (
            patch("kiro_crew.config.loader.config_dir", return_value=config_dir),
            patch.object(loader_pipeline, "_IS_WINDOWS", True),
            patch.object(loader_pipeline, "_OVERLAY_ACL_IN_FLIGHT", set()),
            patch.object(loader_pipeline.threading, "Thread") as thread,
            check as checked,
        ):
            KiroCrewConfig.load()

        checked.assert_not_called()
        thread.assert_called_once()
        assert thread.call_args.kwargs["target"] is checked
        thread.return_value.start.assert_called_once_with()


class TestSubtractOverlay:
    """Unit tests for the _subtract_overlay helper."""

    def test_removes_matching_leaf_values(self) -> None:
        merged = {"a": 1, "b": 2, "c": 3}
        overlay = {"b": 2}
        assert _subtract_overlay(merged, overlay) == {"a": 1, "c": 3}

    def test_keeps_values_that_differ_from_overlay(self) -> None:
        merged = {"a": 1, "b": 99}
        overlay = {"b": 2}
        assert _subtract_overlay(merged, overlay) == {"a": 1, "b": 99}

    def test_nested_subtraction(self) -> None:
        merged = {"agent": {"yolo": True, "model": "auto"}, "timezone": ""}
        overlay = {"agent": {"yolo": True}}
        result = _subtract_overlay(merged, overlay)
        assert result["agent"] == {"model": "auto"}
        assert result["timezone"] == ""

    def test_removes_empty_parent_after_subtraction(self) -> None:
        merged = {"agent": {"yolo": True}, "other": 1}
        overlay = {"agent": {"yolo": True}}
        result = _subtract_overlay(merged, overlay)
        assert "agent" not in result
        assert result["other"] == 1

    def test_skips_keys_not_in_merged(self) -> None:
        merged = {"a": 1}
        overlay = {"b": 2, "c": 3}
        result = _subtract_overlay(merged, overlay)
        assert result == {"a": 1}

    def test_a_leaf_the_base_stores_keeps_its_stored_value(self) -> None:
        merged = {"agent": {"yolo": True, "model": "auto"}, "theme": "dark"}
        overlay = {"agent": {"yolo": True}, "theme": "dark"}
        base = {"agent": {"yolo": False}, "theme": "dark"}
        assert _subtract_overlay(merged, overlay, base) == {
            "agent": {"yolo": False, "model": "auto"},
            "theme": "dark",
        }

    def test_a_leaf_the_base_does_not_store_is_still_removed(self) -> None:
        merged = {"agent": {"yolo": True}, "other": 1}
        overlay = {"agent": {"yolo": True}}
        assert _subtract_overlay(merged, overlay, {"other": 1}) == {"other": 1}


class TestConfigLocalPath:
    """Tests for config_local_path() function."""

    def test_returns_path_in_config_dir(self, tmp_path: Path) -> None:
        with patch("kiro_crew.config.loader.config_dir", return_value=tmp_path):
            assert config_local_path() == tmp_path / "config.local.json"


class TestDictSetCreate:
    """Tests for _dict_set_create helper in cli_config."""

    def test_creates_intermediate_dicts(self) -> None:
        from kiro_crew.cli_config import _dict_set_create

        d: dict = {}
        _dict_set_create(d, "agent.yolo", True)
        assert d == {"agent": {"yolo": True}}

    def test_creates_deeply_nested(self) -> None:
        from kiro_crew.cli_config import _dict_set_create

        d: dict = {}
        _dict_set_create(d, "a.b.c.d", 42)
        assert d == {"a": {"b": {"c": {"d": 42}}}}

    def test_overwrites_existing_value(self) -> None:
        from kiro_crew.cli_config import _dict_set_create

        d = {"agent": {"yolo": False}}
        _dict_set_create(d, "agent.yolo", True)
        assert d["agent"]["yolo"] is True

    def test_replaces_non_dict_intermediate(self) -> None:
        from kiro_crew.cli_config import _dict_set_create

        d = {"agent": "not_a_dict"}
        _dict_set_create(d, "agent.yolo", True)
        assert d == {"agent": {"yolo": True}}


class TestCliConfigSetLocal:
    """Tests for the --local config set path."""

    def test_local_set_writes_to_config_local_json(self, tmp_path: Path) -> None:
        import argparse

        from kiro_crew.cli_config import _config_cmd

        config_dir = tmp_path / ".kirocrew"
        config_dir.mkdir()

        args = argparse.Namespace(
            config_action="set", key="agent.streaming", value="false", file=None, local=True
        )

        with patch(
            "kiro_crew.cli_config.config_local_path", return_value=config_dir / "config.local.json"
        ):
            with patch("kiro_crew.cli_config.sel"):
                _config_cmd(args)

        local_file = config_dir / "config.local.json"
        assert local_file.exists()
        data = json.loads(local_file.read_text(encoding="utf-8"))
        assert data["agent"]["streaming"] is False

    def test_plain_set_keeps_base_values_the_overlay_also_sets(self, tmp_path: Path) -> None:
        import argparse

        from kiro_crew.cli_config import _config_cmd

        config_dir = tmp_path / ".kirocrew"
        config_dir.mkdir()
        base = {"timezone": "Asia/Tokyo", "dashboard": {"auto_open_browser": False}}
        (config_dir / "config.json").write_text(json.dumps(base))
        overlay = {"timezone": "Asia/Tokyo", "dashboard": {"auto_open_browser": False}}
        (config_dir / "config.local.json").write_text(json.dumps(overlay))

        args = argparse.Namespace(
            config_action="set", key="dashboard.theme_mode", value="light", file=None, local=False
        )
        with (
            patch("kiro_crew.cli_config.config_path", return_value=config_dir / "config.json"),
            patch(
                "kiro_crew.cli_config.config_local_path",
                return_value=config_dir / "config.local.json",
            ),
            patch("kiro_crew.config.loader.config_dir", return_value=config_dir),
            patch("kiro_crew.cli_config.sel"),
        ):
            _config_cmd(args)
            saved = json.loads((config_dir / "config.json").read_text(encoding="utf-8"))

        assert saved["dashboard"]["theme_mode"] == "light"
        # Keys the set did not touch stay as stored, even where they equal the overlay.
        assert saved["timezone"] == "Asia/Tokyo"
        assert saved["dashboard"]["auto_open_browser"] is False

    @pytest.mark.parametrize(
        "key",
        [
            "bogus.key",  # unknown section
            "memory.enabled",  # unknown leaf in a known section
        ],
    )
    def test_local_set_unknown_key_refused(self, tmp_path: Path, capsys, key: str) -> None:
        """An unknown key is refused on the overlay path too, with nothing written.

        The overlay outranks config.json, so a key nothing reads stored there looks
        like a pinned setting while doing nothing. An overlay already on disk is
        left byte-for-byte as it was.
        """
        import argparse

        from kiro_crew.cli_config import _config_cmd

        config_dir = tmp_path / ".kirocrew"
        config_dir.mkdir()
        local_file = config_dir / "config.local.json"
        before = '{"agent": {"streaming": false}}'
        local_file.write_text(before, encoding="utf-8")

        args = argparse.Namespace(
            config_action="set", key=key, value="false", file=None, local=True
        )

        with patch("kiro_crew.cli_config.config_local_path", return_value=local_file):
            with patch("kiro_crew.cli_config.sel"):
                with pytest.raises(SystemExit) as exc:
                    _config_cmd(args)

        assert exc.value.code == 1
        assert f"Unknown key: {key}" in capsys.readouterr().err
        assert local_file.read_text(encoding="utf-8") == before

    @pytest.mark.parametrize(
        "key",
        [
            "agent.role_models.subagent",
            "agent.role_models.subagnet",
            "agents.newname.model",
            "telegram.accounts.b1.bot_token",
            "agent.apps_trusted.foo",
            "registries.foo.name",
        ],
    )
    def test_local_set_refuses_what_plain_set_refuses(
        self, tmp_path: Path, capsys, key: str
    ) -> None:
        """``--local`` refuses these keys, as plain ``config set`` does."""
        import argparse

        from kiro_crew.cli_config import _config_cmd

        config_dir = tmp_path / ".kirocrew"
        config_dir.mkdir()
        (config_dir / "config.json").write_text("{}", encoding="utf-8")
        local_file = config_dir / "config.local.json"

        args = argparse.Namespace(config_action="set", key=key, value="x", file=None, local=True)

        with (
            patch("kiro_crew.config.loader.config_dir", return_value=config_dir),
            patch("kiro_crew.cli_config.config_local_path", return_value=local_file),
            patch("kiro_crew.cli_config.sel"),
        ):
            with pytest.raises(SystemExit) as exc:
                _config_cmd(args)

        assert exc.value.code == 1
        assert f"Unknown key: {key}" in capsys.readouterr().err
        assert not local_file.exists()

    def test_local_set_emitted_elsewhere_key_keeps_overlay_siblings(self, tmp_path: Path) -> None:
        """``--local slack.dm_activation`` writes the one leaf and keeps its siblings.

        ``to_dict()`` writes ``dm_activation`` from outside the slack section, so the
        loaded document may not show it; the loader still reads it there.
        """
        import argparse

        from kiro_crew.cli_config import _config_cmd

        config_dir = tmp_path / ".kirocrew"
        config_dir.mkdir()
        (config_dir / "config.json").write_text("{}", encoding="utf-8")
        local_file = config_dir / "config.local.json"
        local_file.write_text(json.dumps({"slack": {"open_channels": ["C1"]}}), encoding="utf-8")

        args = argparse.Namespace(
            config_action="set",
            key="slack.dm_activation",
            value="mention",
            file=None,
            local=True,
        )

        with (
            patch("kiro_crew.config.loader.config_dir", return_value=config_dir),
            patch("kiro_crew.cli_config.config_local_path", return_value=local_file),
            patch("kiro_crew.cli_config.sel"),
        ):
            _config_cmd(args)

        assert json.loads(local_file.read_text(encoding="utf-8")) == {
            "slack": {"open_channels": ["C1"], "dm_activation": "mention"}
        }
        with patch("kiro_crew.config.loader.config_dir", return_value=config_dir):
            cfg = KiroCrewConfig.load()
        assert cfg.slack_dm_activation == "mention"
        assert cfg.slack.open_channels == ["C1"]

    @pytest.mark.parametrize(
        ("key", "value", "message"),
        [
            ("slack.dm_activation", "bogus", "not one of the selectable values"),
            ("slack.dm_activation", "5", "expected string"),
            ("slack.observe_max_messages", "lots", "expected integer"),
        ],
    )
    def test_local_set_emitted_elsewhere_bad_value_refused(
        self, tmp_path: Path, capsys, key: str, value: str, message: str
    ) -> None:
        """A bad value for an emitted-elsewhere key exits 1 with nothing written."""
        import argparse

        from kiro_crew.cli_config import _config_cmd

        local_file = tmp_path / "config.local.json"
        args = argparse.Namespace(config_action="set", key=key, value=value, file=None, local=True)

        with patch("kiro_crew.cli_config.config_local_path", return_value=local_file):
            with patch("kiro_crew.cli_config.sel"):
                with pytest.raises(SystemExit) as exc:
                    _config_cmd(args)

        assert exc.value.code == 1
        assert message in capsys.readouterr().err
        assert not local_file.exists()

    def test_local_set_real_memory_toggle_still_written(self, tmp_path: Path) -> None:
        """A real memory toggle (``memory.inject_lessons``) still pins via --local."""
        import argparse

        from kiro_crew.cli_config import _config_cmd

        key = "memory.inject_lessons"

        config_dir = tmp_path / ".kirocrew"
        config_dir.mkdir()
        local_file = config_dir / "config.local.json"

        args = argparse.Namespace(
            config_action="set", key=key, value="false", file=None, local=True
        )

        with patch("kiro_crew.cli_config.config_local_path", return_value=local_file):
            with patch("kiro_crew.cli_config.sel"):
                _config_cmd(args)

        assert json.loads(local_file.read_text(encoding="utf-8")) == {
            "memory": {"inject_lessons": False}
        }

    def test_nonlocal_set_keeps_a_base_value_equal_to_the_overlay(self, tmp_path: Path) -> None:
        import argparse

        from kiro_crew.cli_config import _config_cmd

        config_dir = tmp_path / ".kirocrew"
        config_dir.mkdir()
        base = {
            "agent": {"dangerouslySkipPermissions": False, "streaming": True, "provider": "acp"}
        }
        (config_dir / "config.json").write_text(json.dumps(base))
        local = {"agent": {"streaming": True}}
        (config_dir / "config.local.json").write_text(json.dumps(local))

        args = argparse.Namespace(
            config_action="set",
            key="agent.dangerously_skip_permissions",
            value="true",
            file=None,
            local=False,
        )

        with (
            patch("kiro_crew.cli_config.config_path", return_value=config_dir / "config.json"),
            patch(
                "kiro_crew.cli_config.config_local_path",
                return_value=config_dir / "config.local.json",
            ),
            patch("kiro_crew.config.loader.config_dir", return_value=config_dir),
            patch("kiro_crew.cli_config.sel"),
        ):
            _config_cmd(args)

        saved = json.loads((config_dir / "config.json").read_text(encoding="utf-8"))
        assert saved["agent"]["dangerously_skip_permissions"] is True
        # The base file's own streaming value stays, though the overlay sets it too.
        assert saved["agent"]["streaming"] is True

    @pytest.mark.parametrize(
        "existing",
        [
            pytest.param("not json {{{", id="corrupt_existing_file"),
            pytest.param('"just a string"', id="non_dict_existing_file"),
        ],
    )
    def test_local_set_handles_bad_existing_file(self, tmp_path: Path, existing: str) -> None:
        import argparse

        from kiro_crew.cli_config import _config_cmd

        config_dir = tmp_path / ".kirocrew"
        config_dir.mkdir()
        (config_dir / "config.local.json").write_text(existing)

        args = argparse.Namespace(
            config_action="set", key="agent.streaming", value="false", file=None, local=True
        )

        with patch(
            "kiro_crew.cli_config.config_local_path", return_value=config_dir / "config.local.json"
        ):
            with patch("kiro_crew.cli_config.sel"):
                _config_cmd(args)

        data = json.loads((config_dir / "config.local.json").read_text(encoding="utf-8"))
        assert data["agent"]["streaming"] is False

    def test_local_set_with_corrupt_base_writes_overlay_only(self, tmp_path: Path) -> None:
        """A malformed config.json does not block `config set --local` or get rewritten.

        The key check loads the config, which reads this same malformed base and
        falls back to defaults, so a declared key is still accepted and only the
        overlay is written.
        """
        import argparse

        from kiro_crew.cli_config import _config_cmd

        config_dir = tmp_path / ".kirocrew"
        config_dir.mkdir()
        corrupt = b"broken {{{"
        (config_dir / "config.json").write_bytes(corrupt)

        args = argparse.Namespace(
            config_action="set", key="agent.streaming", value="false", file=None, local=True
        )

        with (
            patch("kiro_crew.cli_config.config_path", return_value=config_dir / "config.json"),
            patch(
                "kiro_crew.cli_config.config_local_path",
                return_value=config_dir / "config.local.json",
            ),
            patch("kiro_crew.config.loader.config_dir", return_value=config_dir),
            patch("kiro_crew.cli_config.sel"),
        ):
            _config_cmd(args)

        data = json.loads((config_dir / "config.local.json").read_text(encoding="utf-8"))
        assert data["agent"]["streaming"] is False
        assert (config_dir / "config.json").read_bytes() == corrupt

    def test_nonlocal_set_handles_corrupt_local_file(self, tmp_path: Path) -> None:
        import argparse

        from kiro_crew.cli_config import _config_cmd

        config_dir = tmp_path / ".kirocrew"
        config_dir.mkdir()
        base = {"agent": {"dangerouslySkipPermissions": False, "provider": "acp"}}
        (config_dir / "config.json").write_text(json.dumps(base))
        (config_dir / "config.local.json").write_text("broken {{{")

        args = argparse.Namespace(
            config_action="set",
            key="agent.dangerously_skip_permissions",
            value="true",
            file=None,
            local=False,
        )

        with (
            patch("kiro_crew.cli_config.config_path", return_value=config_dir / "config.json"),
            patch(
                "kiro_crew.cli_config.config_local_path",
                return_value=config_dir / "config.local.json",
            ),
            patch("kiro_crew.config.loader.config_dir", return_value=config_dir),
            patch("kiro_crew.cli_config.sel"),
        ):
            _config_cmd(args)

        saved = json.loads((config_dir / "config.json").read_text(encoding="utf-8"))
        assert saved["agent"]["dangerously_skip_permissions"] is True

    def test_corrupt_base_prints_refusal(self, tmp_path: Path) -> None:
        """config set key val on a corrupt base config.json prints a refusal and exits."""
        import argparse

        import pytest

        from kiro_crew.cli_config import _config_cmd

        config_dir = tmp_path / "kiro"
        config_dir.mkdir()
        (config_dir / "config.json").write_text("not valid json {{")

        args = argparse.Namespace(
            config_action="set", key="agent.model", value="test-model", file=None, local=False
        )

        with (
            patch("kiro_crew.cli_config.config_path", return_value=config_dir / "config.json"),
            patch(
                "kiro_crew.cli_config.config_local_path",
                return_value=config_dir / "config.local.json",
            ),
            patch("kiro_crew.config.loader.config_dir", return_value=config_dir),
            patch("kiro_crew.cli_config.sel"),
        ):
            with pytest.raises(SystemExit) as exc_info:
                _config_cmd(args)
            assert exc_info.value.code == 1

        # The corrupt file is NOT overwritten
        assert (config_dir / "config.json").read_text() == "not valid json {{"

    def test_config_set_file_replaces_corrupt_base(self, tmp_path: Path) -> None:
        """config set --file replaces a corrupt config.json cleanly (on_corrupt=reset)."""
        import argparse

        from kiro_crew.cli_config import _config_cmd

        config_dir = tmp_path / "kiro"
        config_dir.mkdir()
        (config_dir / "config.json").write_text("broken!!!")

        good_file = tmp_path / "good.json"
        good_file.write_text(json.dumps({"agent": {"model": "auto"}}))

        args = argparse.Namespace(
            config_action="set", key=None, value=None, file=str(good_file), local=False
        )

        with (
            patch("kiro_crew.cli_config.config_path", return_value=config_dir / "config.json"),
            patch("kiro_crew.config.loader.config_dir", return_value=config_dir),
            patch("kiro_crew.cli_config.sel"),
        ):
            _config_cmd(args)

        saved = json.loads((config_dir / "config.json").read_text(encoding="utf-8"))
        assert saved["agent"]["model"] == "auto"

    @pytest.mark.parametrize(
        "shape", ["relative", "absolute", "flat", "unknown_user", "not_a_string", "null"]
    )
    def test_config_set_file_refuses_workspace_with_missing_dir(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str], shape: str
    ) -> None:
        """set --file refuses a workspace naming a missing dir; nothing is written."""
        import argparse

        from kiro_crew.cli_config import _config_cmd

        config_dir = tmp_path / "kiro"
        (config_dir / "ok").mkdir(parents=True)
        # A stale binding already on disk is not re-judged when left unchanged.
        stale = {"agent": {"model": "before"}, "workspaces": {"stale": {"dir": "was"}}}
        (config_dir / "config.json").write_text(json.dumps(stale))
        bad = {
            "relative": {"dir": "gone"},
            "absolute": {"dir": str(tmp_path / "gone")},
            "flat": "gone",
            "unknown_user": {"dir": "~no-such-user-kc/ws"},
            "not_a_string": {"dir": 123},
            "null": {"dir": None},
        }[shape]
        # The base dir is made on first use, so a missing one is not refused.
        doc = {"agent": {"model": "after"}, "workspaces": {"ok": {"dir": "ok"}, "d": {}}}
        doc["workspaces"]["stale"] = {"dir": "was"}
        good_file = tmp_path / "in.json"
        args = argparse.Namespace(
            config_action="set", key=None, value=None, file=str(good_file), local=False
        )
        with (
            patch("kiro_crew.cli_config.config_path", return_value=config_dir / "config.json"),
            patch("kiro_crew.config.loader.config_dir", return_value=config_dir),
            patch("kiro_crew.cli_config.sel"),
        ):
            doc["workspaces"]["bad"] = bad
            good_file.write_text(json.dumps(doc))
            with pytest.raises(SystemExit) as exc_info:
                _config_cmd(args)
            assert exc_info.value.code == 1
            assert "'bad'" in capsys.readouterr().err
            assert "before" in (config_dir / "config.json").read_text()

            # The same document with only existing dirs goes through.
            del doc["workspaces"]["bad"]
            good_file.write_text(json.dumps(doc))
            _config_cmd(args)
        saved = json.loads((config_dir / "config.json").read_text(encoding="utf-8"))
        assert saved["agent"]["model"] == "after"


class TestCliConfigSetDeclaredDictKeys:
    """`config set` reaches a declared sub-key of a dict field before it is stored.

    `dashboard.terminal` defaults to only `enabled`, so `_dict_set` alone would refuse
    other declared sub-keys; `_declared_entry` allows them and type-checks the write.
    """

    @staticmethod
    def _run(config_dir: Path, key: str, value: str) -> None:
        import argparse

        from kiro_crew.cli_config import _config_cmd

        args = argparse.Namespace(config_action="set", key=key, value=value, file=None, local=False)
        with (
            patch("kiro_crew.cli_config.config_path", return_value=config_dir / "config.json"),
            patch(
                "kiro_crew.cli_config.config_local_path",
                return_value=config_dir / "config.local.json",
            ),
            patch("kiro_crew.config.loader.config_dir", return_value=config_dir),
            patch("kiro_crew.cli_config.sel"),
        ):
            _config_cmd(args)

    @staticmethod
    def _stock_terminal(tmp_path: Path) -> Path:
        """A config whose `dashboard.terminal` holds only the default `enabled`."""
        config_dir = tmp_path / ".kirocrew"
        config_dir.mkdir()
        (config_dir / "config.json").write_text(
            json.dumps({"dashboard": {"terminal": {"enabled": True}}})
        )
        return config_dir

    def test_declared_leaf_writes_when_absent(self, tmp_path: Path) -> None:
        config_dir = self._stock_terminal(tmp_path)

        self._run(config_dir, "dashboard.terminal.completion.enabled", "false")

        saved = json.loads((config_dir / "config.json").read_text(encoding="utf-8"))
        assert saved["dashboard"]["terminal"]["completion"]["enabled"] is False
        # The sibling that WAS stored survives the intermediate creation.
        assert saved["dashboard"]["terminal"]["enabled"] is True

    def test_declared_scalar_leaf_writes_when_absent(self, tmp_path: Path) -> None:
        config_dir = self._stock_terminal(tmp_path)

        self._run(config_dir, "dashboard.terminal.max_sessions", "20")

        saved = json.loads((config_dir / "config.json").read_text(encoding="utf-8"))
        assert saved["dashboard"]["terminal"]["max_sessions"] == 20

    def test_undeclared_key_under_open_dict_is_refused(self, tmp_path: Path, capsys) -> None:
        """`completion` sets additionalProperties, so only the registry can gate this."""
        config_dir = self._stock_terminal(tmp_path)

        with pytest.raises(SystemExit) as exc:
            self._run(config_dir, "dashboard.terminal.completion.bogus", "1")

        assert exc.value.code == 1
        assert "Unknown key" in capsys.readouterr().err
        saved = json.loads((config_dir / "config.json").read_text(encoding="utf-8"))
        assert "completion" not in saved["dashboard"]["terminal"]

    def test_typo_of_declared_leaf_is_refused(self, tmp_path: Path, capsys) -> None:
        config_dir = self._stock_terminal(tmp_path)

        with pytest.raises(SystemExit) as exc:
            self._run(config_dir, "dashboard.terminal.completion.enable", "false")

        assert exc.value.code == 1
        assert "Unknown key" in capsys.readouterr().err

    def test_declared_leaf_refuses_a_value_of_the_wrong_type(self, tmp_path: Path, capsys) -> None:
        """A first write is the only chance to catch it: nothing stored to compare against.

        `_parse_value` cannot fail, so an unparsable word arrives as a string. Left
        unchecked, `max_sessions = "nope"` reaches `len(registry) >= max_sessions`
        in the terminal handler and raises TypeError on every terminal open.
        """
        config_dir = self._stock_terminal(tmp_path)

        with pytest.raises(SystemExit) as exc:
            self._run(config_dir, "dashboard.terminal.max_sessions", "nope")

        assert exc.value.code == 1
        assert "expected integer, got str" in capsys.readouterr().err
        saved = json.loads((config_dir / "config.json").read_text(encoding="utf-8"))
        assert "max_sessions" not in saved["dashboard"]["terminal"]

    def test_declared_integer_leaf_refuses_a_boolean(self, tmp_path: Path, capsys) -> None:
        """`bool` is an int subclass, so `true` would otherwise satisfy an integer leaf."""
        config_dir = self._stock_terminal(tmp_path)

        with pytest.raises(SystemExit) as exc:
            self._run(config_dir, "dashboard.terminal.max_sessions", "true")

        assert exc.value.code == 1
        assert "expected integer, got boolean" in capsys.readouterr().err


_DESTINATIONS = pytest.mark.parametrize(
    "local", [False, True], ids=["config.json", "config.local.json"]
)

#: A value of each registry type, for a write the key check refuses first.
_VALUE_OF_TYPE = {
    "string": "mention",
    "integer": "5",
    "number": "2",
    "boolean": "true",
    "array": '["B1"]',
    "object": '{"C1": {"activation": "observe"}}',
}


def _top_level_spellings() -> tuple[list[tuple[str, str, str]], list[str]]:
    """Both top-level spellings of each field `to_dict()` writes under its section.

    Read from `_SECTION_KEYS_EMITTED_ELSEWHERE` and the registry. A spelling with
    a registry row comes with its type and the section key the loader reads; one
    without a row is an unknown key.
    """
    from kiro_crew.config.resolution import _SECTION_KEYS_EMITTED_ELSEWHERE
    from kiro_crew.config.schema import SCHEMA_REGISTRY

    types = {entry.path: entry.type for entry in SCHEMA_REGISTRY}
    declared: list[tuple[str, str, str]] = []
    undeclared: list[str] = []
    for section, names in sorted(_SECTION_KEYS_EMITTED_ELSEWHERE.items()):
        for name in sorted(names):
            for spelling in (f"{section}_{name}", name):
                if spelling in types:
                    declared.append((spelling, types[spelling], f"{section}.{name}"))
                else:
                    undeclared.append(spelling)
    return declared, undeclared


class TestCliConfigSetSlackKeysReadFromSlack:
    """`config set` writes the slack keys the loader reads, on both destinations.

    The registry declares `slack_dm_activation`, `slack_channels`,
    `observe_max_messages` and `observe_ttl_hours` by their dataclass spelling, and
    the loader reads each one only from the `slack` section. The cases main already
    passes, such as the `--local` writes, a stored channel's field and the keys
    beside them, guard what stays the same.
    """

    @staticmethod
    def _home(tmp_path: Path, stored: dict | None = None) -> Path:
        """A data home whose `config.json` holds *stored*, or has none when it is None."""
        config_dir = tmp_path / ".kirocrew"
        config_dir.mkdir(parents=True)
        if stored is not None:
            (config_dir / "config.json").write_text(json.dumps(stored), encoding="utf-8")
        return config_dir

    @staticmethod
    def _run(config_dir: Path, key: str, value: str, *, local: bool) -> None:
        import argparse

        from kiro_crew.cli_config import _config_cmd

        args = argparse.Namespace(config_action="set", key=key, value=value, file=None, local=local)
        with (
            patch("kiro_crew.cli_config.config_path", return_value=config_dir / "config.json"),
            patch(
                "kiro_crew.cli_config.config_local_path",
                return_value=config_dir / "config.local.json",
            ),
            patch("kiro_crew.config.loader.config_dir", return_value=config_dir),
            patch("kiro_crew.cli_config.sel"),
        ):
            _config_cmd(args)

    @staticmethod
    def _load(config_dir: Path) -> KiroCrewConfig:
        with patch("kiro_crew.config.loader.config_dir", return_value=config_dir):
            return KiroCrewConfig.load()

    @staticmethod
    def _files(config_dir: Path) -> dict[str, bytes]:
        return {p.name: p.read_bytes() for p in sorted(config_dir.iterdir())}

    @_DESTINATIONS
    @pytest.mark.parametrize(
        ("key", "value", "field", "loaded"),
        [
            ("slack.observe_ttl_hours", "24", "observe_ttl_hours", 24.0),
            ("slack.observe_max_messages", "5", "observe_max_messages", 5),
            ("slack.dm_activation", "mention", "slack_dm_activation", "mention"),
        ],
    )
    def test_slack_key_on_a_fresh_home_is_written_and_loaded(
        self, tmp_path: Path, key: str, value: str, field: str, loaded: object, local: bool
    ) -> None:
        config_dir = self._home(tmp_path)

        self._run(config_dir, key, value, local=local)

        written_file = config_dir / ("config.local.json" if local else "config.json")
        written = json.loads(written_file.read_text(encoding="utf-8"))
        assert written["slack"][key.split(".")[1]] == loaded
        assert field not in written
        assert getattr(self._load(config_dir), field) == loaded

    @_DESTINATIONS
    def test_slack_channels_and_trusted_bots_on_a_fresh_home_load(
        self, tmp_path: Path, local: bool
    ) -> None:
        config_dir = self._home(tmp_path)

        self._run(config_dir, "slack.channels", '{"C1": {"activation": "observe"}}', local=local)
        self._run(config_dir, "slack.trusted_bot_ids", '["B1"]', local=local)

        written_file = config_dir / ("config.local.json" if local else "config.json")
        written = json.loads(written_file.read_text(encoding="utf-8"))
        assert written["slack"]["channels"] == {"C1": {"activation": "observe"}}
        assert written["slack"]["trusted_bot_ids"] == ["B1"]
        assert "slack_channels" not in written
        cfg = self._load(config_dir)
        assert cfg.slack_channels["C1"].activation == "observe"
        assert cfg.slack.trusted_bot_ids == {"B1"}

    @_DESTINATIONS
    def test_each_declared_top_level_spelling_is_refused_and_names_the_slack_key(
        self, tmp_path: Path, capsys, local: bool
    ) -> None:
        declared, _ = _top_level_spellings()
        assert declared
        for key, row_type, read_from in declared:
            config_dir = self._home(tmp_path / key, {"slack": {"show_thinking": True}})
            before = self._files(config_dir)

            with pytest.raises(SystemExit) as exc:
                self._run(config_dir, key, _VALUE_OF_TYPE[row_type], local=local)

            assert exc.value.code == 1, key
            expected = f"❌ {key} is read from {read_from}. Set that key instead."
            assert expected in capsys.readouterr().err
            assert self._files(config_dir) == before, key

    @_DESTINATIONS
    @pytest.mark.parametrize(
        "stored",
        [{}, {"slack_channels": {"C1": {"activation": "always"}}}],
        ids=["fresh", "stored-top-level-map"],
    )
    def test_a_key_under_slack_channels_is_refused_as_read_by_nothing(
        self, tmp_path: Path, capsys, stored: dict, local: bool
    ) -> None:
        config_dir = self._home(tmp_path, stored)
        before = self._files(config_dir)

        with pytest.raises(SystemExit) as exc:
            self._run(config_dir, "slack_channels.C1.activation", "observe", local=local)

        assert exc.value.code == 1
        err = capsys.readouterr().err
        assert (
            "❌ slack_channels.C1.activation: slack_channels is read from slack.channels,"
            " so nothing reads a key under it." in err
        )
        assert "Set that key instead" not in err
        assert self._files(config_dir) == before

    @_DESTINATIONS
    def test_a_stored_channel_field_still_writes_beside_a_top_level_map(
        self, tmp_path: Path, local: bool
    ) -> None:
        channel = {"C1": {"activation": "always"}}
        config_dir = self._home(
            tmp_path, {"slack_channels": channel, "slack": {"channels": channel}}
        )

        self._run(config_dir, "slack.channels.C1.activation", "observe", local=local)

        saved = json.loads((config_dir / "config.json").read_text(encoding="utf-8"))
        assert saved["slack_channels"] == channel
        assert self._load(config_dir).slack_channels["C1"].activation == "observe"

    @_DESTINATIONS
    def test_a_stored_top_level_value_stays_and_the_slack_key_loads(
        self, tmp_path: Path, capsys, local: bool
    ) -> None:
        config_dir = self._home(tmp_path, {"observe_ttl_hours": 2})
        before = self._files(config_dir)

        with pytest.raises(SystemExit) as exc:
            self._run(config_dir, "observe_ttl_hours", "3", local=local)

        assert exc.value.code == 1
        assert "slack.observe_ttl_hours" in capsys.readouterr().err
        assert self._files(config_dir) == before

        self._run(config_dir, "slack.observe_ttl_hours", "24", local=local)

        saved = json.loads((config_dir / "config.json").read_text(encoding="utf-8"))
        written_file = config_dir / ("config.local.json" if local else "config.json")
        written = json.loads(written_file.read_text(encoding="utf-8"))
        assert saved["observe_ttl_hours"] == 2
        assert written["slack"]["observe_ttl_hours"] == 24
        assert self._load(config_dir).observe_ttl_hours == 24.0

    @_DESTINATIONS
    @pytest.mark.parametrize(
        ("key", "value", "message"),
        [
            ("slack.dm_activation", "zzz", "not one of the selectable values"),
            ("slack.dm_activation", "null", "expected string"),
            ("slack.observe_max_messages", "lots", "expected integer"),
            ("slack.observe_ttl_hours", "null", "expected number"),
        ],
    )
    def test_bad_value_for_a_stored_slack_key_is_refused(
        self, tmp_path: Path, capsys, key: str, value: str, message: str, local: bool
    ) -> None:
        stored = {"slack": {"dm_activation": "observe", "observe_ttl_hours": 12}}
        config_dir = self._home(tmp_path, stored)
        before = self._files(config_dir)

        with pytest.raises(SystemExit) as exc:
            self._run(config_dir, key, value, local=local)

        assert exc.value.code == 1
        assert message in capsys.readouterr().err
        assert self._files(config_dir) == before

    @_DESTINATIONS
    def test_keys_beside_them_still_answer_unknown_key(
        self, tmp_path: Path, capsys, local: bool
    ) -> None:
        _, undeclared = _top_level_spellings()
        assert undeclared
        for key in [*undeclared, "slack.channels.C1.activation", "observe_ttl_hours.x"]:
            config_dir = self._home(tmp_path / key, {})

            with pytest.raises(SystemExit) as exc:
                self._run(config_dir, key, "observe", local=local)

            assert exc.value.code == 1, key
            assert f"Unknown key: {key}" in capsys.readouterr().err

    def test_a_slack_section_field_writes_as_before(self, tmp_path: Path) -> None:
        config_dir = self._home(tmp_path, {})

        self._run(config_dir, "slack.show_thinking", "false", local=False)

        saved = json.loads((config_dir / "config.json").read_text(encoding="utf-8"))
        assert saved["slack"] == {"show_thinking": False}
        assert self._load(config_dir).slack.show_thinking is False
