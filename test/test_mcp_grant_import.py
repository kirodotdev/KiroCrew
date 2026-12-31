"""The MCP sign-ins the Kiro CLI harness kept are copied into Kiro Crew's vault once.

The ``kiro-crew-copies-the-mcp-sign-ins-the-kiro-cli-harness-kept`` entry in
``docs/decisions/``: on an install that used Kiro CLI, kiro-cli's v2 token and
registration pair for a configured remote MCP server is copied, in the engine's own
entry format, into the grant vault the KAS engine reads, when the vault holds no
sign-in for that server. The source is read only, through no link, audited per file,
and logged by name and count only. Every path is under the test's own HOME and data
home.
"""

from __future__ import annotations

import json
import logging
import os
from pathlib import Path

import pytest

from kiro_crew import agent as agent_mod
from kiro_crew import hooks, kiro_cli_install, mcp_grant, mcp_grant_import, mcp_grant_kas
from kiro_crew.config.paths import data_home
from kiro_crew.connections import mint_kas
from kiro_crew.secrets import SecretVault
from kiro_crew.testing.synthetic_credentials import synth

URL = "https://mcp.example.test/mcp"
OTHER_URL = "https://other.example.test/mcp"
ACCESS = "access-" + synth(32)
REFRESH = "refresh-" + synth(32)
SECRET = "secret-" + synth(24)
TOKEN_MTIME = 1_700_000_000
REGISTRATION_MTIME = 1_699_000_000
NOW = TOKEN_MTIME + 60


@pytest.fixture
def install(monkeypatch, tmp_path):
    """An install that used Kiro CLI, one configured server, and an audit that records."""
    os_home = tmp_path / "home"
    os_home.mkdir()
    monkeypatch.setenv("HOME", str(os_home))
    monkeypatch.setattr(mcp_grant, "kiro_oauth_cache_home", lambda: os_home)
    monkeypatch.setattr(
        "kiro_crew.kiro_prerequisite.kiro_identity_store_path",
        lambda *_a, **_k: tmp_path / "kiro-cli" / "data.sqlite3",
    )
    (data_home() / "config.json").write_text(
        json.dumps({"agent": {"acp_backend": "kiro"}}), encoding="utf-8"
    )
    audits: list[tuple[str, str]] = []
    recorded = {"ok": True}

    def _audit(read_id, outcome):
        audits.append((read_id, outcome))
        return recorded["ok"]

    monkeypatch.setattr(hooks, "emit_internal_read_audit", _audit)
    servers = {"docs": URL}
    monkeypatch.setattr(mcp_grant_import, "_servers", lambda: list(servers.items()))
    return {"os_home": os_home, "audits": audits, "recorded": recorded, "servers": servers}


def _write_pair(url=URL, *, token=None, registration=None) -> tuple[Path, Path]:
    token_path, registration_path = mcp_grant.grant_artifact_paths(url)
    token_path.parent.mkdir(parents=True, exist_ok=True)
    token_doc = {
        "access_token": ACCESS,
        "expires_in": 3600,
        "refresh_token": REFRESH,
        "scope": "read write",
        "token_type": "Bearer",
    }
    registration_doc = {
        "client_id": "client-123",
        "client_secret": None,
        "redirect_uri": "http://127.0.0.1:43123/oauth/callback",
        "scopes": ["read", "write"],
    }
    token_path.write_text(json.dumps(token if token is not None else token_doc), encoding="utf-8")
    registration_path.write_text(
        json.dumps(registration if registration is not None else registration_doc),
        encoding="utf-8",
    )
    os.utime(token_path, (TOKEN_MTIME, TOKEN_MTIME))
    os.utime(registration_path, (REGISTRATION_MTIME, REGISTRATION_MTIME))
    return token_path, registration_path


def _vault() -> SecretVault:
    return SecretVault(mcp_grant_kas.grant_store_root(data_home()))


def _entry(name: str) -> dict | None:
    value = _vault().get(name)
    return None if value is None else json.loads(value.reveal())


def _done() -> bool:
    return os.path.lexists(kiro_cli_install.kas_dir() / mcp_grant_import.DONE_MARKER)


def _snapshot(*paths: Path) -> list[tuple[bytes, int]]:
    return [(path.read_bytes(), path.stat().st_mtime_ns) for path in paths]


