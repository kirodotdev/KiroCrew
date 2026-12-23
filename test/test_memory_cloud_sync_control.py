"""The two controls on this machine over memory sync with the Kiro account.

``memory.cloud_sync_enabled`` is the owner's setting, off by default.
``capabilities.memory_cloud_sync`` is the row an administrator sets in the security
policy, which the running app cannot lift. ``memory_cloud_sync.control.refusal`` is
the one answer both feed, and every entry point of the feature asks it before it
signs or sends anything; those entry points are tested where they live
(``test_memory_cloud_sync_service.py``, ``test_provisioned_memory_import.py``,
``test_creation_memory_import.py``, ``test_cli_setup_restore.py``).

Here: the answer itself through the real evaluator, and the two write paths of the
setting. A write path that stored ``true`` on a host whose policy forbids sync would
leave a switch that says "on" and does nothing, so each refuses the enabling write
and still takes ``false``.
"""

from __future__ import annotations

import argparse
import json
from types import SimpleNamespace

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from memory_cloud_sync_helpers import install_sync_policy, turn_sync_setting

from kiro_crew.memory_cloud_sync import control

_PATH = "/api/config/kirocrew"


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    (tmp_path / "config.json").write_text("{}", encoding="utf-8")
    install_sync_policy(monkeypatch, None)
    return tmp_path


# ── the rows ─────────────────────────────────────────────────────────────────


def test_the_policy_row_is_a_capability_that_is_on_unless_a_policy_turns_it_off() -> None:
    from kiro_crew.platform.governance import (
        CAPABILITY,
        SCOPE_CATALOG,
        CapabilityGate,
        parse_policy,
    )

    spec = SCOPE_CATALOG[control.SCOPE]
    assert (spec.kind, spec.capability_default) == (CAPABILITY, True)
    document = {"version": 1, "boot": {}, "capabilities": {"memory_cloud_sync": {"enabled": False}}}
    gate = parse_policy(document).get(control.SCOPE)
    assert isinstance(gate, CapabilityGate) and gate.enabled is False


def test_an_lts_build_keeps_account_sync_off_until_a_policy_names_it() -> None:
    from kiro_crew.platform.governance_parts.baseline import BASELINE_CONTROLS, BASELINE_UNGATED

    assert BASELINE_CONTROLS[control.SCOPE] == {"enabled": False}
    assert control.SCOPE not in BASELINE_UNGATED


def test_the_setting_is_a_boolean_that_is_off_by_default(home) -> None:
    from kiro_crew.config.loader import KiroCrewConfig

    assert control.SETTING == "memory.cloud_sync_enabled"
    assert KiroCrewConfig.load().memory.cloud_sync_enabled is False
    turn_sync_setting(home, True)
    assert KiroCrewConfig.load().memory.cloud_sync_enabled is True
    turn_sync_setting(home, False)
    assert KiroCrewConfig.load().memory.cloud_sync_enabled is False


# ── the answer ───────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "setting, policy, answer",
    [
        (None, None, control.OFF_SETTING),  # nothing names either: off, the default
        (None, True, control.OFF_SETTING),  # a policy that permits it turns nothing on
        (True, None, ""),
        (True, True, ""),
        (False, None, control.OFF_SETTING),
        (False, True, control.OFF_SETTING),
        (True, False, control.OFF_POLICY),
        (None, False, control.OFF_POLICY),
        (False, False, control.OFF_POLICY),  # the policy is named first
    ],
)
def test_sync_is_on_only_when_the_owner_turned_it_on_and_no_policy_forbids_it(
    home, monkeypatch, setting, policy, answer
) -> None:
    if setting is not None:
        turn_sync_setting(home, setting)
    install_sync_policy(monkeypatch, policy)

    assert control.refusal() == answer
    assert control.policy_forbids() is (policy is False)


def test_a_policy_that_names_other_rows_only_leaves_sync_to_the_owner(home, monkeypatch) -> None:
    from kiro_crew.platform import context
    from kiro_crew.platform.governance import parse_policy

    ceiling = parse_policy(
        {"version": 1, "boot": {}, "capabilities": {"telemetry": {"enabled": False}}}
    )
    ctx = SimpleNamespace(governance=ceiling)
    monkeypatch.setattr(context, "current_context", lambda: ctx)
    monkeypatch.setattr(context, "installed_context", lambda: ctx)

    assert control.refusal() == control.OFF_SETTING
    turn_sync_setting(home, True)
    assert control.refusal() == ""


def test_a_policy_that_cannot_be_evaluated_reads_as_forbidden(home, monkeypatch) -> None:
    from kiro_crew.platform import context

    def broken():
        raise RuntimeError("no context")

    monkeypatch.setattr(context, "installed_context", broken)
    monkeypatch.setattr(context, "current_context", broken)

    assert control.policy_forbids() is True and control.refusal() == control.OFF_POLICY


@pytest.mark.parametrize("damage", ["{ not json", "[]"])
def test_settings_that_cannot_be_read_are_not_taken_as_on(home, damage) -> None:
    (home / "config.json").write_text(damage, encoding="utf-8")

    assert control.refusal() == control.UNREADABLE


def test_only_posix_hosts_can_restore(monkeypatch) -> None:
    monkeypatch.setattr(control.os, "name", "nt")
    assert control.host_can_restore() is False
    monkeypatch.setattr(control.os, "name", "posix")
    assert control.host_can_restore() is True


# ── write path: the dashboard ────────────────────────────────────────────────


@web.middleware
async def _owner_identity(request, handler):
    request["user"] = "local-app"
    request["app"] = ""
    return await handler(request)


