"""How often one polled dashboard answer reads kiro-cli's sign-in store.

The dashboard polls ``GET /api/kas-bundle``, ``GET /api/sessions/usage``,
``GET /api/acp-backends`` and ``GET /api/models``, and every read of kiro-cli's
store writes a synchronous SEL audit row
(``lts_sign_in._kiro_cli_entry``). Each answer asks several questions about Kiro
Crew's sign-in, which reads that store, so one answer must read it once and hand
the result to every question, with that one read still audited.

Real vault and kiro-cli stores in a temporary directory. Faked: the build, the
config, kiro-cli's binary, and the relay's own sign-in check
(``kas_route.kiro_cli_signed_out``), which reads the store through another reader
with its own audit id; ``test_identity_fingerprint_read_sharing.py`` counts that one.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from kiro_crew import hooks
from kiro_crew import lts_sign_in as sign_in
from kiro_crew.agent_sdk import kas_bundle
from kiro_crew.auth.store import KasToken, TokenStore
from kiro_crew.dashboard.handlers import kas_bundle as handler

_ARN = "arn:aws:codewhisperer:us-east-1:123456789012:profile/ABCDEFGHIJKL"


class _FakeRequest:
    def __init__(self) -> None:
        self.app = {"state": SimpleNamespace(owner_id="")}
        self.path = "/api/kas-bundle"
        self._items = {"app": "", "user": "local-app"}

    def __getitem__(self, key):
        return self._items[key]

    def __contains__(self, key):
        return key in self._items

    def get(self, key, default=""):
        return self._items.get(key, default)


def _write_kiro_cli_store(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE auth_kv (key TEXT PRIMARY KEY, value TEXT)")
    con.execute("CREATE TABLE state (key TEXT PRIMARY KEY, value TEXT)")
    con.execute(
        "INSERT INTO state VALUES (?, ?)", ("api.codewhisperer.profile", json.dumps({"arn": _ARN}))
    )
    expires = datetime.now(timezone.utc) + timedelta(hours=1)
    con.execute(
        "INSERT INTO auth_kv VALUES (?, ?)",
        (
            "kirocli:odic:token",
            json.dumps({"access_token": "cli-access", "expires_at": expires.isoformat()}),
        ),
    )
    con.commit()
    con.close()


def _save_vault(store: TokenStore) -> None:
    store.save(
        KasToken(
            access_token="vault-access",
            expires_at=datetime.now(timezone.utc) + timedelta(hours=1),
            provider="Enterprise",
            identity="identity_center",
            refresh_token="refresh",
            profile_arn=_ARN,
            auth_method="identity_center",
            token_endpoint="https://idp.example.invalid/token",
        )
    )


@pytest.fixture(name="host")
def host_fixture(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    """A KAS host on a build that prefers the engine, with kiro-cli signed in.

    ``reads`` holds the outcome of every audited read of kiro-cli's store, in
    order; ``vault`` is Kiro Crew's own (empty) sign-in store.
    """
    from kiro_crew.acp import client as acp_client
    from kiro_crew.acp import kas_build_default, kas_route
    from kiro_crew.config import loader_document

    agent = SimpleNamespace(kas_bundle=False, kas_bundle_url="https://h.test", acp_backend="kas")
    monkeypatch.setattr(
        "kiro_crew.config.loader.KiroCrewConfig.load",
        classmethod(lambda cls: SimpleNamespace(agent=agent)),
    )
    monkeypatch.setattr(loader_document, "kas_bundle_declared", lambda: False)
    # The conftest floor keeps the automatic switch closed; this host has it open.
    monkeypatch.setattr(kas_route, "automatic_switch_allowed", lambda pin="": True)
    monkeypatch.setattr(kas_bundle, "installed_bundle", lambda **k: None)
    monkeypatch.setattr(kas_bundle, "require_loadable_host", lambda: None)
    monkeypatch.setattr(kas_build_default, "kas_bundle_preferred_by_build", lambda: True)
    monkeypatch.setattr(kas_build_default, "engine_has_run", lambda: False)
    # kiro-cli is installed and signed in, so the relay can run.
    monkeypatch.setattr(acp_client, "_resolve_kiro_bin", lambda **k: "/opt/kiro/kiro-cli")
    monkeypatch.setattr(kas_route, "crew_entry_skips_launcher", lambda *a: False)
    monkeypatch.setattr(kas_route, "kiro_cli_signed_out", lambda **k: False)
    monkeypatch.delenv("KIRO_API_KEY", raising=False)
    monkeypatch.delenv("KIROCREW_KIRO_BIN", raising=False)

    vault = TokenStore(tmp_path / "vault")
    monkeypatch.setattr("kiro_crew.auth.bridge.default_token_store", lambda: vault)
    monkeypatch.setattr(sign_in, "_kiro_cli_store", lambda: tmp_path / "kiro-cli" / "db.sqlite3")
    _write_kiro_cli_store(tmp_path / "kiro-cli" / "db.sqlite3")

    outcomes: list[str] = []
    real_emit = hooks.emit_internal_read_audit

    def _emit(read_id: str, outcome: str) -> bool:
        if read_id == sign_in.KIRO_CLI_STORE_READ_ID:
            outcomes.append(outcome)
        return real_emit(read_id, outcome)

    monkeypatch.setattr(hooks, "emit_internal_read_audit", _emit)
    return SimpleNamespace(reads=outcomes, vault=vault)


@pytest.mark.asyncio
@pytest.mark.parametrize("crew_signed_in", [True, False], ids=["crew-signed-in", "kiro-cli-only"])
async def test_one_reply_reads_kiro_clis_store_once(
    host: SimpleNamespace, crew_signed_in: bool
) -> None:
    if crew_signed_in:
        _save_vault(host.vault)
    body = await handler._reply_payload(_FakeRequest())
    # The reply still answers from the store: Crew signed in runs new chats on the
    # engine; kiro-cli alone keeps the relay and offers the sign-in that moves them.
    assert body["engine_choice"] == ("engine" if crew_signed_in else "kiro_cli")
    assert body["sign_in_moves_to_engine"] is (not crew_signed_in)
    assert body["chat_needs_sign_in"] is False
    # One read, and that read wrote its own success row.
    assert host.reads == ["success"]


@pytest.mark.asyncio
async def test_each_reply_reads_the_store_again(host: SimpleNamespace) -> None:
    """Nothing is kept between replies: a second poll reads and audits afresh."""
    await handler._reply_payload(_FakeRequest())
    await handler._reply_payload(_FakeRequest())
    assert host.reads == ["success", "success"]


@pytest.mark.asyncio
@pytest.mark.parametrize("crew_signed_in", [True, False], ids=["crew-signed-in", "kiro-cli-only"])
async def test_one_usage_poll_reads_kiro_clis_store_at_most_once(
    host: SimpleNamespace, crew_signed_in: bool
) -> None:
    """The usage reading's owner check asks the vault, which reads no kiro-cli
    store, then, with no Crew sign-in, the route: one read."""
    from kiro_crew.dashboard.handlers import sessions

    if crew_signed_in:
        _save_vault(host.vault)
    per_poll = [] if crew_signed_in else ["success"]
    # Crew signed in owns the reading; kiro-cli alone keeps the relay, so kiro-cli does.
    assert await sessions._vault_owns_usage() is crew_signed_in
    assert host.reads == per_poll
    # Nothing is kept between polls.
    assert await sessions._vault_owns_usage() is crew_signed_in
    assert host.reads == per_poll * 2


@pytest.mark.asyncio
@pytest.mark.parametrize("crew_signed_in", [True, False], ids=["crew-signed-in", "kiro-cli-only"])
async def test_one_harness_panel_reply_reads_kiro_clis_store_once(
    host: SimpleNamespace, crew_signed_in: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``GET /api/acp-backends`` asks whether a Kiro CLI pick runs on KAS, whether
    the Crew sign-in lapsed, then once per Bot pin whether that Bot's route lacks
    one: one read answers every question."""
    from kiro_crew import crewmate_harness
    from kiro_crew.dashboard.handlers import acp_backend_status as panel

    if crew_signed_in:
        _save_vault(host.vault)

    async def _owner(request):
        return None

    monkeypatch.setattr(panel, "_deny_non_owner", _owner)
    monkeypatch.setattr(panel, "_snapshot", lambda: [])
    monkeypatch.setattr(
        crewmate_harness,
        "inherited_harness_source",
        lambda config: SimpleNamespace(as_dict=lambda: {}),
    )
    monkeypatch.setattr(crewmate_harness, "bots_kept_on_kas", lambda config: [])
    monkeypatch.setattr(crewmate_harness, "kas_bot_route_pins", lambda config: {"", "kas"})
    reply = await panel.api_acp_backend_status(_FakeRequest())
    body = json.loads(reply.text)
    assert body["crewmate_harness"]["bots_need_sign_in"] is False
    assert host.reads == ["success"]


@pytest.mark.parametrize("crew_signed_in", [True, False], ids=["crew-signed-in", "kiro-cli-only"])
def test_one_models_relay_check_reads_kiro_clis_store_once(
    host: SimpleNamespace, crew_signed_in: bool
) -> None:
    """``GET /api/models``'s relay check asks whether the Crew sign-in is usable,
    then the route, which asks again: one read answers both."""
    from kiro_crew.dashboard.handlers import models_kas_bundle

    if crew_signed_in:
        _save_vault(host.vault)
    assert models_kas_bundle._crew_sign_in_starts_spawn() is crew_signed_in
    assert host.reads == ["success"]
