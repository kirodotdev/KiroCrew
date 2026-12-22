"""Tests for the three ``/api/connections/oauth-clients`` routes.

One record per pre-registered provider, two halves with different custody: the
PUBLIC client id lives in ``config.json`` and is echoed back, the SECRET lives in
the vault and is reported only as ``client_secret_set``. GET is readable by any
dashboard user; PUT and DELETE are owner-only. Everything runs against a scratch
``KIROCREW_HOME`` so neither the operator's config nor their vault is touched.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from config_pending_helpers import dashboard_refusal_layer, make_config_json_pending
from dashboard_owner_helpers import as_owner

from kiro_crew.connections.oauth_clients import (
    client_id_env_name,
    client_secret_env_name,
    resolve_oauth_client,
)
from kiro_crew.connections.registry import get_preregistered_providers
from kiro_crew.dashboard.handlers import connections
from kiro_crew.platform import PlatformCompositionError
from kiro_crew.secrets import SecretVault

BASE = "/api/connections/oauth-clients"
GITHUB_VAULT_NAME = "CONNECTIONS_GITHUB_CLIENT_SECRET"
ASANA_VAULT_NAME = "CONNECTIONS_ASANA_CLIENT_SECRET"
GITHUB_ENV_ID = "KIROCREW_CONNECTIONS_GITHUB_CLIENT_ID"
GITHUB_ENV_SECRET = "KIROCREW_CONNECTIONS_GITHUB_CLIENT_SECRET"
NON_OWNER = {"X-Test-User": "someone-else"}
SECRET = "s3cr3t-value-that-must-never-be-echoed"


# The real refresh, held before the autouse ``refreshed`` fixture replaces it.
_REAL_REFRESH = connections._refresh_client_projections


@pytest.fixture()
def home(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """A scratch config dir + vault; no operator env values leak in."""
    scratch = tmp_path / "home"
    scratch.mkdir()
    monkeypatch.setenv("KIROCREW_HOME", str(scratch))
    # Every pre-registered provider, so an operator's own override for any of
    # them (Gmail, Drive, ...) cannot turn an "unconfigured" record configured.
    for provider in get_preregistered_providers():
        slug = str(provider["slug"])
        monkeypatch.delenv(client_id_env_name(slug), raising=False)
        monkeypatch.delenv(client_secret_env_name(slug), raising=False)
    return scratch


@pytest.fixture(autouse=True)
def refreshed(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Record projection refreshes instead of rebuilding a real agent spec.

    The handler's ``_refresh_client_projections`` cancels the slug's in-flight
    mint and rebuilds ``~/.kiro/agents/kirocrew.json``; neither belongs in a route
    test's scratch home. The recorded slugs let a test assert that a mutation DID
    ask for the refresh, which is the contract the review pinned (a rotated or
    deleted client must not keep authorizing through a stale projection).
    """
    calls: list[str] = []

    async def _record(slug: str) -> bool:
        calls.append(slug)
        return True

    monkeypatch.setattr(connections, "_refresh_client_projections", _record)
    return calls


async def _client(*middlewares) -> TestClient:
    app = web.Application(middlewares=list(middlewares))
    app.router.add_get(BASE, connections.api_connections_oauth_clients)
    app.router.add_put(BASE + "/{slug}", connections.api_connections_oauth_client_put)
    app.router.add_delete(BASE + "/{slug}", connections.api_connections_oauth_client_delete)
    as_owner(app)
    client = TestClient(TestServer(app))
    await client.start_server()
    return client


def _config(home: Path) -> dict:
    path = home / "config.json"
    if not path.exists():
        return {}
    return json.loads(path.read_text(encoding="utf-8"))


def _client_id_record(home: Path, slug: str) -> dict | None:
    return _config(home).get("connections", {}).get("oauth_clients", {}).get(slug)


# ── GET ──


@pytest.mark.asyncio
async def test_get_lists_every_preregistered_provider_unconfigured(home):
    client = await _client()
    try:
        resp = await client.get(BASE)
        assert resp.status == 200
        body = await resp.json()
    finally:
        await client.close()

    assert body["schema_version"] == 1
    by_slug = {c["slug"]: c for c in body["clients"]}
    shipped = (
        ("github", 48101),
        ("asana", 48102),
        ("google-drive", 48103),
        ("gmail", 48104),
        ("google-calendar", 48105),
        ("google-sheets", 48109),
        ("google-docs", 48110),
        ("google-slides", 48111),
        ("dynatrace", 48112),
    )
    # Slack needs its secret too, on a localhost redirect.
    assert set(by_slug) == {slug for slug, _ in shipped} | {"slack"}
    slack = by_slug["slack"]
    assert slack["configured"] is False and slack["confidential"] is True
    assert slack["redirect_uri"] == "http://localhost:48106/callback"
    assert slack["registration_guide"] == "oauth-app-registration/slack.md"
    assert "client_secret" not in slack
    for slug, port in shipped:
        record = by_slug[slug]
        assert record["configured"] is False
        assert record["confidential"] is True
        assert record["client_id"] is None
        assert record["client_id_source"] is None
        assert record["client_secret_set"] is False
        assert record["client_secret_source"] is None
        assert record["redirect_uri"] == f"http://127.0.0.1:{port}/callback"
        # The six Google cards share one app, so they share one guide.
        guide = "google" if slug == "gmail" or slug.startswith("google-") else slug
        assert record["registration_guide"] == f"oauth-app-registration/{guide}.md"
        assert "client_secret" not in record


