"""An app's approval of a Connection's tools lives only as long as the grant it was given for.

Pinned here: every way a Crew-held grant ends goes through ``crew_oauth.end_grant``, which
withdraws the apps' approvals first and leaves the grant unchanged when it cannot: a
Disconnect, an expired grant that cannot be renewed, a client the vendor dropped
(``invalid_client``) and a new sign-in over a held one. A refresh that rotates the same
grant is not an end. A scan fails when any other code writes or deletes a grant entry.
"""

from __future__ import annotations

import ast
import asyncio
import time
from pathlib import Path
from typing import Any

import pytest

from kiro_crew.apps import connection_call_grants
from kiro_crew.connections import crew_oauth, crew_oauth_dcr
from kiro_crew.connections.crew_oauth import CrewOAuthError, Tokens, TokenStore

SLUG = "atlassian"
_SRC = Path(__file__).resolve().parents[1] / "src" / "kiro_crew"


class FakeVault:
    """The vault calls ``TokenStore`` makes, over a dict of name -> (value, revision)."""

    def __init__(self) -> None:
        self.items: dict[str, tuple[str, str]] = {}
        self._n = 0

    def _rev(self) -> str:
        self._n += 1
        return f"r{self._n}"

    def get_with_revision(self, name: str) -> Any:
        held = self.items.get(name)
        if held is None:
            return None

        class _Value:
            def __init__(self, raw: str) -> None:
                self._raw = raw

            def reveal(self) -> str:
                return self._raw

        return _Value(held[0]), held[1]

    def list_names(self) -> list[str]:
        return list(self.items)

    def set_sync(self, name: str, value: str) -> None:
        self.items[name] = (value, self._rev())

    def set_if_revision_sync(self, name: str, value: str, expected: str | None) -> str | None:
        held = self.items.get(name)
        if (held[1] if held else None) != expected:
            return None
        rev = self._rev()
        self.items[name] = (value, rev)
        return rev

    def delete_sync(self, name: str) -> None:
        self.items.pop(name, None)

    async def delete_if_revision(self, name: str, revision: str) -> bool:
        held = self.items.get(name)
        if held is None or held[1] != revision:
            return False
        del self.items[name]
        return True


