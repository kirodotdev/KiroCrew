"""Turning YOLO off sticks, and a local override is honoured whatever it spells.

* A YOLO request that began before an off-switch arms nothing (``off_fence``).
* A renamed key in ``config.local.json`` wins over ``config.json``.
* The kept record ends up with the live grant's terms when a renewal and a refused
  re-arm write it at once, and a refused install is audited with its own reason.
"""

from __future__ import annotations

import asyncio
import json
import threading
import time
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest
from chat_mode_security_helpers import (  # noqa: F401 -- the fixtures are used by name
    state_fixture,
)
from test_chat_yolo import home  # noqa: F401 -- home is a fixture
from test_chat_yolo_off import _client, _owner_request
from test_cli_config_set_bot_name_warning import _set
from test_gateway_yolo_record import _record, armed  # noqa: F401 -- armed is a fixture

from kiro_crew import cli_config, kept_grants, kept_yolo, platform_compat
from kiro_crew import safety_override as so
from kiro_crew import safety_override_grant
from kiro_crew.config.loader import KiroCrewConfig, config_local_path, config_path, overlay_pins
from kiro_crew.dashboard import chat_handlers, chat_yolo
from kiro_crew.dashboard.state import SlotOrigin
from kiro_crew.messaging import commands
from kiro_crew.slack import handler as slack_handler
from kiro_crew.testing.clock import ManualClock


