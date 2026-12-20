"""The shared usage-limit fakes, and the dev switch that fakes a usage answer."""

from __future__ import annotations

import json
import logging
from pathlib import Path

import pytest
import usage_limit_fakes as fakes

from kiro_crew import usage_limit_dev_fakes as dev
from kiro_crew.dashboard.handlers import kiro_usage_api as api
from kiro_crew.testing import scripted_replies
from kiro_crew.usage_limit_contract import (
    LIMIT_ERROR_TYPES,
    LIMIT_REASON_KEY,
    LIMIT_RESET_KEY,
    USAGE_WINDOWS_KEY,
    UsageWindow,
    limit_window_from_usage_entry,
    reset_at_from_wire,
    window_from_wire,
)

NOW = 1_800_000_000.0


@pytest.fixture
def isolated_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "home"
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    monkeypatch.setattr("kiro_crew.seed._protected_homes", lambda: {tmp_path / "real"})
    return home


def _write(tmp_path: Path, name: str, body: dict) -> Path:
    path = tmp_path / name
    path.write_text(json.dumps(body), encoding="utf-8")
    return path


class TestFakes:
    def test_kas_type_is_a_limit_type_the_contract_reads(self) -> None:
        assert fakes.KAS_LIMIT_ERROR_TYPE in LIMIT_ERROR_TYPES
        assert fakes.kas_402_error()["data"]["errorType"] == fakes.KAS_LIMIT_ERROR_TYPE

    def test_today_402_carries_no_window_or_reset(self) -> None:
        data = fakes.kas_402_error()["data"]
        assert LIMIT_REASON_KEY not in data and LIMIT_RESET_KEY not in data

    def test_new_402_reads_back_through_the_contract(self) -> None:
        data = fakes.new_shape_402_error(NOW + 7200, UsageWindow.WEEKLY)["data"]
        assert window_from_wire(data[LIMIT_REASON_KEY]) is UsageWindow.WEEKLY
        assert reset_at_from_wire(data[LIMIT_RESET_KEY], NOW) == NOW + 7200

    def test_new_usage_windows_read_back_through_the_contract(self) -> None:
        entries = fakes.usage_new_shape(NOW)[USAGE_WINDOWS_KEY]
        windows = [limit_window_from_usage_entry(e, NOW) for e in entries]
        assert [(w.window, w.percent, w.reset_at) for w in windows if w] == [
            (UsageWindow.FIVE_HOUR, 100.0, NOW + 7200),
            (UsageWindow.WEEKLY, 62.5, NOW + 3 * 86400),
        ]

    @pytest.mark.parametrize("shape", ["today", "new"])
    def test_a_reply_script_carries_the_whole_402(self, shape: str) -> None:
        error = fakes.kas_402_error() if shape == "today" else fakes.new_shape_402_error(NOW + 60)
        script = scripted_replies.parse_script(json.dumps(fakes.reply_script(error)), "s.json")
        assert script.warnings == []
        (reply,) = script.ordered
        assert (reply.error_code, reply.error, reply.error_data) == (
            error["code"],
            error["message"],
            error["data"],
        )

    def test_write_puts_every_fake_on_disk(self, tmp_path: Path) -> None:
        paths = fakes.write(tmp_path, NOW)
        assert json.loads(paths["new-402-script.json"].read_text()) == fakes.reply_script(
            fakes.new_shape_402_error(NOW + 7200)
        )
        assert set(paths) == {
            "kas-402-script.json",
            "new-402-script.json",
            "usage-today.json",
            "usage-new.json",
            "usage-new-percent-only.json",
            "engine",
        }
        assert paths["engine"].is_dir()