@pytest.fixture
def withdrawn(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    seen: list[str] = []
    monkeypatch.setattr(
        connection_call_grants, "revoke_connection", lambda slug: seen.append(slug) or []
    )
    return seen


def _held(vault: FakeVault, **over: Any) -> TokenStore:
    store = TokenStore(vault)
    fields = {"access": "a", "refresh": "r", "expires_at": time.time() + 3600, "scope": ""}
    fields.update(over)
    vault.set_sync(crew_oauth.token_entry_name(SLUG), Tokens(**fields).to_json())
    return store


def _refuse(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(_slug: str) -> list[str]:
        raise connection_call_grants.ApprovalWithdrawalFailed(["some-app"])

    monkeypatch.setattr(connection_call_grants, "revoke_connection", refuse)


# --- each mutator withdraws first, and changes nothing when it cannot -------------------


def test_a_new_sign_in_over_a_held_grant_withdraws_first(withdrawn: list[str]) -> None:
    vault = FakeVault()
    store = _held(vault)
    store.replace(SLUG, Tokens("b", "r2", None, ""))
    assert withdrawn == [SLUG]
    assert store.read(SLUG)[0].access == "b"


@pytest.mark.parametrize("how", ["replace", "delete", "delete_if"])
def test_a_withdrawal_that_cannot_be_confirmed_leaves_the_grant(
    monkeypatch: pytest.MonkeyPatch, how: str
) -> None:
    vault = FakeVault()
    store = _held(vault)
    before = dict(vault.items)
    _refuse(monkeypatch)
    with pytest.raises(CrewOAuthError) as err:
        if how == "replace":
            store.replace(SLUG, Tokens("b", None, None, ""))
        elif how == "delete":
            store.delete(SLUG)
        else:
            asyncio.run(store.delete_if(SLUG, store.read(SLUG)[1]))
    assert err.value.code == "app_approvals_not_withdrawn"
    assert vault.items == before


@pytest.mark.parametrize("how", ["replace", "delete", "delete_if"])
def test_the_withdrawal_runs_while_the_old_pair_is_still_the_one_stored(
    monkeypatch: pytest.MonkeyPatch, how: str
) -> None:
    # A Connection call checks the app's approval again after it reads a token
    # (``connection_calls._token_for_approved``): that is sound only if no other pair
    # can be read before the approvals are gone.
    vault = FakeVault()
    store = _held(vault)
    stored_then: list[str | None] = []

    def withdraw(_slug: str) -> list[str]:
        held = store.read(SLUG)
        stored_then.append(held[0].access if held else None)
        return []

    monkeypatch.setattr(connection_call_grants, "revoke_connection", withdraw)
    if how == "replace":
        store.replace(SLUG, Tokens("b", "r2", None, ""))
        assert store.read(SLUG)[0].access == "b"
    elif how == "delete":
        store.delete(SLUG)
    else:
        assert asyncio.run(store.delete_if(SLUG, store.read(SLUG)[1]))
    assert stored_then == ["a"]


def test_a_refresh_that_rotates_the_grant_withdraws_nothing(withdrawn: list[str]) -> None:
    vault = FakeVault()
    store = _held(vault)
    held = store.read(SLUG)
    assert store.commit(SLUG, Tokens("a2", "r2", None, ""), held[1]) is not None
    assert withdrawn == []


# --- each way a grant ends ------------------------------------------------------------


def test_disconnect_withdraws_before_the_pair_goes(
    withdrawn: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    vault = FakeVault()
    store = _held(vault, refresh=None)

    async def _revoke(_slug: str, _tokens: Any) -> bool:
        return True

    monkeypatch.setattr(crew_oauth, "_revoke", _revoke)
    monkeypatch.setattr(crew_oauth, "_shares_upstream_grant", lambda _s, _st: False)
    monkeypatch.setattr(crew_oauth, "_revoke_needs_live_access", lambda _s, _t: False)
    asyncio.run(crew_oauth.disconnect(SLUG, store))
    assert withdrawn and set(withdrawn) == {SLUG}
    assert store.read(SLUG) is None


def test_an_expired_grant_that_cannot_be_renewed_withdraws(withdrawn: list[str]) -> None:
    vault = FakeVault()
    store = _held(vault, refresh=None, expires_at=time.time() - 60)
    with pytest.raises(CrewOAuthError) as err:
        asyncio.run(crew_oauth.access_token(SLUG, store=store))
    assert err.value.code == "needs_auth"
    assert withdrawn == [SLUG] and store.read(SLUG) is None


def test_an_expired_grant_stays_when_the_withdrawal_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    vault = FakeVault()
    store = _held(vault, refresh=None, expires_at=time.time() - 60)
    _refuse(monkeypatch)
    with pytest.raises(CrewOAuthError) as err:
        asyncio.run(crew_oauth.access_token(SLUG, store=store))
    assert err.value.code == "app_approvals_not_withdrawn"
    assert store.read(SLUG) is not None


def test_a_client_the_vendor_dropped_withdraws(
    withdrawn: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    vault = FakeVault()
    store = _held(vault, expires_at=time.time() - 60)

    async def dead(_slug: str, _refresh: str, *_a: Any, **_k: Any) -> Any:
        raise CrewOAuthError("invalid_client")

    async def forget(_slug: str, *_a: Any, **_k: Any) -> None:
        return None

    monkeypatch.setattr(crew_oauth_dcr, "refresh", dead)
    monkeypatch.setattr(crew_oauth_dcr, "forget_client", forget)
    with pytest.raises(CrewOAuthError) as err:
        asyncio.run(crew_oauth.access_token(SLUG, store=store))
    assert err.value.code == "needs_auth"
    assert withdrawn == [SLUG] and store.read(SLUG) is None


# --- one writer -------------------------------------------------------------------------

_VAULT_WRITES = {
    "set_sync",
    "delete_sync",
    "delete_if_revision",
    "set_if_revision_sync",
    "set_many_sync",
}
#: The only places that write or delete a grant entry. ``keep_client`` stores an
#: owner-added server's pair under a custom key, which no app can ever call.
_ALLOWED = {
    ("connections/crew_oauth.py", "commit"),
    ("connections/crew_oauth.py", "replace"),
    ("connections/crew_oauth.py", "delete"),
    ("connections/crew_oauth.py", "delete_if"),
    ("connections/crew_oauth_dcr.py", "keep_client"),
}


def _grant_writers() -> set[tuple[str, str]]:
    found: set[tuple[str, str]] = set()
    for path in _SRC.rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        if "token_entry_name" not in text:
            continue
        tree = ast.parse(text)
        rel = path.relative_to(_SRC).as_posix()
        for fn in ast.walk(tree):
            if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            for node in ast.walk(fn):
                if (
                    isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Attribute)
                    and node.func.attr in _VAULT_WRITES
                    and "token_entry_name" in ast.unparse(node)
                ):
                    found.add((rel, fn.name))
    return found


def test_only_the_token_store_writes_or_deletes_a_grant() -> None:
    found = _grant_writers()
    assert ("connections/crew_oauth.py", "delete") in found, "the scan found nothing"
    assert found - _ALLOWED == set()
    # Each mutator of a grant withdraws first; only the rotation of one does not.
    source = ast.parse((_SRC / "connections" / "crew_oauth.py").read_text(encoding="utf-8"))
    store = next(n for n in source.body if isinstance(n, ast.ClassDef) and n.name == "TokenStore")
    for fn in store.body:
        if isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)) and fn.name in {
            "replace",
            "delete",
            "delete_if",
        }:
            assert "end_grant" in ast.unparse(fn), fn.name