def test_the_pair_is_copied_in_the_engines_format(install):
    pair = _write_pair()
    before = _snapshot(*pair)

    assert mcp_grant_import.copy_kiro_cli_sign_ins(now=NOW) == 1

    tokens = _entry(mcp_grant_kas.kas_tokens_entry_name(URL))
    assert tokens == {
        "access_token": ACCESS,
        "refresh_token": REFRESH,
        "token_type": "Bearer",
        "expires_in": 3600,
        "scope": "read write",
        "created_at": TOKEN_MTIME * 1000,
        "expires_at": TOKEN_MTIME * 1000 + 3_600_000,
    }
    client = _entry(mcp_grant_kas.kas_client_entry_name(URL))
    assert client == {
        "client_id": "client-123",
        "refresh_token_grant": "declared",
        "created_at": REGISTRATION_MTIME * 1000,
    }
    assert mcp_grant_kas.kas_grant_presence(URL) is True
    assert _snapshot(*pair) == before
    assert install["audits"] == [(mcp_grant_import.READ_ID, "success")] * 2
    assert _done()


def test_a_confidential_clients_secret_is_copied(install):
    _write_pair(registration={"client_id": "client-123", "client_secret": SECRET})
    assert mcp_grant_import.copy_kiro_cli_sign_ins(now=NOW) == 1
    assert _entry(mcp_grant_kas.kas_client_entry_name(URL))["client_secret"] == SECRET


def test_a_url_with_no_cache_key_is_skipped_and_the_rest_are_copied(install, caplog):
    """A port that is not a number gives kiro-cli's cache key nothing to hash, so
    that server has no sign-in to copy; the pass still copies the others and ends."""
    broken = "https://mcp.example.test:not-a-port/mcp"
    install["servers"].clear()
    install["servers"].update({"broken": broken, "docs": URL})
    _write_pair()

    with caplog.at_level(logging.WARNING, logger=mcp_grant_import.__name__):
        assert mcp_grant_import.copy_kiro_cli_sign_ins(now=NOW) == 1

    assert mcp_grant_kas.kas_grant_presence(URL) is True
    assert _done()
    assert "broken" in caplog.text
    assert "not-a-port" not in caplog.text


class _DisconnectFirst:
    """The MCP lock, held first by a Disconnect that unlinks kiro-cli's pair."""

    def __init__(self, pair, inside):
        self.pair, self.inside = pair, inside

    def __enter__(self):
        for path in self.pair:
            path.unlink()
        self.inside.append(True)

    def __exit__(self, *exc):
        self.inside.append(False)
        return False


def test_a_disconnect_holding_the_mcp_lock_first_leaves_nothing_to_copy(install, monkeypatch):
    """The pass takes the MCP lock a Disconnect holds while it removes the pair, so
    a sign-in the owner disconnects during a start is not written back."""
    from kiro_crew.dashboard.handlers import mcp as mcp_handlers

    inside: list[bool] = []
    pair = _write_pair()
    monkeypatch.setattr(mcp_handlers, "_get_mcp_lock_sync", lambda: _DisconnectFirst(pair, inside))

    assert mcp_grant_import.copy_kiro_cli_sign_ins(now=NOW) == 0

    assert inside == [True, False]
    assert _entry(mcp_grant_kas.kas_tokens_entry_name(URL)) is None


def test_the_servers_the_pairs_and_the_vault_write_are_all_read_under_the_lock(
    install, monkeypatch
):
    from kiro_crew.dashboard.handlers import mcp as mcp_handlers

    held: list[bool] = []
    seen: list[tuple[str, bool]] = []

    class _Lock:
        def __enter__(self):
            held.append(True)

        def __exit__(self, *exc):
            held.pop()
            return False

    _write_pair()
    monkeypatch.setattr(mcp_handlers, "_get_mcp_lock_sync", _Lock)
    servers = mcp_grant_import._servers
    read = mcp_grant_import._read_object
    write = SecretVault.set_many_if_absent_sync
    monkeypatch.setattr(
        mcp_grant_import, "_servers", lambda: seen.append(("servers", bool(held))) or servers()
    )
    monkeypatch.setattr(
        mcp_grant_import, "_read_object", lambda p: seen.append(("read", bool(held))) or read(p)
    )
    monkeypatch.setattr(
        SecretVault,
        "set_many_if_absent_sync",
        lambda self, *a, **k: seen.append(("write", bool(held))) or write(self, *a, **k),
    )

    assert mcp_grant_import.copy_kiro_cli_sign_ins(now=NOW) == 1

    assert seen == [("servers", True), ("read", True), ("read", True), ("write", True)]


def test_the_copy_runs_once(install):
    _write_pair()
    assert mcp_grant_import.copy_kiro_cli_sign_ins(now=NOW) == 1
    for name in mcp_grant_kas.kas_saved_sign_in_names(URL):
        _vault().delete_sync(name)
    install["audits"].clear()

    assert mcp_grant_import.copy_kiro_cli_sign_ins(now=NOW) == 0

    assert install["audits"] == []
    assert _entry(mcp_grant_kas.kas_tokens_entry_name(URL)) is None