@pytest.mark.asyncio
async def test_get_never_carries_a_secret_value(home):
    SecretVault(home).set_sync(GITHUB_VAULT_NAME, SECRET)
    client = await _client()
    try:
        resp = await client.get(BASE)
        body = await resp.json()
    finally:
        await client.close()

    assert SECRET not in json.dumps(body)
    github = next(c for c in body["clients"] if c["slug"] == "github")
    assert github["client_secret_set"] is True
    assert github["client_secret_source"] == "vault"


@pytest.mark.asyncio
async def test_get_is_readable_by_a_non_owner(home):
    """The payload is what the gallery needs; it exposes nothing a consent URL
    would not."""
    client = await _client()
    try:
        resp = await client.get(BASE, headers=NON_OWNER)
        assert resp.status == 200
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_get_reports_env_sourced_values(home, monkeypatch):
    monkeypatch.setenv(GITHUB_ENV_ID, "Iv1.from-env")
    monkeypatch.setenv(GITHUB_ENV_SECRET, SECRET)
    client = await _client()
    try:
        body = await (await client.get(BASE)).json()
    finally:
        await client.close()

    github = next(c for c in body["clients"] if c["slug"] == "github")
    assert (github["client_id"], github["client_id_source"]) == ("Iv1.from-env", "env")
    assert (github["client_secret_set"], github["client_secret_source"]) == (True, "env")
    assert github["configured"] is True
    assert SECRET not in json.dumps(body)


# ── PUT: the gate and the validators ──


@pytest.mark.asyncio
async def test_put_is_owner_only(home):
    client = await _client()
    try:
        resp = await client.put(f"{BASE}/github", json={"client_id": "Iv1.x"}, headers=NON_OWNER)
        assert resp.status == 403
        body = await resp.json()
    finally:
        await client.close()

    assert body["code"] == "owner_only"
    assert _client_id_record(home, "github") is None
    assert not (home / "config.json").exists()


@pytest.mark.asyncio
@pytest.mark.parametrize("slug", ["notion", "not-a-provider", "GITHUB!", ""])
async def test_put_rejects_anything_but_a_preregistered_provider(home, slug):
    """Notion is a real provider but a DCR one: there is no client to configure."""
    client = await _client()
    try:
        resp = await client.put(f"{BASE}/{slug}", json={"client_id": "Iv1.x"})
        # An empty slug does not match the route at all.
        assert resp.status in (400, 404)
        if resp.status == 400:
            assert (await resp.json())["code"] == "unknown_provider"
    finally:
        await client.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("bad", ["", "   ", "has space", "ctrl\x01", "a" * 513, 42, None, ["x"]])
async def test_put_rejects_an_unusable_client_id(home, bad):
    client = await _client()
    try:
        resp = await client.put(f"{BASE}/github", json={"client_id": bad})
        assert resp.status == 400
        body = await resp.json()
    finally:
        await client.close()

    assert body["code"] == "invalid_client_id"
    assert _client_id_record(home, "github") is None


@pytest.mark.asyncio
@pytest.mark.parametrize("bad", ["", "   ", "two\nlines", "cr\rhere", "nul\x00", "x" * 4097, 1])
async def test_put_rejects_an_unusable_client_secret(home, bad):
    client = await _client()
    try:
        resp = await client.put(f"{BASE}/github", json={"client_secret": bad})
        assert resp.status == 400
        body = await resp.json()
    finally:
        await client.close()

    assert body["code"] == "invalid_client_secret"
    assert SecretVault(home).list_names() == []


@pytest.mark.asyncio
async def test_put_rejects_secret_and_clear_together(home):
    client = await _client()
    try:
        resp = await client.put(
            f"{BASE}/github", json={"client_secret": SECRET, "client_secret_clear": True}
        )
        assert resp.status == 400
        body = await resp.json()
    finally:
        await client.close()

    assert body["code"] == "invalid_body"
    assert "mutually exclusive" in body["error"]
    assert SecretVault(home).list_names() == []


@pytest.mark.asyncio
@pytest.mark.parametrize("bad", ["true", 1, None, "yes"])
async def test_put_rejects_a_non_boolean_clear_flag(home, bad):
    client = await _client()
    try:
        resp = await client.put(f"{BASE}/github", json={"client_secret_clear": bad})
        assert resp.status == 400
        assert (await resp.json())["code"] == "invalid_body"
    finally:
        await client.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("body", [{}, {"client_secret_clear": False}, {"unrelated": 1}])
