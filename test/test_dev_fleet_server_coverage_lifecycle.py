"""The gateway identity and service backend Kiro Crew's cutover derives from its config home.

This module pins the live gateway unit, launchd label and pod detection
(``kiro_crew.gateway_cutover``, reached through ``gateway_cutover_facade``), the
foreground service backend off POSIX, and the systemd drop-in rollback and restart
start-limit reset (``kiro_crew.service.gateway_backends``).
"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import AsyncMock

import gateway_cutover_facade as cutover_mod
import pytest

from kiro_crew.service import gateway_backends as gateway_service


# gateway identity helpers
def test_gateway_unit_name_defaults_to_live_unit(monkeypatch, tmp_path):
    monkeypatch.setattr("kiro_crew.config.loader.config_dir", lambda: tmp_path / "home")
    assert cutover_mod._gateway_unit_name() == cutover_mod._live_gateway_unit()


def test_gateway_unit_name_uses_pod_instance(monkeypatch, tmp_path):
    home = tmp_path / ".kirocrew-pods" / "feat"
    monkeypatch.setattr("kiro_crew.config.loader.config_dir", lambda: home)
    monkeypatch.delenv("KIROCREW_POD_UNIT_PREFIX", raising=False)
    assert cutover_mod._gateway_unit_name() == "kirocrew-pod@feat.service"


def test_gateway_unit_name_falls_back_when_home_unresolvable(monkeypatch):
    def _boom():
        raise RuntimeError("no home")

    monkeypatch.setattr("kiro_crew.config.loader.config_dir", _boom)
    assert cutover_mod._gateway_unit_name() == cutover_mod._live_gateway_unit()


def test_gateway_label_defaults_to_live_agent(monkeypatch, tmp_path):
    monkeypatch.setattr("kiro_crew.config.loader.config_dir", lambda: tmp_path / "home")
    assert cutover_mod._gateway_label() == cutover_mod._LIVE_GATEWAY_LABEL


def test_gateway_label_uses_pod_agent(monkeypatch, tmp_path):
    launchd = pytest.importorskip("kiro_crew.pod.launchd")
    pod_config = pytest.importorskip("kiro_crew.pod.config")
    home = tmp_path / ".kirocrew-pods" / "feat"
    monkeypatch.setattr("kiro_crew.config.loader.config_dir", lambda: home)
    monkeypatch.delenv("KIROCREW_POD_UNIT_PREFIX", raising=False)
    expected = f"{launchd.LABEL_PREFIX}.{pod_config.DEFAULT_UNIT_PREFIX}.feat"
    assert cutover_mod._gateway_label() == expected


def test_gateway_label_honours_unit_prefix_override(monkeypatch, tmp_path):
    launchd = pytest.importorskip("kiro_crew.pod.launchd")
    home = tmp_path / ".kirocrew-pods" / "feat"
    monkeypatch.setattr("kiro_crew.config.loader.config_dir", lambda: home)
    monkeypatch.setenv("KIROCREW_POD_UNIT_PREFIX", "altplane")
    assert cutover_mod._gateway_label() == f"{launchd.LABEL_PREFIX}.altplane.feat"


@pytest.mark.parametrize(
    ("home_parts", "expected"),
    [((".kirocrew-pods", "feat"), True), (("home", "kirocrew"), False)],
)
def test_in_pod_detection(monkeypatch, tmp_path, home_parts, expected):
    monkeypatch.setattr(
        "kiro_crew.config.loader.config_dir", lambda: tmp_path.joinpath(*home_parts)
    )
    assert cutover_mod._in_pod() is expected


def test_in_pod_is_none_when_home_unresolvable(monkeypatch):
    def _boom():
        raise RuntimeError("no home")

    monkeypatch.setattr("kiro_crew.config.loader.config_dir", _boom)
    assert cutover_mod._in_pod() is None


def test_foreground_backend_is_none_off_posix(monkeypatch):
    monkeypatch.setattr(cutover_mod.sys, "platform", "win32")
    assert cutover_mod._foreground_backend() is None


# drop-in rollback + path selector
def _systemd_backend(
    dropin: Path, run_cmd: AsyncMock | None = None
) -> gateway_service.SystemdBackend:
    """A SystemdBackend whose drop-in path is *dropin* and whose commands go to
    *run_cmd* (an inert success stub by default).

    ``rollback`` touches only the injected drop-in path and the module-level
    ``atomic_write_text``, so the remaining seams stay inert stubs.
    """
    return gateway_service.SystemdBackend(
        run_cmd or AsyncMock(return_value=(0, "", "")),
        lambda: "kirocrew.service",
        platform="linux",
        which=lambda _name: "/usr/bin/systemctl",
        dropin_path=lambda: dropin,
        dropin_content=lambda _wt, _kcbin: "",
    )


def test_service_rollback_deletes_the_dropin_when_there_was_none(tmp_path):
    """No prior drop-in -> the file staged over it is removed, not left behind."""
    dropin = tmp_path / "make-live.conf"
    dropin.write_text("[Service]\n", encoding="utf-8", newline="\n")
    assert _systemd_backend(dropin).rollback(None) is True
    assert not dropin.exists()


def test_service_rollback_rewrites_prior_content(tmp_path):
    """A prior drop-in -> its exact content is restored over the staged one."""
    dropin = tmp_path / "make-live.conf"
    dropin.write_text("new\n", encoding="utf-8", newline="\n")
    assert _systemd_backend(dropin).rollback("prior\n") is True
    assert dropin.read_text(encoding="utf-8") == "prior\n"


def test_service_rollback_reports_failure(monkeypatch, tmp_path):
    """A failed restore returns False so the caller can report
    ``rolled_back: false`` rather than claiming a rollback that did not land."""

    def _boom(path, content):
        raise OSError("read-only fs")

    monkeypatch.setattr(gateway_service, "atomic_write_text", _boom)
    backend = _systemd_backend(tmp_path / "make-live.conf")
    assert backend.rollback("prior") is False


@pytest.mark.asyncio
async def test_service_restart_resets_the_start_limit_first(tmp_path):
    """A planned restart clears the unit's start-limit counter before it is
    scheduled, so a few Make Live clicks cannot trip the crash-loop cap; a failed
    reset still restarts."""

    async def _run(argv, **_kw):
        return (1, "", "reset refused") if "reset-failed" in argv else (0, "", "")

    run_cmd = AsyncMock(side_effect=_run)
    backend = _systemd_backend(tmp_path / "make-live.conf", run_cmd)
    assert await backend.restart_detached() == (True, "")
    argvs = [c.args[0] for c in run_cmd.await_args_list]
    assert argvs[0] == ["systemctl", "--user", "reset-failed", "kirocrew.service"]
    assert len(argvs) == 2 and argvs[1][0] == "systemd-run" and "restart" in argvs[1]