@pytest.mark.parametrize(
    "kind", ["tokens", "client"], ids=["held-sign-in", "held-client-registration"]
)
def test_an_entry_the_vault_holds_is_never_overwritten_or_read_over(install, kind):
    _write_pair()
    held = f"kiro.mcp.{mcp_grant_kas.kas_connection_hash(URL)}.{kind}"
    _vault().set_sync(held, json.dumps({"made": "here first"}))

    assert mcp_grant_import.copy_kiro_cli_sign_ins(now=NOW) == 0

    assert _entry(held) == {"made": "here first"}
    assert set(_vault().list_names()) == {held}
    assert install["audits"] == []
    assert _done()


def test_a_sign_in_saved_while_the_files_are_read_wins(install, monkeypatch):
    """The vault write checks again under its lock, so a sign-in the engine saved
    after the pass looked is kept."""
    _write_pair()
    held = mcp_grant_kas.kas_tokens_entry_name(URL)
    real_read = mcp_grant_import._read_object

    def _read_then_engine_saves(path):
        result = real_read(path)
        if path.name.endswith(".registration.json"):
            _vault().set_sync(held, json.dumps({"made": "by the engine"}))
        return result

    monkeypatch.setattr(mcp_grant_import, "_read_object", _read_then_engine_saves)

    assert mcp_grant_import.copy_kiro_cli_sign_ins(now=NOW) == 0

    assert _entry(held) == {"made": "by the engine"}
    assert _entry(mcp_grant_kas.kas_client_entry_name(URL)) is None


def test_a_linked_source_is_refused(install, tmp_path):
    token_path, _registration = _write_pair()
    real = tmp_path / "planted.json"
    real.write_bytes(token_path.read_bytes())
    token_path.unlink()
    try:
        os.symlink(real, token_path)
    except (OSError, NotImplementedError):
        pytest.skip("this host cannot create a file symlink")

    assert mcp_grant_import.copy_kiro_cli_sign_ins(now=NOW) == 0

    assert _entry(mcp_grant_kas.kas_tokens_entry_name(URL)) is None
    assert install["audits"] == [(mcp_grant_import.READ_ID, "unreadable")]
    assert _done()


def test_a_failed_audit_drops_the_read_and_leaves_the_pass_for_the_next_start(install):
    _write_pair()
    install["recorded"]["ok"] = False

    assert mcp_grant_import.copy_kiro_cli_sign_ins(now=NOW) is None

    assert _entry(mcp_grant_kas.kas_tokens_entry_name(URL)) is None
    assert not _done()
    install["recorded"]["ok"] = True
    assert mcp_grant_import.copy_kiro_cli_sign_ins(now=NOW) == 1


def test_a_server_with_no_kiro_cli_sign_in_copies_nothing(install):
    assert mcp_grant_import.copy_kiro_cli_sign_ins(now=NOW) == 0
    assert install["audits"] == [(mcp_grant_import.READ_ID, "missing")]
    assert _done()


def test_an_expired_token_with_no_refresh_token_is_not_copied(install):
    _write_pair(token={"access_token": ACCESS, "token_type": "Bearer", "expires_in": 30})
    assert mcp_grant_import.copy_kiro_cli_sign_ins(now=NOW) == 0
    assert _entry(mcp_grant_kas.kas_tokens_entry_name(URL)) is None


@pytest.mark.parametrize(
    "token",
    [{"token_type": "Bearer"}, {"access_token": ACCESS}, {"access_token": "", "token_type": "B"}],
    ids=["no-access-token", "no-token-type", "empty-access-token"],
)
def test_a_token_file_the_engine_would_refuse_is_not_copied(install, token):
    _write_pair(token=token)
    assert mcp_grant_import.copy_kiro_cli_sign_ins(now=NOW) == 0
    assert set(_vault().list_names()) == set()


def test_a_registration_without_a_client_id_is_not_copied(install):
    _write_pair(registration={"client_secret": SECRET})
    assert mcp_grant_import.copy_kiro_cli_sign_ins(now=NOW) == 0
    assert set(_vault().list_names()) == set()


def test_a_fresh_install_reads_nothing(install):
    (data_home() / "config.json").write_text(
        json.dumps({"agent": {"acp_backend": "kas"}}), encoding="utf-8"
    )
    _write_pair()

    assert mcp_grant_import.copy_kiro_cli_sign_ins(now=NOW) == 0

    assert install["audits"] == []
    assert not mcp_grant_kas.grant_store_root(data_home()).exists()


@pytest.mark.parametrize("servers", [None, []], ids=["chats-not-on-kas", "persistence-off"])
def test_no_vault_a_chat_reads_leaves_the_pass_for_later(install, monkeypatch, servers):
    _write_pair()
    monkeypatch.setattr(mcp_grant_import, "_servers", lambda: servers)

    assert mcp_grant_import.copy_kiro_cli_sign_ins(now=NOW) is None

    assert install["audits"] == []
    assert not _done()