async def test_put_with_nothing_to_update_is_a_client_error(home, body):
    client = await _client()
    try:
        resp = await client.put(f"{BASE}/github", json=body)
        assert resp.status == 400
        payload = await resp.json()
    finally:
        await client.close()

    assert payload["code"] == "invalid_body"
    assert "nothing to update" in payload["error"]


@pytest.mark.asyncio
async def test_put_rejects_a_non_object_or_non_json_body(home):
    client = await _client()
    try:
        as_list = await client.put(f"{BASE}/github", json=["client_id"])
        assert as_list.status == 400
        assert (await as_list.json())["code"] == "invalid_body"

        not_json = await client.put(
            f"{BASE}/github", data=b"{not json", headers={"Content-Type": "application/json"}
        )
        assert not_json.status == 400
        assert (await not_json.json())["code"] == "invalid_body"
    finally:
        await client.close()


# ── PUT: the writes ──


@pytest.mark.asyncio
async def test_put_client_id_writes_config_and_stays_unconfigured_for_confidential(home):
    # Pre-existing settings must survive the read-modify-write.
    (home / "config.json").write_text(
        json.dumps({"agent": {"model": "keep-me"}, "connections": {"other": True}}),
        encoding="utf-8",
    )
    client = await _client()
    try:
        resp = await client.put(f"{BASE}/github", json={"client_id": "  Iv1.operator  "})
        assert resp.status == 200
        body = await resp.json()
    finally:
        await client.close()

    assert body["ok"] is True
    record = body["client"]
    assert record["slug"] == "github"
    assert record["client_id"] == "Iv1.operator"  # trimmed
    assert record["client_id_source"] == "config"
    assert record["client_secret_set"] is False
    assert record["configured"] is False  # GitHub is confidential: the id alone is not enough

    config = _config(home)
    assert config["connections"]["oauth_clients"]["github"] == {"client_id": "Iv1.operator"}
    assert config["agent"]["model"] == "keep-me"
    assert config["connections"]["other"] is True
    assert SecretVault(home).list_names() == []


@pytest.mark.asyncio
async def test_put_client_id_overwrites_a_previous_value(home):
    client = await _client()
    try:
        await client.put(f"{BASE}/github", json={"client_id": "Iv1.first"})
        resp = await client.put(f"{BASE}/github", json={"client_id": "Iv1.second"})
        body = await resp.json()
    finally:
        await client.close()

    assert body["client"]["client_id"] == "Iv1.second"
    assert _client_id_record(home, "github") == {"client_id": "Iv1.second"}


@pytest.mark.asyncio
async def test_put_client_secret_stores_in_the_vault_and_configures(home):
    client = await _client()
    try:
        await client.put(f"{BASE}/github", json={"client_id": "Iv1.operator"})
        resp = await client.put(f"{BASE}/github", json={"client_secret": SECRET})
        assert resp.status == 200
        body = await resp.json()
    finally:
        await client.close()

    record = body["client"]
    assert record["client_secret_set"] is True
    assert record["client_secret_source"] == "vault"
    assert record["configured"] is True
    assert SECRET not in json.dumps(body)

    vault = SecretVault(home)
    assert vault.list_names() == [GITHUB_VAULT_NAME]
    held = vault.get(GITHUB_VAULT_NAME)
    assert held is not None and held.reveal() == SECRET
    # The secret never touches config.json.
    assert SECRET not in (home / "config.json").read_text(encoding="utf-8")


@pytest.mark.asyncio
async def test_put_client_secret_is_stored_verbatim(home):
    client = await _client()
    try:
        await client.put(f"{BASE}/github", json={"client_secret": "  padded  "})
    finally:
        await client.close()

    held = SecretVault(home).get(GITHUB_VAULT_NAME)
    assert held is not None and held.reveal() == "  padded  "


@pytest.mark.asyncio
async def test_put_secret_alone_does_not_configure_without_an_id(home):
    client = await _client()
    try:
        body = await (await client.put(f"{BASE}/github", json={"client_secret": SECRET})).json()
    finally:
        await client.close()

    assert body["client"]["client_secret_set"] is True
    assert body["client"]["client_id"] is None
    assert body["client"]["configured"] is False


@pytest.mark.asyncio
async def test_put_both_halves_at_once_configures(home):
    client = await _client()
    try:
        resp = await client.put(
            f"{BASE}/asana", json={"client_id": "asana-app", "client_secret": SECRET}
        )
        assert resp.status == 200
        body = await resp.json()
    finally:
        await client.close()

    assert body["client"]["slug"] == "asana"
    assert body["client"]["configured"] is True
    assert _client_id_record(home, "asana") == {"client_id": "asana-app"}
    assert SecretVault(home).list_names() == [ASANA_VAULT_NAME]


@pytest.mark.asyncio
async def test_put_clear_removes_the_secret_and_unconfigures(home):
    client = await _client()
    try:
        await client.put(
            f"{BASE}/github", json={"client_id": "Iv1.operator", "client_secret": SECRET}
        )
        resp = await client.put(f"{BASE}/github", json={"client_secret_clear": True})
        assert resp.status == 200
        body = await resp.json()
    finally:
        await client.close()

    assert body["client"]["client_secret_set"] is False
    assert body["client"]["client_secret_source"] is None
    assert body["client"]["configured"] is False
    assert body["client"]["client_id"] == "Iv1.operator"  # the id half is untouched
    assert SecretVault(home).list_names() == []