def _trail(grant, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The ``resources`` of every refusal the grant audits."""
    denied: list[str] = []
    real = grant._log_sel

    def _log(**kwargs):
        if kwargs.get("outcome") == "denied":
            denied.append(kwargs["resources"])
        return real(**kwargs)

    monkeypatch.setattr(grant, "_log_sel", _log)
    return denied


def _off_after_scope_read(monkeypatch: pytest.MonkeyPatch) -> None:
    """Settings turns YOLO off right after the request reads the scope as gateway."""

    def _scope() -> str:
        so.safety_override().deactivate("dashboard")
        return chat_yolo.SCOPE_GATEWAY

    monkeypatch.setattr(chat_yolo, "scope", _scope)


class TestAnOffBeatsAnEarlierRequest:
    def test_an_arm_sampled_before_an_off_arms_nothing(
        self, armed: Path, monkeypatch: pytest.MonkeyPatch  # noqa: F811
    ) -> None:
        grant = so.safety_override()
        assert grant.activate("dashboard").active
        denied = _trail(grant, monkeypatch)
        fence = grant.off_epoch
        grant.deactivate("dashboard")
        assert grant.activate("dashboard", off_fence=fence).active is False
        assert grant.has_grant() is False
        assert _record() is None
        assert denied == ["source:dashboard, scope:session, reason:turned_off_since_request"]
        # A request made after the off is a new one.
        assert grant.activate("dashboard", off_fence=grant.off_epoch).active

    def test_an_off_during_the_audit_write_never_reaches_the_record(
        self, armed: Path, monkeypatch: pytest.MonkeyPatch  # noqa: F811
    ) -> None:
        grant = so.safety_override()
        real_log = grant._log_sel

        def _log(**kwargs):
            if kwargs.get("outcome") == "enabled":
                grant.deactivate("dashboard")
            return real_log(**kwargs)

        written: list[Path] = []
        monkeypatch.setattr(grant, "_log_sel", _log)
        monkeypatch.setattr(kept_grants.os, "replace", lambda src, dst: written.append(dst))
        assert grant.activate("dashboard", off_fence=grant.off_epoch).active is False
        assert grant.has_grant() is False
        assert written == []

    def test_an_overtaken_arm_cancels_no_newer_one(
        self, armed: Path, monkeypatch: pytest.MonkeyPatch  # noqa: F811
    ) -> None:
        owners = kept_yolo._owners
        assert (
            kept_yolo.commit_grant(
                "dashboard",
                permanent=False,
                ttl=60,  # flake-ok: a record field, no real time passes
                at=time.time(),
                install=lambda: True,
                current=lambda: False,
            )
            is kept_grants.STALE
        )
        assert kept_yolo._owners == owners
        assert _record() is None

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("path", "body"),
        [
            ("/api/chat/mode", {"mode": "yolo"}),
            ("/api/chat/slots/a/approve", {"action": "yolo", "request_id": "r1"}),
        ],
        ids=["picker", "card"],
    )
    async def test_the_dashboard_answers_yolo_off(
        self,
        armed: Path,  # noqa: F811
        state,
        monkeypatch: pytest.MonkeyPatch,
        path: str,
        body: dict,
    ) -> None:
        slot = state.get_or_create_slot("a", origin=SlotOrigin.USER)
        # A card still waiting: only that one arms YOLO.
        slot._approval_futures["r1"] = asyncio.get_running_loop().create_future()
        _off_after_scope_read(monkeypatch)
        async with _client(state, _owner_request) as client:
            resp = await client.post(path, json=body)
            assert (resp.status, (await resp.json())["code"]) == (409, "yolo_off")
        assert so.safety_override().has_grant() is False

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("path", "body"),
        [
            ("/api/chat/mode", {"mode": "yolo"}),
            ("/api/chat/slots/a/approve", {"action": "yolo", "request_id": "r1"}),
        ],
        ids=["picker", "card"],
    )
    async def test_an_off_after_the_arm_went_in_leaves_no_inherited_approval(
        self,
        armed: Path,  # noqa: F811
        state,
        monkeypatch: pytest.MonkeyPatch,
        path: str,
        body: dict,
    ) -> None:
        slot = state.get_or_create_slot("a", origin=SlotOrigin.USER)
        card = slot._approval_futures["r1"] = asyncio.get_running_loop().create_future()
        monkeypatch.setattr(chat_yolo, "scope", lambda: chat_yolo.SCOPE_GATEWAY)
        real = so.SafetyOverride.activate

        def _then_off(grant, source, ttl=None, *, off_fence=None):
            result = real(grant, source, ttl, off_fence=off_fence)
            grant.deactivate("dashboard")
            return result

        monkeypatch.setattr(so.SafetyOverride, "activate", _then_off)
        async with _client(state, _owner_request) as client:
            resp = await client.post(path, json=body)
            assert (resp.status, (await resp.json())["code"]) == (409, "yolo_off")
        assert not card.done()
        assert "auto" not in [c.args[1] for c in state.sessions.set_approval_policy.call_args_list]

    @pytest.mark.asyncio
    async def test_settings_whole_gateway_sent_before_an_off_arms_nothing(
        self, armed: Path, state, monkeypatch: pytest.MonkeyPatch  # noqa: F811
    ) -> None:
        real = chat_handlers.read_bounded_json

        async def _off_while_reading(request):
            so.safety_override().deactivate("slack")
            return await real(request)

        monkeypatch.setattr(chat_handlers, "read_bounded_json", _off_while_reading)
        async with _client(state, _owner_request) as client:
            resp = await client.post("/api/chat/yolo-scope", json={"scope": "gateway"})
            assert (resp.status, (await resp.json())["code"]) == (409, "yolo_off")
        assert so.safety_override().has_grant() is False

    @pytest.mark.asyncio
    async def test_a_bang_on_sent_before_an_off_arms_nothing(
        self, armed: Path, monkeypatch: pytest.MonkeyPatch  # noqa: F811
    ) -> None:
        monkeypatch.setattr(chat_yolo, "scope", lambda: chat_yolo.SCOPE_GATEWAY)
        slack = AsyncMock()

        async def _off_while_posting(*_args, **_kwargs) -> None:
            so.safety_override().deactivate("slack")

        slack.post_blocks.side_effect = _off_while_posting
        await slack_handler._handle_slash_command(
            "!yolo on", slack, MagicMock(), "C1", "1.0", "1.0", "slack:1.0", "U1"
        )
        assert so.safety_override().has_grant() is False

    @pytest.mark.asyncio
    async def test_a_chat_apps_on_arms_nothing(self, armed: Path) -> None:  # noqa: F811
        def _off_meanwhile(_caller: str, _source: str) -> str:
            so.safety_override().deactivate("dashboard")
            return ""

        reply = await commands.run_yolo_command(
            "on",
            source="telegram",
            caller="owner",
            caller_is_owner=True,
            phrasing=commands.YOLO_PHRASING_PLAIN,
            settings_refusal=_off_meanwhile,
        )
        assert reply == so.ARM_REFUSED_TEXT
        assert so.safety_override().has_grant() is False


class TestARenamedKeyInTheOverlayWins:
    @pytest.mark.parametrize(
        ("section", "base", "overlay", "expected"),
        [
            ("agent", "dangerously_skip_permissions", "yolo", False),
            ("agent", "dangerously_skip_permissions", "dangerouslySkipPermissions", False),
            ("agent", "yolo", "dangerously_skip_permissions", False),
            ("knowledge", "auto_add_documents", "auto_ingest_doc_links", False),
            ("knowledge", "auto_add_documents", "auto_ingest_doc_links", True),
        ],
    )
    def test_whichever_spelling_each_file_uses(
        self,
        home: Path,  # noqa: F811
        section: str,
        base: str,
        overlay: str,
        expected: bool,
    ) -> None:
        config_path().write_text(json.dumps({section: {base: not expected}}))
        config_local_path().write_text(json.dumps({section: {overlay: expected}}))
        canonical = "dangerously_skip_permissions" if section == "agent" else "auto_add_documents"
        config = KiroCrewConfig.load()
        assert getattr(getattr(config, section), canonical) is expected
        # So Settings says the overlay holds it rather than writing a value that loses.
        assert overlay_pins(section, canonical)


class TestTheKeptRecordFollowsTheLiveGrant:
    def test_a_restore_leaves_a_renewal_already_saved(
        self, armed: Path, monkeypatch: pytest.MonkeyPatch  # noqa: F811
    ) -> None:
        grant = so.safety_override()
        assert grant.activate("dashboard").active
        queued: list = []
        monkeypatch.setattr(so, "_enqueue_job", queued.append)
        monkeypatch.setattr(safety_override_grant, "_yolo_policy_permitted_now", lambda: False)
        real_tmp, real_sync = kept_grants._synced_tmp, kept_grants._sync_dir
        writes: list[str] = []

        def _refused(directory, *, best_effort):
            if not best_effort:
                raise OSError("refused")

        def _tmp(path: Path, text: str) -> Path:
            writes.append(text)
            if len(writes) == 2:  # the refused re-arm putting the earlier grant back
                monkeypatch.setattr(
                    safety_override_grant, "_yolo_policy_permitted_now", lambda: True
                )
                assert grant.renew("dashboard").renewed
                while queued:
                    queued.pop(0)()  # the renewal's own write lands first
                # Any later replacement of it would fail its sync and remove it.
                monkeypatch.setattr(kept_grants, "_sync_dir", _refused)
            return real_tmp(path, text)

        monkeypatch.setattr(kept_grants, "_synced_tmp", _tmp)
        assert grant.activate("slack").active is False
        monkeypatch.setattr(kept_grants, "_sync_dir", real_sync)
        assert _record() is not None

    def test_a_renewal_during_a_refused_re_arms_rewrite_reaches_the_disk(
        self, armed: Path, monkeypatch: pytest.MonkeyPatch  # noqa: F811
    ) -> None:
        clock = ManualClock(start=1_000_000.0, monotonic_start=500.0)
        monkeypatch.setattr(platform_compat, "deadline_now", clock.monotonic)
        grant = so.safety_override()
        assert grant.activate("dashboard").active
        clock.advance(1000)
        # The process dies before any job queued from here runs.
        monkeypatch.setattr(so, "_enqueue_job", lambda _job: None)
        monkeypatch.setattr(safety_override_grant, "_yolo_policy_permitted_now", lambda: False)
        real_tmp = kept_grants._synced_tmp
        writes: list[str] = []

        def _tmp(path: Path, text: str) -> Path:
            writes.append(text)
            if len(writes) == 2:  # the refused re-arm putting the earlier grant back
                monkeypatch.setattr(
                    safety_override_grant, "_yolo_policy_permitted_now", lambda: True
                )
                assert grant.renew("dashboard").renewed
            return real_tmp(path, text)

        monkeypatch.setattr(kept_grants, "_synced_tmp", _tmp)
        assert grant.activate("slack").active is False
        record = _record()
        assert record is not None
        assert record["expires_at"] - time.time() > 3000  # the renewed hour, not 2600 s

    def test_a_queued_rewrite_leaves_a_record_saved_after_it_was_queued(
        self, armed: Path, monkeypatch: pytest.MonkeyPatch  # noqa: F811
    ) -> None:
        grant = so.safety_override()
        assert grant.activate("dashboard").active
        queued: list = []
        monkeypatch.setattr(so, "_enqueue_job", queued.append)
        writing, resume = threading.Event(), threading.Event()
        real_tmp, real_dir = kept_grants._synced_tmp, kept_grants._ensure_dir
        real_sync = kept_grants._sync_dir

        def _tmp(path: Path, text: str) -> Path:
            if threading.current_thread() is rearm and not writing.is_set():
                writing.set()
                assert resume.wait(30)
            return real_tmp(path, text)

        rearm = threading.Thread(target=grant.activate, args=("slack",))
        monkeypatch.setattr(kept_grants, "_synced_tmp", _tmp)
        rearm.start()
        assert writing.wait(30)
        assert grant.renew("dashboard").renewed  # queues the rewrite
        worker = threading.current_thread()

        def _sync(directory, **kwargs) -> None:
            if threading.current_thread() is worker:
                raise OSError("refused")
            real_sync(directory, **kwargs)

        def _dir(home_dir):
            if threading.current_thread() is worker and not resume.is_set():
                # The refused re-arm saves the renewed grant before the job writes.
                resume.set()
                rearm.join(30)
                monkeypatch.setattr(kept_grants, "_sync_dir", _sync)
            return real_dir(home_dir)

        monkeypatch.setattr(kept_grants, "_ensure_dir", _dir)
        try:
            for job in list(queued):
                job()
        finally:
            resume.set()
            rearm.join(30)
        assert resume.is_set()
        assert _record() is not None

    def test_a_refused_install_is_audited_with_its_own_reason(
        self, armed: Path, monkeypatch: pytest.MonkeyPatch  # noqa: F811
    ) -> None:
        grant = so.safety_override()
        denied = _trail(grant, monkeypatch)
        caps = iter([0])  # no cap when the arm starts, then 60 s once it saved
        monkeypatch.setattr(grant, "_bounded_cap", lambda: next(caps, 60))
        assert grant.activate("dashboard").active is False
        assert denied == ["source:dashboard, scope:session, reason:cap_shortened_the_saved_terms"]


@pytest.mark.parametrize("spelling", ["yolo", "dangerouslySkipPermissions"])
def test_an_older_overlay_spelling_never_turns_auto_approve_on(
    home: Path, spelling: str  # noqa: F811
) -> None:
    config_path().write_text(json.dumps({"agent": {"dangerously_skip_permissions": False}}))
    config_local_path().write_text(json.dumps({"agent": {spelling: True}}))
    assert KiroCrewConfig.load().agent.dangerously_skip_permissions is False
    assert not overlay_pins("agent", "dangerously_skip_permissions")


def test_config_set_reports_an_older_spelled_overlay_key_as_shadowing(
    home: Path,  # noqa: F811
) -> None:
    config_local_path().write_text(json.dumps({"agent": {"yolo": False}}))
    shadowed = cli_config._written_leaves_overlay_decides(
        "agent.dangerously_skip_permissions", True
    )
    assert shadowed == {("agent", "dangerously_skip_permissions")}


def test_config_set_warns_when_an_unusable_overlay_value_masks_the_write(
    home: Path, capsys  # noqa: F811
) -> None:
    config_path().write_text(json.dumps({"agent": {"yolo": True}}))
    config_local_path().write_text(json.dumps({"agent": {"dangerously_skip_permissions": None}}))
    _set(home, "agent.dangerously_skip_permissions", "false")
    assert "agent.dangerously_skip_permissions is also set in config.local.json" in (
        capsys.readouterr().err
    )


@pytest.mark.parametrize(
    ("section", "written", "overlay", "held", "reported"),
    [
        ("agent", "dangerouslySkipPermissions", "yolo", False, "dangerously_skip_permissions"),
        ("knowledge", "auto_ingest_doc_links", "auto_add_documents", False, "auto_add_documents"),
        ("agent", "yolo", "yolo", True, "yolo"),
    ],
)
def test_config_set_warns_when_a_written_alias_is_shadowed(
    home: Path, capsys, section, written, overlay, held, reported  # noqa: F811
) -> None:
    config_local_path().write_text(json.dumps({section: {overlay: held}}))
    _set(home, section, json.dumps({written: not held}))
    assert f"{section}.{reported} is also set in config.local.json" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("base", "overlay", "warns"),
    [
        ({"yolo": False}, {"dangerouslySkipPermissions": True}, True),
        ({"dangerouslySkipPermissions": True}, {"dangerously_skip_permissions": None}, False),
    ],
    ids=["overlay-alias-wins", "null-overlay-falls-back-to-base-alias"],
)
def test_config_set_warns_only_for_the_spelling_that_loads(
    home: Path, capsys, base, overlay, warns  # noqa: F811
) -> None:
    config_local_path().write_text(json.dumps({"agent": overlay}))
    _set(home, "agent", json.dumps(base))
    err = capsys.readouterr().err
    assert KiroCrewConfig.load().agent.dangerously_skip_permissions is True
    if warns:
        assert "agent.dangerouslySkipPermissions is also set in config.local.json" in err
    else:
        assert "does not apply" not in err


def test_shadow_warning_suggests_commands_using_the_current_key(
    home: Path, capsys  # noqa: F811
) -> None:
    current = "agent.dangerously_skip_permissions"
    config_local_path().write_text(json.dumps({"agent": {"dangerouslySkipPermissions": True}}))
    _set(home, "agent", '{"yolo":false}')
    err = capsys.readouterr().err
    assert "agent.dangerouslySkipPermissions is also set in config.local.json" in err
    assert f"`kirocrew config get {current}`" in err
    assert f"`kirocrew config set --local {current} <value>`" in err
    assert KiroCrewConfig.load().agent.dangerously_skip_permissions is True
    _set(home, current, "false", local=True)
    assert KiroCrewConfig.load().agent.dangerously_skip_permissions is False