def _patch_app() -> web.Application:
    from kiro_crew.dashboard.handlers import api_kirocrew_config_patch

    app = web.Application(middlewares=[_owner_identity])
    app["state"] = SimpleNamespace(owner_id="")
    app.router.add_patch(_PATH, api_kirocrew_config_patch)
    return app


async def _patch(value: object) -> web.Response:
    async with TestClient(TestServer(_patch_app())) as client:
        response = await client.patch(_PATH, json={"path": control.SETTING, "value": value})
        await response.read()
        return response


def _stored(home) -> object:
    document = json.loads((home / "config.json").read_text(encoding="utf-8"))
    return document.get("memory", {}).get("cloud_sync_enabled")


@pytest.mark.asyncio
async def test_the_dashboard_refuses_to_turn_sync_on_under_a_policy_that_forbids_it(
    home, monkeypatch
) -> None:
    install_sync_policy(monkeypatch, False)

    response = await _patch(True)

    assert response.status == 403
    assert "administrator" in (await response.json())["error"]
    assert _stored(home) is None


@pytest.mark.asyncio
async def test_the_dashboard_still_turns_sync_off_under_that_policy(home, monkeypatch) -> None:
    install_sync_policy(monkeypatch, False)

    assert (await _patch(False)).status == 200
    assert _stored(home) is False


@pytest.mark.asyncio
@pytest.mark.parametrize("value", [False, True])
async def test_the_dashboard_writes_the_setting_when_no_policy_forbids_it(home, value) -> None:
    assert (await _patch(value)).status == 200
    assert _stored(home) is value
    assert control.refusal() == ("" if value else control.OFF_SETTING)


@pytest.mark.asyncio
async def test_the_dashboard_takes_a_boolean_and_nothing_else(home) -> None:
    assert (await _patch("on")).status == 400
    assert _stored(home) is None


# ── what the dashboard reads to draw its switch ──────────────────────────────


async def _permitted() -> object:
    from aiohttp.test_utils import make_mocked_request

    from kiro_crew.dashboard.handlers.files import api_dashboard_config

    response = await api_dashboard_config(make_mocked_request("GET", "/api/dashboard/config"))
    return json.loads(response.text)["memory_cloud_sync_permitted"]


@pytest.mark.asyncio
@pytest.mark.parametrize("policy, permitted", [(None, True), (True, True), (False, False)])
async def test_the_dashboard_config_says_whether_the_policy_permits_sync(
    home, monkeypatch, policy, permitted
) -> None:
    install_sync_policy(monkeypatch, policy)

    assert await _permitted() is permitted


@pytest.mark.asyncio
async def test_the_policy_answer_is_not_the_owners_setting(home, monkeypatch) -> None:
    install_sync_policy(monkeypatch, None)
    turn_sync_setting(home, False)

    assert control.refusal() == control.OFF_SETTING
    assert await _permitted() is True


def test_the_all_settings_list_links_to_the_memory_page_switch() -> None:
    from kiro_crew.config.schema import SCHEMA_REGISTRY
    from kiro_crew.dashboard.handlers import config_all_settings

    entry = next(e for e in SCHEMA_REGISTRY if e.path == control.SETTING)

    assert config_all_settings.descriptor(entry) == {
        "mode": "control",
        "settingId": "memory.sync-memory-to-the-kiro-account",
    }


@pytest.mark.parametrize("before, after, risk", [(False, True, "widen"), (True, False, "tighten")])
def test_a_change_card_says_turning_sync_on_widens(before, after, risk) -> None:
    """The curated PATCH rule lets a setting.change card propose the key, so the card
    must not read as an ordinary change when it starts sending memory to the account."""
    from kiro_crew import change_card_catalog as catalog

    preview = catalog.build_preview(
        "setting.change", {"path": control.SETTING, "value": after}, {"value": before}, {}
    )

    assert preview["risk"] == risk


# ── write path: the terminal ─────────────────────────────────────────────────


def _config_set(value: str, *, local: bool = False) -> None:
    from kiro_crew.cli_config import _config_cmd

    _config_cmd(
        argparse.Namespace(
            config_action="set", key=control.SETTING, value=value, local=local, file=None
        )
    )


@pytest.mark.parametrize("local", [False, True])
def test_config_set_refuses_to_turn_sync_on_under_a_policy_that_forbids_it(
    home, monkeypatch, capsys, local
) -> None:
    install_sync_policy(monkeypatch, False)

    with pytest.raises(SystemExit) as stopped:
        _config_set("true", local=local)

    assert stopped.value.code == 1
    assert control.SCOPE in capsys.readouterr().err
    assert _stored(home) is None and not (home / "config.local.json").exists()


@pytest.mark.parametrize("local", [False, True])
def test_config_set_refuses_sync_turned_on_inside_an_object_under_that_policy(
    home, monkeypatch, capsys, local
) -> None:
    """A ``true`` inside an object written at the section key is the same write."""
    from kiro_crew.cli_config import _config_cmd

    install_sync_policy(monkeypatch, False)
    section, _, name = control.SETTING.partition(".")

    with pytest.raises(SystemExit) as stopped:
        _config_cmd(
            argparse.Namespace(
                config_action="set",
                key=section,
                value=json.dumps({name: True}),
                local=local,
                file=None,
            )
        )

    assert stopped.value.code == 1
    assert control.SCOPE in capsys.readouterr().err
    assert _stored(home) is None and not (home / "config.local.json").exists()


def test_config_set_still_turns_sync_off_under_that_policy(home, monkeypatch) -> None:
    install_sync_policy(monkeypatch, False)

    _config_set("false")

    assert _stored(home) is False


def test_config_set_turns_sync_off_and_on_again_when_no_policy_forbids_it(home) -> None:
    _config_set("false")
    assert _stored(home) is False and control.refusal() == control.OFF_SETTING
    _config_set("true")
    assert _stored(home) is True and control.refusal() == ""