@pytest.mark.asyncio
async def test_put_clear_on_an_absent_secret_is_idempotent(home):
    client = await _client()
    try:
        resp = await client.put(f"{BASE}/github", json={"client_secret_clear": True})
        assert resp.status == 200
    finally:
        await client.close()
    assert SecretVault(home).list_names() == []


@pytest.mark.asyncio
async def test_put_response_reports_env_precedence_over_the_written_value(home, monkeypatch):
    """A stored id is written but an env value still outranks it in the record."""
    monkeypatch.setenv(GITHUB_ENV_ID, "Iv1.from-env")
    client = await _client()
    try:
        body = await (await client.put(f"{BASE}/github", json={"client_id": "Iv1.cfg"})).json()
    finally:
        await client.close()

    assert body["client"]["client_id"] == "Iv1.from-env"
    assert body["client"]["client_id_source"] == "env"
    assert _client_id_record(home, "github") == {"client_id": "Iv1.cfg"}


# ── DELETE ──


@pytest.mark.asyncio
async def test_delete_is_owner_only(home):
    SecretVault(home).set_sync(GITHUB_VAULT_NAME, SECRET)
    client = await _client()
    try:
        resp = await client.delete(f"{BASE}/github", headers=NON_OWNER)
        assert resp.status == 403
        assert (await resp.json())["code"] == "owner_only"
    finally:
        await client.close()
    assert SecretVault(home).list_names() == [GITHUB_VAULT_NAME]


@pytest.mark.asyncio
@pytest.mark.parametrize("slug", ["notion", "not-a-provider"])
async def test_delete_rejects_anything_but_a_preregistered_provider(home, slug):
    client = await _client()
    try:
        resp = await client.delete(f"{BASE}/{slug}")
        assert resp.status == 400
        assert (await resp.json())["code"] == "unknown_provider"
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_delete_removes_both_halves_and_leaves_other_providers_alone(home):
    client = await _client()
    try:
        await client.put(
            f"{BASE}/github", json={"client_id": "Iv1.operator", "client_secret": SECRET}
        )
        await client.put(
            f"{BASE}/asana", json={"client_id": "asana-app", "client_secret": "asana-s"}
        )
        resp = await client.delete(f"{BASE}/github")
        assert resp.status == 200
        body = await resp.json()
    finally:
        await client.close()

    assert body["ok"] is True
    record = body["client"]
    assert record["slug"] == "github"
    assert record["client_id"] is None
    assert record["client_secret_set"] is False
    assert record["configured"] is False

    assert _client_id_record(home, "github") is None
    assert _client_id_record(home, "asana") == {"client_id": "asana-app"}
    assert SecretVault(home).list_names() == [ASANA_VAULT_NAME]


@pytest.mark.asyncio
async def test_delete_with_nothing_stored_is_idempotent(home):
    client = await _client()
    try:
        resp = await client.delete(f"{BASE}/github")
        assert resp.status == 200
        body = await resp.json()
    finally:
        await client.close()

    assert body["client"]["configured"] is False
    # No record to drop, so nothing was written.
    assert _client_id_record(home, "github") is None


@pytest.mark.asyncio
async def test_delete_does_not_touch_env_supplied_values(home, monkeypatch):
    """Environment values are not ours to delete; the record says where they come from."""
    monkeypatch.setenv(GITHUB_ENV_ID, "Iv1.from-env")
    monkeypatch.setenv(GITHUB_ENV_SECRET, SECRET)
    client = await _client()
    try:
        await client.put(
            f"{BASE}/github", json={"client_id": "Iv1.cfg", "client_secret": "vault-s"}
        )
        body = await (await client.delete(f"{BASE}/github")).json()
    finally:
        await client.close()

    record = body["client"]
    assert (record["client_id"], record["client_id_source"]) == ("Iv1.from-env", "env")
    assert (record["client_secret_set"], record["client_secret_source"]) == (True, "env")
    assert record["configured"] is True
    assert _client_id_record(home, "github") is None
    assert SecretVault(home).list_names() == []


# ── projections and atomicity ──


@pytest.mark.asyncio
async def test_every_mutation_refreshes_the_runtime_projections(home, refreshed):
    """A PUT (either half) and a DELETE each ask for the projection refresh, so a
    rotated or deleted client cannot keep authorizing through a stale agent spec or
    an in-flight mint minted from the old record."""
    client = await _client()
    try:
        await client.put(f"{BASE}/github", json={"client_id": "Iv1.operator"})
        await client.put(f"{BASE}/github", json={"client_secret": SECRET})
        await client.delete(f"{BASE}/github")
    finally:
        await client.close()

    assert refreshed == ["github", "github", "github"]