def test_nothing_is_logged_but_names_and_counts(install, caplog):
    install["servers"]["second"] = OTHER_URL
    _write_pair()
    _write_pair(OTHER_URL, registration={"client_id": "client-9", "client_secret": SECRET})
    caplog.set_level(logging.DEBUG)

    assert mcp_grant_import.copy_kiro_cli_sign_ins(now=NOW) == 2

    text = caplog.text
    assert "docs" in text and "second" in text
    for value in (ACCESS, REFRESH, SECRET, URL, OTHER_URL, "client-123", "client-9"):
        assert value not in text


@pytest.fixture
def kas_chats(monkeypatch):
    monkeypatch.setattr(mint_kas._status, "chat_backend_is_kas", lambda: True)
    monkeypatch.setattr(mcp_grant_kas, "persistence_enabled", lambda: True)


def test_only_the_servers_a_kas_chat_signs_in_to_through_the_vault(kas_chats, monkeypatch):
    servers = {
        "bare": {"url": URL},
        "with-oauth": {"url": OTHER_URL, "oauth": {"clientId": "x"}},
        "with-headers": {"url": OTHER_URL, "headers": {"X-Team": "a"}},
        "local": {"command": "npx", "args": ["server"]},
        "non-ascii": {"url": "https://ex\u00e4mple.test/mcp"},
    }
    monkeypatch.setattr(mint_kas, "_configured_servers", lambda: servers)
    assert mint_kas.kas_sign_in_servers() == {"bare": URL}
    assert mint_kas.kas_sign_in_routes(list(servers)) == {
        "bare": True,
        "with-oauth": False,
        "with-headers": False,
        "local": False,
        "non-ascii": False,
    }


@pytest.fixture
def configured(install, kas_chats, monkeypatch, tmp_path):
    """The real server walk over the test's own mcp.json and agents directory."""
    monkeypatch.setattr(mcp_grant_import, "_servers", _REAL_SERVERS)
    monkeypatch.setattr(mint_kas, "_configured_servers", lambda: {})
    mcp_json = tmp_path / "kiro" / "settings" / "mcp.json"
    mcp_json.parent.mkdir(parents=True)
    agents_dir = tmp_path / "kiro" / "agents"
    agents_dir.mkdir()
    monkeypatch.setattr(agent_mod, "_KIRO_MCP_JSON", mcp_json)
    monkeypatch.setattr(agent_mod, "kiro_agents_dir_path", lambda: agents_dir)
    return {"mcp_json": mcp_json, "agents_dir": agents_dir}


_REAL_SERVERS = mcp_grant_import._servers


def test_a_server_the_global_mcp_json_names_is_copied(configured):
    configured["mcp_json"].write_text(
        json.dumps({"mcpServers": {"docs": {"url": URL}, "local": {"command": "npx"}}}),
        encoding="utf-8",
    )
    _write_pair()

    assert mcp_grant_import.copy_kiro_cli_sign_ins(now=NOW) == 1

    assert mcp_grant_kas.kas_grant_presence(URL) is True
    assert _done()


def test_a_server_an_agent_spec_names_is_copied(configured):
    (configured["agents_dir"] / "custom.json").write_text(
        json.dumps({"name": "custom", "mcpServers": {"second": {"url": OTHER_URL}}}),
        encoding="utf-8",
    )
    _write_pair(OTHER_URL)

    assert mcp_grant_import.copy_kiro_cli_sign_ins(now=NOW) == 1

    assert mcp_grant_kas.kas_grant_presence(OTHER_URL) is True


def test_an_unreadable_mcp_json_leaves_the_pass_for_the_next_start(configured):
    configured["mcp_json"].write_text("{not json", encoding="utf-8")
    (configured["agents_dir"] / "custom.json").write_text(
        json.dumps({"name": "custom", "mcpServers": {"docs": {"url": URL}}}), encoding="utf-8"
    )
    _write_pair()

    assert mcp_grant_import.copy_kiro_cli_sign_ins(now=NOW) is None

    assert not mcp_grant_kas.grant_store_root(data_home()).exists()
    assert not _done()


def test_no_server_configured_anywhere_leaves_the_pass_for_later(configured):
    _write_pair()

    assert mcp_grant_import.copy_kiro_cli_sign_ins(now=NOW) is None

    assert not _done()


def test_no_servers_while_chats_are_off_kas_or_persistence_is_off(monkeypatch):
    monkeypatch.setattr(mint_kas, "_configured_servers", lambda: {"bare": {"url": URL}})
    monkeypatch.setattr(mint_kas._status, "chat_backend_is_kas", lambda: False)
    assert mint_kas.kas_sign_in_servers() is None
    monkeypatch.setattr(mint_kas._status, "chat_backend_is_kas", lambda: True)
    monkeypatch.setattr(mcp_grant_kas, "persistence_enabled", lambda: False)
    assert mint_kas.kas_sign_in_servers() == {}
