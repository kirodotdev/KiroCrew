"""Each Crew-held grant carries an id, so an app's approval can name the grant it was given for.

Pinned here: a new sign-in gets a fresh id; a refresh keeps it; a pair stored before ids
existed gets exactly one, compare-and-set on the vault revision, even when two writers
race; a refresh starts only from a pair that already has its id, so no id write takes
the revision a refresh needs, and a refresh that loses its commit never puts its own
token under another grant's id; an entry that holds no pair is "try again", never
"not connected"; and only the token store writes a grant entry.
"""

from __future__ import annotations

import ast
import asyncio
import dataclasses
import time
from pathlib import Path
from typing import Any

import pytest

from kiro_crew.connections import crew_oauth
from kiro_crew.connections.crew_oauth import CrewOAuthError, Tokens, TokenStore

SLUG = "atlassian"
_SRC = Path(__file__).resolve().parents[1] / "src" / "kiro_crew"


class FakeVault:
    """The vault calls ``TokenStore`` makes, over a dict of name -> (value, revision)."""

    def __init__(self) -> None:
        self.items: dict[str, tuple[str, str]] = {}
        self._n = 0
        #: Run once just before the next compare-and-set: another process's write.
        self.before_commit: Any = None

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
        hook, self.before_commit = self.before_commit, None
        if hook is not None:
            hook()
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


def _entry() -> str:
    return crew_oauth.token_entry_name(SLUG)


def _store(vault: FakeVault, **over: Any) -> TokenStore:
    fields = {"access": "a", "refresh": "r", "expires_at": time.time() + 3600, "scope": ""}
    fields.update(over)
    vault.set_sync(_entry(), Tokens(**fields).to_json())
    return TokenStore(vault)


def test_the_id_round_trips_and_a_pair_from_before_ids_reads_without_one() -> None:
    tokens = Tokens("a", "r", None, "", grant="g1")
    assert Tokens.from_json(tokens.to_json()) == tokens
    old = '{"access":"a","refresh":"r","expires_at":null,"scope":""}'
    assert Tokens.from_json(old).grant is None  # type: ignore[union-attr]


def test_a_new_id_is_random_and_carries_nothing() -> None:
    first, second = crew_oauth.new_grant_id(), crew_oauth.new_grant_id()
    assert first != second and len(first) == 32 and int(first, 16) >= 0


def test_a_pair_from_before_ids_gets_one_id_and_keeps_it() -> None:
    vault = FakeVault()
    store = _store(vault)
    held = crew_oauth.ensure_grant_id(SLUG, store)
    assert held is not None and held[0].grant
    again = crew_oauth.ensure_grant_id(SLUG, store)
    assert again == held and store.read(SLUG) == held
    # Nothing else of the pair changed.
    assert dataclasses.replace(held[0], grant=None) == Tokens.from_json(
        Tokens("a", "r", held[0].expires_at, "").to_json()
    )


def test_two_writers_minting_at_once_commit_one_id() -> None:
    vault = FakeVault()
    store = _store(vault)
    other: list[tuple[Tokens, str] | None] = []
    # Another process mints between this reader's read and its compare-and-set.
    vault.before_commit = lambda: other.append(crew_oauth.ensure_grant_id(SLUG, store))
    mine = crew_oauth.ensure_grant_id(SLUG, store)
    assert other[0] is not None and mine is not None
    assert mine[0].grant == other[0][0].grant == store.read(SLUG)[0].grant  # type: ignore[index]


def test_no_pair_is_none_and_an_unparsable_entry_is_try_again() -> None:
    vault = FakeVault()
    assert crew_oauth.ensure_grant_id(SLUG, TokenStore(vault)) is None
    vault.set_sync(_entry(), "not a pair")
    with pytest.raises(CrewOAuthError) as err:
        crew_oauth.ensure_grant_id(SLUG, TokenStore(vault))
    assert err.value.code == "grant_unreadable"


def test_an_entry_that_does_not_open_is_try_again_and_a_wrong_key_raises_its_own_error() -> None:
    from cryptography.exceptions import InvalidTag

    vault = FakeVault()
    store = _store(vault)
    checked: list[list[str]] = []

    def sealed(name: str) -> Any:
        raise InvalidTag()

    vault.get_with_revision = sealed  # type: ignore[method-assign]
    vault.get_items_readable = checked.append  # type: ignore[attr-defined]
    with pytest.raises(CrewOAuthError) as err:
        crew_oauth.ensure_grant_id(SLUG, store)
    assert err.value.code == "grant_unreadable" and checked == [[_entry()]]

    def no_entry_opens(names: list[str]) -> None:
        raise ValueError("Restore the original vault key")

    vault.get_items_readable = no_entry_opens  # type: ignore[attr-defined]
    with pytest.raises(ValueError, match="Restore the original"):
        crew_oauth.ensure_grant_id(SLUG, store)