@pytest.mark.asyncio
async def test_a_failed_client_id_write_rolls_the_secret_back(home, monkeypatch):
    """Secret first, id second, and a failed id write restores the secret: the
    stored pair afterwards is the pair that existed BEFORE the request, never a new
    secret next to an old id."""
    vault = SecretVault(home)
    vault.set_sync(GITHUB_VAULT_NAME, "old-secret")

    async def _boom(*_args, **_kwargs):
        raise OSError("disk full")

    monkeypatch.setattr("kiro_crew.dashboard.chat_utils.run_config_write", _boom)

    client = await _client()
    try:
        resp = await client.put(
            f"{BASE}/github", json={"client_id": "Iv1.new", "client_secret": "new-secret"}
        )
        assert resp.status == 500
        body = await resp.json()
        assert body["code"] == "config_write_failed"
    finally:
        await client.close()

    held = vault.get(GITHUB_VAULT_NAME)
    assert held is not None and held.reveal() == "old-secret"
    assert _client_id_record(home, "github") is None


@pytest.mark.asyncio
async def test_a_failed_client_id_write_removes_a_secret_that_did_not_exist_before(
    home, monkeypatch
):
    """The rollback restores ABSENCE too: with no prior secret, the new one is
    deleted rather than left orphaned without its id."""

    async def _boom(*_args, **_kwargs):
        raise OSError("disk full")

    monkeypatch.setattr("kiro_crew.dashboard.chat_utils.run_config_write", _boom)

    client = await _client()
    try:
        resp = await client.put(
            f"{BASE}/github", json={"client_id": "Iv1.new", "client_secret": "new-secret"}
        )
        assert resp.status == 500
    finally:
        await client.close()

    assert SecretVault(home).list_names() == []


# ── a stored secret that fails to decrypt ──


def _seal_under_another_key(home: Path, tmp_path: Path, name: str) -> None:
    """Put ``name`` into ``home``'s vault as another install's vault sealed it."""
    other = tmp_path / "other-install"
    SecretVault(other).set_sync(name, "sealed-elsewhere")
    foreign = json.loads((other / ".vault" / "secrets.enc").read_text(encoding="utf-8"))
    store = home / ".vault" / "secrets.enc"
    envelope = json.loads(store.read_text(encoding="utf-8"))
    envelope["entries"][name] = foreign["entries"][name]
    store.write_text(json.dumps(envelope), encoding="utf-8")


@pytest.mark.asyncio
async def test_a_secret_that_fails_to_decrypt_is_replaced_by_a_new_one(home, tmp_path):
    vault = SecretVault(home)
    vault.set_sync(ASANA_VAULT_NAME, "asana-s")
    _seal_under_another_key(home, tmp_path, GITHUB_VAULT_NAME)

    client = await _client()
    try:
        resp = await client.put(
            f"{BASE}/github", json={"client_id": "Iv1.operator", "client_secret": "new-secret"}
        )
        assert resp.status == 200
    finally:
        await client.close()

    github = next(p for p in get_preregistered_providers() if p["slug"] == "github")
    resolved = resolve_oauth_client(github, config=_config(home), vault=vault)
    assert resolved is not None and resolved.client_secret == "new-secret"
    held = vault.get(ASANA_VAULT_NAME)
    assert held is not None and held.reveal() == "asana-s"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("method", "body"),
    [("put", {"client_secret_clear": True}), ("delete", None)],
    ids=["clear", "remove"],
)
async def test_a_secret_that_fails_to_decrypt_can_be_cleared_or_removed(
    home, tmp_path, method, body
):
    vault = SecretVault(home)
    vault.set_sync(ASANA_VAULT_NAME, "asana-s")
    _seal_under_another_key(home, tmp_path, GITHUB_VAULT_NAME)

    client = await _client()
    try:
        resp = await getattr(client, method)(f"{BASE}/github", json=body)
        assert resp.status == 200
    finally:
        await client.close()

    assert vault.list_names() == [ASANA_VAULT_NAME]


@pytest.mark.asyncio
async def test_a_vault_key_that_opens_no_entry_still_refuses_the_write(home):
    """A replaced key fails every entry alike: one fault to restore, never a
    reason to write over an entry the original key still opens."""
    vault = SecretVault(home)
    vault.set_sync(ASANA_VAULT_NAME, "asana-s")
    vault.set_sync(GITHUB_VAULT_NAME, "old-secret")
    (home / ".vault" / ".vault_key").write_bytes(b"\x01" * 32)
    store = home / ".vault" / "secrets.enc"
    before = store.read_bytes()

    client = await _client()
    try:
        resp = await client.put(f"{BASE}/github", json={"client_secret": "new-secret"})
        assert resp.status == 500
    finally:
        await client.close()

    assert store.read_bytes() == before


# ── the mint route honours the same predicate ──


