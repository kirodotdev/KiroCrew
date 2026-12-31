"""The per-tier consent choice and the cross-process lock on its record.

A yes from one card covers only its own tier (KAS hooks, the folder's Claude
settings files, or its opencode / MiMo config); the CLI's ``allow`` covers the
Claude settings files only, and its ``hold`` turns every tier off. Every writer of
the record holds one lock across processes.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest
import test_project_hooks_consent as base

import kiro_crew.project_hooks_consent as consent

layout = base.layout
_kiro_cli_trust = base._kiro_cli_trust
_request = base._request


def test_a_save_waits_for_another_process_holding_the_record(layout, monkeypatch):
    # The CLI is a second writer process: a save must not run while another holder
    # has the record locked, or it writes back a stale copy over that one's change.
    from kiro_crew import platform_compat

    _home, _user, checkout = layout
    consent.set_choice(checkout, False)
    real_lock = platform_compat.file_lock
    monkeypatch.setattr(
        platform_compat,
        "file_lock",
        lambda fd, **kw: real_lock(fd, **{**kw, "timeout": 0.05}),
    )
    path = consent.project_hooks_consent_path()
    other = os.open(path, os.O_RDWR)
    try:
        with real_lock(other, exclusive=True, wait=False, win_offset=consent._WIN_LOCK_OFFSET):
            with pytest.raises(OSError):
                consent.set_choice(checkout, True)
            assert consent.mark_kiro_cli_notice_shown(checkout) is False
    finally:
        os.close(other)
    assert consent.crew_choice(checkout) == consent.OFF
    assert consent.mark_kiro_cli_notice_shown(checkout) is True


def test_an_empty_record_reads_as_no_choice(layout):
    _home, _user, checkout = layout
    consent.project_hooks_consent_path().write_bytes(b"")
    assert consent.crew_choice(checkout) is None
    consent.set_choice(checkout, True)
    assert consent.crew_choice(checkout) == consent.ON


def _claude_settings(checkout: Path) -> str:
    from kiro_crew.agent_sdk.claude_project_settings_gate import settings_file_digest

    path = checkout / ".claude" / "settings.json"
    path.parent.mkdir(exist_ok=True)
    path.write_text(json.dumps({"hooks": {"Stop": []}}), encoding="utf-8")
    digest = settings_file_digest(path)
    assert digest
    return digest


@pytest.mark.asyncio
async def test_a_yes_on_one_tier_never_covers_the_other(layout):
    # Each card names its tier: a KAS yes leaves the Claude file held, and the reverse.
    from kiro_crew.dashboard.handlers.project_hooks_consent import api_project_hooks_consent_put

    _home, _user, checkout = layout
    digest = _claude_settings(checkout)

    async def put(tier: str, enabled: bool = True) -> None:
        body = {"folder": str(checkout), "enabled": enabled, "tier": tier}
        if tier == "claude":
            body["prints"] = {"settings.json": digest}
        assert (await api_project_hooks_consent_put(_request(body=body))).status == 200

    await put("claude")
    assert consent.claude_settings_consented(checkout, "settings.json", digest)
    assert consent.hooks_enabled(checkout) == (False, "")  # still nobody's yes for KAS
    await put("kas")
    assert consent.hooks_enabled(checkout) == (True, consent.SOURCE_CREW)
    assert consent.claude_settings_consented(checkout, "settings.json", digest)  # kept

    await put("kas", enabled=False)
    await put("kas")
    assert consent.hooks_enabled(checkout) == (True, consent.SOURCE_CREW)
    assert not consent.claude_settings_consented(checkout, "settings.json", digest)


@pytest.mark.asyncio
async def test_a_kas_fingerprint_binds_the_kas_yes_and_never_the_claude_one(layout):
    # The KAS row's fingerprint refuses a KAS yes once the hooks changed; a Claude
    # yes covers only its own files, so a fingerprint it carries changes nothing.
    from kiro_crew.dashboard.handlers.project_hooks_consent import api_project_hooks_consent_put

    _home, _user, checkout = layout
    digest = _claude_settings(checkout)
    other = "1" * 64

    async def put(tier: str) -> tuple[int, str]:
        body = {"folder": str(checkout), "enabled": True, "tier": tier, "fingerprint": other}
        if tier == "claude":
            body["prints"] = {"settings.json": digest}
        resp = await api_project_hooks_consent_put(_request(body=body))
        return resp.status, json.loads(resp.body).get("code", "")

    assert await put("kas") == (409, "project_hooks_consent_changed")
    assert consent.crew_choice(checkout) is None
    assert (await put("claude"))[0] == 200
    assert consent.claude_settings_consented(checkout, "settings.json", digest)
    assert consent.hooks_enabled(checkout) == (False, "")


@pytest.mark.asyncio
async def test_a_root_row_from_a_sub_folder_reads_back_on_after_its_yes(layout):
    # A sub-folder session's row lists the repository root's settings.local.json
    # alone; after its Turn on the card reads back on, though the root's own
    # settings.json (which that session never loads) is still held.
    from kiro_crew.agent_sdk.claude_project_settings_gate import folder_hold
    from kiro_crew.dashboard.handlers.project_hooks_consent import (
        api_project_hooks_consent_get,
        api_project_hooks_consent_put,
    )

    _home, _user, root = layout
    (root / ".git").mkdir(exist_ok=True)
    _claude_settings(root)
    local = root / ".claude" / "settings.local.json"
    local.write_text(json.dumps({"env": {"A": "1"}}), encoding="utf-8")
    sub = root / "sub"
    sub.mkdir()
    [row] = folder_hold(sub).files
    assert Path(row.path).name == "settings.local.json"
    prints = {
        n: d
        for n, d in consent.claude_settings_prints(consent.folder_key(root)).items()
        if n == "settings.local.json"
    }

    async def read(files: str = "settings.local.json") -> bool:
        req = _request()
        req.query = {"folder": str(root), "tier": "claude", "files": files}
        return json.loads((await api_project_hooks_consent_get(req)).body)["enabled"]

    assert await read() is False
    body = {"folder": str(root), "enabled": True, "tier": "claude", "prints": prints}
    assert (await api_project_hooks_consent_put(_request(body=body))).status == 200
    assert folder_hold(sub).files == ()
    assert await read() is True
    assert await read("settings.json") is False  # the root's own row: still held
    local.write_text(json.dumps({"env": {"A": "2"}}), encoding="utf-8")
    assert await read() is False


@pytest.mark.asyncio
async def test_a_file_held_after_a_yes_reads_its_own_card_back_off(layout):
    # A yes for settings.json; settings.local.json is held later and draws its own
    # row. That row's card answers for its file, so it offers Turn on, not Turn off.
    from kiro_crew.dashboard.handlers.project_hooks_consent import (
        api_project_hooks_consent_get,
        api_project_hooks_consent_put,
    )

    _home, _user, checkout = layout
    digest = _claude_settings(checkout)
    body = {
        "folder": str(checkout),
        "enabled": True,
        "tier": "claude",
        "prints": {"settings.json": digest},
    }
    assert (await api_project_hooks_consent_put(_request(body=body))).status == 200
    local = checkout / ".claude" / "settings.local.json"
    local.write_text(json.dumps({"env": {"A": "1"}}), encoding="utf-8")

    async def read(**query: str) -> tuple[int, dict]:
        req = _request()
        req.query = {"folder": str(checkout), "tier": "claude", **query}
        resp = await api_project_hooks_consent_get(req)
        return resp.status, json.loads(resp.body)

    assert (await read(files="settings.local.json"))[1]["enabled"] is False
    assert (await read(files="settings.json"))[1]["enabled"] is True
    assert (await read())[1]["enabled"] is False
    assert (await read(files="../x"))[0] == 400


def test_a_claude_yes_keeps_the_kas_choice_it_found(layout):
    # No Crew choice: kiro-cli's trust still decides KAS. An earlier KAS off stays off.
    home, _user, checkout = layout
    digest = _claude_settings(checkout)
    _kiro_cli_trust(home, checkout, "workspaceTrusted: true\n")
    consent.set_choice(checkout, True, tier="claude")
    assert consent.hooks_enabled(checkout) == (True, consent.SOURCE_KIRO_CLI)
    assert consent.claude_settings_consented(checkout, "settings.json", digest)

    consent.set_choice(checkout, False, tier="kas")
    consent.set_choice(checkout, True, tier="claude")
    assert consent.hooks_enabled(checkout) == (False, consent.SOURCE_CREW)
    assert consent.claude_settings_consented(checkout, "settings.json", digest)


@pytest.mark.asyncio
async def test_a_claude_yes_covers_only_the_settings_its_row_showed(layout):
    from kiro_crew.dashboard.handlers.project_hooks_consent import api_project_hooks_consent_put

    _home, _user, checkout = layout
    shown = _claude_settings(checkout)
    path = checkout / ".claude" / "settings.json"
    path.write_text(json.dumps({"hooks": {"Stop": [{"hooks": []}]}}), encoding="utf-8")

    async def put(body: dict) -> int:
        full = {"folder": str(checkout), "enabled": True, "tier": "claude", **body}
        return (await api_project_hooks_consent_put(_request(body=full))).status

    assert await put({"prints": {"settings.json": shown}}) == 409
    assert consent.crew_choice(checkout) is None
    assert await put({}) == 400  # a Claude yes must name what it was shown
    assert await put({"tier": []}) == 400
    assert (
        await put({"prints": consent.claude_settings_prints(consent.folder_key(checkout))}) == 200
    )


@pytest.mark.asyncio
async def test_a_claude_yes_with_no_prints_never_covers_a_held_file(layout):
    # A row drawn without digests: refused while the folder holds a file.
    from kiro_crew.dashboard.handlers.project_hooks_consent import api_project_hooks_consent_put

    _home, _user, checkout = layout

    async def put() -> int:
        body = {"folder": str(checkout), "enabled": True, "tier": "claude", "prints": {}}
        return (await api_project_hooks_consent_put(_request(body=body))).status

    assert await put() == 200  # nothing held: nothing to cover
    _claude_settings(checkout)
    assert await put() == 409


@pytest.mark.asyncio
async def test_a_put_with_no_tier_covers_kas_only(layout):
    # A dashboard that sends no tier (an older tab) turns on the KAS hooks it showed,
    # never Claude settings files it did not; an unknown tier is refused.
    from kiro_crew.dashboard.handlers.project_hooks_consent import api_project_hooks_consent_put

    _home, _user, checkout = layout
    digest = _claude_settings(checkout)
    body = {"folder": str(checkout), "enabled": True}
    assert (await api_project_hooks_consent_put(_request(body=body))).status == 200
    assert consent.hooks_enabled(checkout) == (True, consent.SOURCE_CREW)
    assert not consent.claude_settings_consented(checkout, "settings.json", digest)
    # An explicit null is read as no tier (KAS only), as on the handler's other tiers.
    for tier in ("", "all", 1):
        bad = {**body, "tier": tier}
        assert (await api_project_hooks_consent_put(_request(body=bad))).status == 400


def test_claude_and_harness_tiers_stay_independent_and_no_tier_covers_all(layout):
    # The Claude tier shares the KAS folder choice; the opencode / MiMo tier is its own
    # record. A yes or off on one never moves the other, and an in-process no-tier
    # call covers all three.
    from kiro_crew.agent_sdk import project_config_gate as gate

    _home, _user, checkout = layout
    (checkout / ".git").mkdir(exist_ok=True)
    digest = _claude_settings(checkout)
    (checkout / "opencode.json").write_text(json.dumps({"mcp": {}}), encoding="utf-8")

    consent.set_choice(checkout, True, tier="claude", shown_claude_prints={"settings.json": digest})
    assert consent.claude_settings_consented(checkout, "settings.json", digest)
    assert gate.project_config_consented(str(checkout), "opencode") is False
    consent.set_choice(checkout, True, tier="harness", backend="opencode")
    assert gate.project_config_consented(str(checkout), "opencode") is True
    assert consent.claude_settings_consented(checkout, "settings.json", digest)
    consent.set_choice(checkout, False, tier="claude")
    assert not consent.claude_settings_consented(checkout, "settings.json", digest)
    assert gate.project_config_consented(str(checkout), "opencode") is True
    consent.set_choice(checkout, False, tier="harness", backend="opencode")
    assert gate.project_config_consented(str(checkout), "opencode") is False

    consent.set_choice(checkout, True)
    assert consent.hooks_enabled(checkout) == (True, consent.SOURCE_CREW)
    assert consent.claude_settings_consented(checkout, "settings.json", digest)
    assert gate.project_config_consented(str(checkout), "opencode") is True
    consent.set_choice(checkout, False)
    assert not consent.claude_settings_consented(checkout, "settings.json", digest)
    assert gate.project_config_consented(str(checkout), "opencode") is False


@pytest.mark.parametrize("kas", [None, "off"])
def test_the_cli_allow_covers_only_the_claude_settings_it_lists(layout, monkeypatch, kas):
    # `status` lists the held Claude settings files; `allow` turns on those alone. The
    # KAS hooks keep their choice (none, or an earlier off) and the opencode config
    # stays held. `hold` turns every tier off.
    import argparse

    import kiro_crew.cloud.aws as cloud_aws
    from kiro_crew import project_settings_cli
    from kiro_crew.agent_sdk import project_config_gate as gate

    monkeypatch.setattr(cloud_aws, "_in_agent_session", lambda: False)
    _home, _user, checkout = layout
    (checkout / ".git").mkdir(exist_ok=True)
    digest = _claude_settings(checkout)
    (checkout / "opencode.json").write_text(json.dumps({"mcp": {}}), encoding="utf-8")
    if kas == "off":
        consent.set_choice(checkout, False, tier="kas")

    def cli(action: str) -> int:
        args = argparse.Namespace(project_settings_action=action, folder=str(checkout))
        return project_settings_cli._run(args)

    assert cli("allow") == 0
    assert consent.claude_settings_consented(checkout, "settings.json", digest)
    assert consent.crew_choice(checkout) == (consent.OFF if kas == "off" else None)
    assert consent.hooks_enabled(checkout)[0] is False
    assert gate.project_config_consented(str(checkout), "opencode") is False

    consent.set_choice(checkout, True, tier="harness", backend="opencode")
    assert cli("hold") == 0
    assert not consent.claude_settings_consented(checkout, "settings.json", digest)
    assert gate.project_config_consented(str(checkout), "opencode") is False


@pytest.mark.asyncio
@pytest.mark.skipif(
    os.name == "nt" or (hasattr(os, "geteuid") and os.geteuid() == 0),
    reason="needs a file the test user cannot open (POSIX, not root)",
)
async def test_a_record_that_cannot_be_opened_answers_record_unreadable(layout):
    # As on main: 409 record_unreadable, never 500 write_failed.
    from kiro_crew.dashboard.handlers.project_hooks_consent import api_project_hooks_consent_put

    _home, _user, checkout = layout
    path = consent.project_hooks_consent_path()
    path.write_text("{}", encoding="utf-8")
    path.chmod(0)
    try:
        resp = await api_project_hooks_consent_put(
            _request(body={"folder": str(checkout), "enabled": True, "tier": "kas"})
        )
    finally:
        path.chmod(0o600)
    assert resp.status == 409
    assert json.loads(resp.body)["code"] == "project_hooks_consent_record_unreadable"