class TestInstallUsageFake:
    @pytest.fixture(autouse=True)
    def _restore_api(self, _floor_monkeypatch: pytest.MonkeyPatch) -> None:
        # Pin the three names the switch replaces so each test's undo restores them.
        for name in ("_post", "fetch_usage_limits", "fetch_usage_limits_with_credential"):
            _floor_monkeypatch.setattr(api, name, getattr(api, name))

    def test_off_replaces_nothing(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.delenv(dev.ENV_FAKE_USAGE_FILE, raising=False)
        before = api.fetch_usage_limits
        assert dev.install_usage_fake() is False
        assert api.fetch_usage_limits is before

    @pytest.mark.parametrize("home", ["unset", "real"])
    def test_a_real_or_unset_home_replaces_nothing(
        self,
        home: str,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        real = tmp_path / "real"
        if home == "unset":
            monkeypatch.delenv("KIROCREW_HOME", raising=False)
        else:
            monkeypatch.setenv("KIROCREW_HOME", str(real))
        monkeypatch.setattr("kiro_crew.seed._protected_homes", lambda: {real.resolve()})
        monkeypatch.setenv(dev.ENV_FAKE_USAGE_FILE, str(_write(tmp_path, "u.json", {})))
        before = api.fetch_usage_limits
        with caplog.at_level(logging.WARNING, logger=dev.__name__):
            assert dev.install_usage_fake() is False
        assert api.fetch_usage_limits is before
        assert "isolated data home" in caplog.text

    def test_both_reads_answer_with_the_body_through_the_real_mapping(
        self, tmp_path: Path, isolated_home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        body = fakes.usage_new_shape(NOW)
        monkeypatch.setenv(dev.ENV_FAKE_USAGE_FILE, str(_write(tmp_path, "u.json", body)))
        assert dev.install_usage_fake() is True
        expected = api._map_response(body)
        assert expected is not None
        for result in (
            api.fetch_usage_limits(expected_arn=None),
            api.fetch_usage_limits_with_credential("vault-token", None),
        ):
            assert result.auth_state == api.AUTH_OK
            assert result.usage is not None
            assert {k: result.usage[k] for k in expected} == expected

    def test_an_arnless_read_names_the_fake_account_and_its_user_id(
        self, tmp_path: Path, isolated_home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        body = fakes.usage_today()
        monkeypatch.setenv(dev.ENV_FAKE_USAGE_FILE, str(_write(tmp_path, "u.json", body)))
        assert dev.install_usage_fake() is True
        usage = api.fetch_usage_limits(expected_arn=None).usage
        assert usage is not None
        assert usage["email"] == fakes.FAKE_WHOAMI["email"]
        assert usage["user_id"] == fakes.FAKE_USER_ID

    def test_a_percent_only_body_reads_as_a_plan_without_limit(
        self, tmp_path: Path, isolated_home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        body = fakes.usage_new_shape(NOW, with_credits=False)
        monkeypatch.setenv(dev.ENV_FAKE_USAGE_FILE, str(_write(tmp_path, "u.json", body)))
        dev.install_usage_fake()
        result = api.fetch_usage_limits(expected_arn=None)
        assert result.usage is None and result.plan_without_limit is True

    def test_an_unreadable_file_reads_as_no_answer(
        self, tmp_path: Path, isolated_home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv(dev.ENV_FAKE_USAGE_FILE, str(tmp_path / "missing.json"))
        dev.install_usage_fake()
        assert api.fetch_usage_limits(expected_arn=None).usage is None

    def test_the_file_is_read_through_the_sensitive_path_gate(
        self, tmp_path: Path, isolated_home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def refuse(path: str, **_kw: object) -> str:
            raise PermissionError(f"sensitive: {path}")

        monkeypatch.setattr("kiro_crew.hooks.safe_read_file", refuse)
        path = _write(tmp_path, "u.json", fakes.usage_today())
        monkeypatch.setenv(dev.ENV_FAKE_USAGE_FILE, str(path))
        dev.install_usage_fake()
        assert api.fetch_usage_limits(expected_arn=None).usage is None

    def test_a_real_token_still_takes_the_real_request(
        self, tmp_path: Path, isolated_home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        calls: list[str] = []
        monkeypatch.setattr(api, "_post", lambda token, *a, **k: calls.append(token))
        path = _write(tmp_path, "u.json", fakes.usage_today())
        monkeypatch.setenv(dev.ENV_FAKE_USAGE_FILE, str(path))
        dev.install_usage_fake()
        api._post("real-token", api._TARGET_GET_USAGE, {})
        assert calls == ["real-token"]

    def test_the_fake_bearer_never_reaches_another_request(
        self, tmp_path: Path, isolated_home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(api, "_post", lambda *a, **k: pytest.fail("network"))
        path = _write(tmp_path, "u.json", fakes.usage_today())
        monkeypatch.setenv(dev.ENV_FAKE_USAGE_FILE, str(path))
        dev.install_usage_fake()
        with pytest.raises(api._RequestError):
            api._post(dev._FAKE_TOKEN, api._TARGET_LIST_PROFILES, {})