@pytest.mark.asyncio
async def test_mint_refuses_an_unconfigured_preregistered_provider(home):
    """No client on record means nothing to authorize against: the mint route
    answers 409 ``client_not_configured`` instead of spawning a kiro-cli process
    that can only come back with the vendor's "unknown client" error."""
    app = web.Application()
    app.router.add_post("/api/connections/mint", connections.api_connections_mint)
    as_owner(app)
    client = TestClient(TestServer(app))
    await client.start_server()
    try:
        resp = await client.post("/api/connections/mint", json={"slug": "github"})
        assert resp.status == 409
        body = await resp.json()
        assert body["code"] == "client_not_configured"
        assert body["slug"] == "github"
    finally:
        await client.close()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("saved", "missing"),
    [
        ("client_id", "(missing: Client secret)"),
        ("secret", "(missing: Client ID)"),
        ("nothing", "(missing: Client ID and Client secret)"),
    ],
)
async def test_mint_refusal_names_the_missing_half_of_the_oauth_app(home, saved, missing):
    """A Client ID saved without its secret, or a secret without its id, is refused
    like no app at all, so the refusal names the field still empty."""
    if saved == "client_id":
        (home / "config.json").write_text(
            json.dumps({"connections": {"oauth_clients": {"github": {"client_id": "Iv1.cfg"}}}}),
            encoding="utf-8",
        )
    if saved == "secret":
        SecretVault(home).set_sync(GITHUB_VAULT_NAME, SECRET)
    app = web.Application()
    app.router.add_post("/api/connections/mint", connections.api_connections_mint)
    as_owner(app)
    client = TestClient(TestServer(app))
    await client.start_server()
    try:
        resp = await client.post("/api/connections/mint", json={"slug": "github"})
        assert resp.status == 409
        body = await resp.json()
    finally:
        await client.close()

    assert body["code"] == "client_not_configured"
    assert body["error"].endswith(missing)


@pytest.mark.asyncio
async def test_mint_refuses_slack_while_crew_is_not_doing_the_sign_in(home, monkeypatch):
    """Slack's client never leaves the vault, so no kiro-cli Connect can present it.

    A Slack app is saved and the preview is off: the mint route answers 409
    ``crew_sign_in_required`` and starts neither a warm adoption nor a cold mint.
    """
    import kiro_crew.connections.warm as warm_mod
    from kiro_crew.connections import crew_oauth

    (home / "config.json").write_text(
        json.dumps({"connections": {"oauth_clients": {"slack": {"client_id": "123.456"}}}}),
        encoding="utf-8",
    )
    SecretVault(home).set_sync("CONNECTIONS_SLACK_CLIENT_SECRET", SECRET)
    monkeypatch.setattr(crew_oauth, "enabled", lambda: False)
    started: list[str] = []

    async def _cold(slug: str, *args: object, **kwargs: object) -> web.Response:
        started.append(f"cold:{slug}")
        return web.json_response({"ok": True})

    async def _adopt(slug: str, *args: object, **kwargs: object) -> None:
        started.append(f"warm:{slug}")
        return None

    monkeypatch.setattr(connections, "_start_cold_mint", _cold)
    monkeypatch.setattr(warm_mod, "adopt_shared_mint", _adopt)
    app = web.Application()
    app.router.add_post("/api/connections/mint", connections.api_connections_mint)
    as_owner(app)
    client = TestClient(TestServer(app))
    await client.start_server()
    try:
        resp = await client.post("/api/connections/mint", json={"slug": "slack"})
        assert resp.status == 409
        body = await resp.json()
        assert body["code"] == "crew_sign_in_required"
        assert body["slug"] == "slack"
    finally:
        await client.close()
    assert started == []


@pytest.mark.asyncio
async def test_saving_the_slack_app_forgets_the_owner_grant_the_card_takes_over(home):
    """Once the app is configured the card owns the owner's ``slack`` entry, not ``Slack``.

    The grant Crew held for that entry under the owner key goes, its client too. A
    letter-case variant at the card's url keeps its own sign-in, so its grant stays.
    A client id alone configures nothing, so the card still yields and both stay.
    """
    from kiro_crew.connections import crew_oauth, crew_oauth_dcr

    url = "https://mcp.slack.com/mcp"
    servers = {name: {"url": url} for name in ("slack", "Slack")}
    (home / "config.json").write_text(
        json.dumps({"connections": {"owner_mcp_servers": servers}}), encoding="utf-8"
    )
    issued = crew_oauth_dcr.Client(
        "c", None, 0.0, "none", "http://localhost:48106/callback", "", url, "", "", None, False
    )
    taken, kept = crew_oauth.custom_key("slack", url), crew_oauth.custom_key("Slack", url)
    for key in (taken, kept):
        crew_oauth_dcr.keep_client(key, issued, crew_oauth.Tokens("at", "rt", None, ""))
    store = crew_oauth.TokenStore()
    client = await _client()
    try:
        assert (await client.put(f"{BASE}/slack", json={"client_id": "123.456"})).status == 200
        assert store.present(taken)
        assert (await client.put(f"{BASE}/slack", json={"client_secret": SECRET})).status == 200
    finally:
        await client.close()

    assert not store.present(taken) and crew_oauth_dcr.ClientStore().read(taken)[0] is None
    assert store.present(kept) and crew_oauth_dcr.ClientStore().read(kept)[0] is not None