def test_a_mint_that_keeps_losing_is_try_again(monkeypatch: pytest.MonkeyPatch) -> None:
    vault = FakeVault()
    store = _store(vault)
    monkeypatch.setattr(store, "commit", lambda *_a: None)
    with pytest.raises(CrewOAuthError) as err:
        crew_oauth.ensure_grant_id(SLUG, store)
    assert err.value.code == "grant_unreadable"


def _rotating(monkeypatch: pytest.MonkeyPatch, refresh: str | None = "r2") -> None:
    async def post(_slug: str, _form: Any) -> dict[str, Any]:
        doc: dict[str, Any] = {"access_token": "a2", "expires_in": 3600}
        if refresh:
            doc["refresh_token"] = refresh
        return doc

    async def dcr_refresh(_slug: str, _refresh: str, *_a: Any, **_k: Any) -> dict[str, Any]:
        return await post(_slug, {})

    # Atlassian registers its client by DCR, so its refresh goes through crew_oauth_dcr.
    from kiro_crew.connections import crew_oauth_dcr

    monkeypatch.setattr(crew_oauth_dcr, "refresh", dcr_refresh)
    monkeypatch.setattr(crew_oauth, "_audit", lambda *_a, **_k: None)


def test_a_refresh_keeps_the_grant_id(monkeypatch: pytest.MonkeyPatch) -> None:
    vault = FakeVault()
    store = _store(vault, grant="g1")
    _rotating(monkeypatch)
    tokens = asyncio.run(crew_oauth.usable_tokens(SLUG, force=True, store=store))
    assert (tokens.access, tokens.grant) == ("a2", "g1")
    assert store.read(SLUG)[0].grant == "g1"  # type: ignore[index]


def test_a_refresh_of_a_pair_from_before_ids_starts_from_its_minted_id(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The id is written before the refresh reads its baseline, so the refresh's
    # commit is never beaten by an id-only rewrite (its spent refresh token kept).
    vault = FakeVault()
    store = _store(vault)
    _rotating(monkeypatch)
    tokens = asyncio.run(crew_oauth.usable_tokens(SLUG, force=True, store=store))
    stored = store.read(SLUG)
    assert stored is not None and stored[0] == tokens
    assert tokens.access == "a2" and tokens.refresh == "r2" and tokens.grant


def test_a_refresh_that_loses_to_a_new_sign_in_returns_that_sign_in_whole(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # A refresh of grant A, then a new sign-in B lands before its commit (even with
    # the same refresh-token string): what comes back is B's pair with B's own id,
    # never A's new token under B's id.
    vault = FakeVault()
    store = _store(vault, grant="gA")
    _rotating(monkeypatch, refresh="r")
    signed_in = Tokens("b-access", "r", time.time() + 3600, "", grant="gB")
    vault.before_commit = lambda: store.replace(SLUG, signed_in)
    tokens = asyncio.run(crew_oauth.usable_tokens(SLUG, force=True, store=store))
    assert tokens == signed_in
    assert store.read(SLUG)[0] == signed_in  # type: ignore[index]


def test_a_refresh_that_loses_to_a_pair_without_an_id_returns_it_with_one(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # An older build on the same data home stores a pair with no id before the commit:
    # the pair and revision handed back carry the id, so a 401 on them can be renewed.
    vault = FakeVault()
    store = _store(vault, grant="gA")
    _rotating(monkeypatch, refresh="r")
    vault.before_commit = lambda: store.replace(
        SLUG, Tokens("old-build", "r", time.time() + 3600, "")
    )
    access, revision = asyncio.run(crew_oauth.access_grant(SLUG, force=True, store=store))
    stored = store.read(SLUG)
    assert stored is not None and stored[0].grant
    assert (access, revision) == ("old-build", stored[1])


def test_a_new_sign_in_gets_a_fresh_id() -> None:
    source = (_SRC / "connections" / "crew_oauth.py").read_text(encoding="utf-8")
    tree = ast.parse(source)
    sign_in = next(n for n in ast.walk(tree) if isinstance(n, ast.ClassDef) and n.name == "SignIn")
    text = ast.unparse(sign_in)
    # Every pair a sign-in writes is built with ``grant=new_grant_id()``.
    assert "grant=new_grant_id()" in text
    assert text.index("grant=new_grant_id()") < text.index("target.replace")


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