@pytest.mark.asyncio
async def test_a_failed_projection_refresh_is_reported_not_hidden(home, monkeypatch):
    """The record commits (the vault is the source of truth and reverting it would
    keep the retired credential authoritative), but the response says the agent
    spec did not follow, so the operator does not assume the rotation took."""

    async def _broken(slug: str) -> bool:
        return False

    monkeypatch.setattr(connections, "_refresh_client_projections", _broken)

    client = await _client()
    try:
        resp = await client.put(f"{BASE}/github", json={"client_secret": SECRET})
        assert resp.status == 500
        body = await resp.json()
        assert body["code"] == "projection_refresh_failed"
        assert body["client"]["client_secret_set"] is True
        assert SECRET not in json.dumps(body)
        assert "governance" not in body["error"]
    finally:
        await client.close()

    # Committed regardless.
    held = SecretVault(home).get(GITHUB_VAULT_NAME)
    assert held is not None and held.reveal() == SECRET


@pytest.mark.asyncio
async def test_a_composition_refused_refresh_names_governance(home, monkeypatch):
    """The rebuild stopped because this host's enterprise setup could not be built:
    the same committed-record, stale-projection answer, with a reason naming the cause."""

    async def _refused(slug: str) -> str:
        return "composition_refused"

    monkeypatch.setattr(connections, "_refresh_client_projections", _refused)

    client = await _client()
    try:
        resp = await client.put(f"{BASE}/github", json={"client_secret": SECRET})
        assert resp.status == 500
        body = await resp.json()
        assert body["code"] == "projection_refresh_failed"
        assert "enterprise setup could not be built (governance)" in body["error"]
        assert body["client"]["client_secret_set"] is True
        resp = await client.delete(f"{BASE}/github")
        assert resp.status == 500
        assert "(governance)" in (await resp.json())["error"]
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_delete_restores_the_secret_when_the_config_drop_fails(home, monkeypatch):
    """DELETE mirrors the PUT: vault first, config second, and a failed config write
    puts the secret back so the pair on disk is the pair from before the request."""
    vault = SecretVault(home)
    vault.set_sync(GITHUB_VAULT_NAME, "keep-me")

    async def _boom(*_args, **_kwargs):
        raise OSError("disk full")

    monkeypatch.setattr("kiro_crew.dashboard.chat_utils.run_config_write", _boom)

    client = await _client()
    try:
        resp = await client.delete(f"{BASE}/github")
        assert resp.status == 500
        assert (await resp.json())["code"] == "config_write_failed"
    finally:
        await client.close()

    held = vault.get(GITHUB_VAULT_NAME)
    assert held is not None and held.reveal() == "keep-me"


@pytest.mark.asyncio
@pytest.mark.parametrize("method", ["put", "delete"])
async def test_a_pending_config_json_restores_the_secret_and_answers_the_pending_code(
    home, monkeypatch, method
):
    """config.json has a change pending owner review: the config half is refused, the
    secret goes back to what it was, and the dashboard chain answers 409 with the code
    the UI translates instead of the route's own 500."""
    vault = SecretVault(home)
    vault.set_sync(GITHUB_VAULT_NAME, "old-secret")
    record = {"connections": {"oauth_clients": {"github": {"client_id": "Iv1.old"}}}}
    (home / "config.json").write_text(json.dumps(record) + "\n", encoding="utf-8")
    make_config_json_pending(monkeypatch)

    client = await _client(dashboard_refusal_layer())
    try:
        if method == "put":
            resp = await client.put(
                f"{BASE}/github", json={"client_id": "Iv1.new", "client_secret": "new-secret"}
            )
        else:
            resp = await client.delete(f"{BASE}/github")
        assert resp.status == 409
        assert (await resp.json())["code"] == "file_pending_review"
    finally:
        await client.close()

    held = vault.get(GITHUB_VAULT_NAME)
    assert held is not None and held.reveal() == "old-secret"


@pytest.mark.asyncio
async def test_rollback_leaves_a_secret_someone_else_wrote_in_between(home, monkeypatch):
    """The rollback is scoped to THIS request's write: if the vault entry changed
    underneath (a Secrets-panel write), the newer value stays rather than being
    replaced with the request's stale snapshot."""
    vault = SecretVault(home)
    vault.set_sync(GITHUB_VAULT_NAME, "old-secret")

    async def _boom_after_side_write(*_args, **_kwargs):
        # Simulate a concurrent writer landing between the vault write and the
        # config write of the request under test.
        vault.set_sync(GITHUB_VAULT_NAME, "newer-from-elsewhere")
        raise OSError("disk full")

    monkeypatch.setattr("kiro_crew.dashboard.chat_utils.run_config_write", _boom_after_side_write)

    client = await _client()
    try:
        resp = await client.put(
            f"{BASE}/github", json={"client_id": "Iv1.new", "client_secret": "mine"}
        )
        assert resp.status == 500
    finally:
        await client.close()

    held = vault.get(GITHUB_VAULT_NAME)
    assert held is not None and held.reveal() == "newer-from-elsewhere"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("rebuild", "expected"),
    [
        pytest.param(
            lambda **kw: (kw["_wrote_out"].append(True), Path("/dev/null"))[1],
            True,
            id="wrote",
        ),
        # The shared-home guard refused: the path comes back and nothing is written.
        pytest.param(lambda **_: Path("/dev/null"), None, id="declined"),
        pytest.param(
            lambda **_: (_ for _ in ()).throw(RuntimeError("boom")),
            False,
            id="raised",
        ),
        pytest.param(
            lambda **_: (_ for _ in ()).throw(PlatformCompositionError("companion missing")),
            "composition_refused",
            id="composition-refused",
        ),
    ],
)
async def test_the_projection_refresh_tells_a_decline_from_a_failure(
    monkeypatch, rebuild, expected
):
    import kiro_crew.agent as agent_mod
    import kiro_crew.connections.mint as mint_mod

    async def _no_mint(slug: str) -> None:
        return None

    class _NoLock:
        async def __aenter__(self):
            return None

        async def __aexit__(self, *exc):
            return None

    monkeypatch.setattr(mint_mod, "cancel_mint", _no_mint)
    monkeypatch.setattr(connections, "_scrub_preregistered_oauth_copies", lambda slug: None)
    monkeypatch.setattr(connections, "_get_mcp_lock", _NoLock)
    monkeypatch.setattr(agent_mod, "rebuild_agent_config", rebuild)

    assert await _REAL_REFRESH("github") == expected


@pytest.mark.asyncio
async def test_a_declined_rebuild_answers_success_and_says_the_spec_did_not_follow(
    home, monkeypatch
):
    """A decline repeats on every call, so a 500 would never clear: the save is
    answered and audited, and the response says the agent spec did not follow."""

    async def _declined(slug: str) -> None:
        return None

    audits: list[dict] = []
    monkeypatch.setattr(connections, "_refresh_client_projections", _declined)
    monkeypatch.setattr(
        connections, "sel", lambda: SimpleNamespace(log_api_access=lambda **kw: audits.append(kw))
    )

    client = await _client()
    try:
        resp = await client.put(f"{BASE}/github", json={"client_secret": SECRET})
        assert resp.status == 200
        body = await resp.json()
        assert body["agent_spec_rewritten"] is False
        assert SECRET not in json.dumps(body)
        resp = await client.delete(f"{BASE}/github")
        assert resp.status == 200
        assert (await resp.json())["agent_spec_rewritten"] is False
    finally:
        await client.close()

    assert [a["operation"] for a in audits] == [
        "connections_oauth_client_put",
        "connections_oauth_client_delete",
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "mine",
    [
        {"clientId": "mine"},
        {
            "clientId": "mine",
            "clientSecret": "my-own-secret",
            "redirectUri": "http://localhost:3118/cb",
        },
    ],
    ids=["no-secret", "secret"],
)
async def test_saving_the_slack_record_leaves_the_users_own_slack_entries_alone(
    home, monkeypatch, tmp_path, mine
):
    """Saving Slack's OAuth app runs the real scope scrub: it must not rewrite the
    user's ``slack`` entries, in Kiro Crew's ``mcp.json`` or in the global file a
    standalone kiro-cli reads."""
    import kiro_crew.agent as agent_mod
    import kiro_crew.connections.mint as mint_mod
    from kiro_crew.dashboard.handlers import mcp as mcp_handlers

    url = "https://mcp.slack.com/mcp"
    store, kiro_global = tmp_path / "crew-mcp.json", tmp_path / "kiro-mcp.json"
    for path in (store, kiro_global):
        path.write_text(
            json.dumps({"mcpServers": {"slack": {"url": url, "oauth": dict(mine)}}}),
            encoding="utf-8",
        )
    before = {path: path.read_bytes() for path in (store, kiro_global)}
    monkeypatch.setattr(mcp_handlers, "_kirocrew_mcp_json", lambda: store)
    monkeypatch.setattr(mcp_handlers, "_GLOBAL_MCP_JSON", kiro_global)
    monkeypatch.setattr(mcp_handlers, "_extra_mcp_scopes", lambda: [])

    async def _no_mint(slug: str) -> None:
        return None

    class _NoLock:
        async def __aenter__(self):
            return None

        async def __aexit__(self, *exc):
            return None

    monkeypatch.setattr(mint_mod, "cancel_mint", _no_mint)
    monkeypatch.setattr(connections, "_get_mcp_lock", _NoLock)
    monkeypatch.setattr(agent_mod, "rebuild_agent_config_reporting", lambda: (None, True))
    monkeypatch.setattr(connections, "_refresh_client_projections", _REAL_REFRESH)

    client = await _client()
    try:
        resp = await client.put(
            f"{BASE}/slack", json={"client_id": "123.456", "client_secret": SECRET}
        )
        assert resp.status == 200, await resp.text()
    finally:
        await client.close()

    for path, raw in before.items():
        assert path.read_bytes() == raw, path
