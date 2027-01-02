"""KAS sign-ins: saved tokens always sit beside the client that obtained them.

A registration stays in memory, shared by the engines of one gateway, until its
tokens arrive; then both are saved in one write. These tests pin which client each
engine is given after every kind of write and delete. What persists at all, and
what is refused, is in ``test_kas_mcp_secret_storage.py``.
"""

from __future__ import annotations

import gc
import itertools
import json
import logging
import weakref

import pytest

from kiro_crew.acp import kas_secret_storage as kss

_HASH = "ab" * 32
_TOKENS_KEY = f"kiro.mcp.{_HASH}.tokens"
_CLIENT_KEY = f"kiro.mcp.{_HASH}.client"
_PATH_TOKENS_KEY = f"kiro.mcp.{_HASH}.kiro-path-tokens"
_PATH_CLIENT_KEY = f"kiro.mcp.{_HASH}.kiro-path-client"
_VERIFIER_KEY = f"kiro.mcp.{_HASH}.verifier"


def _server(tmp_path) -> kss.SecretStorageServer:
    return kss.SecretStorageServer(kss.McpGrantStore(tmp_path))


def _registration(client_id: str, name: str = "Kiro") -> str:
    """A ``client`` value shaped like the engine's."""
    return json.dumps({"client_id": client_id, "client_name": name})


def _sign_in(refresh: str) -> str:
    """A ``tokens`` value shaped like the engine's."""
    return json.dumps({"access_token": f"at-{refresh}", "refresh_token": refresh, "created_at": 0})


_CLIENT_OF = {_TOKENS_KEY: _CLIENT_KEY, _PATH_TOKENS_KEY: _PATH_CLIENT_KEY}
_OTHER_CLIENT_OF = {_TOKENS_KEY: _PATH_CLIENT_KEY, _PATH_TOKENS_KEY: _CLIENT_KEY}
_PAIR_CASES = pytest.mark.parametrize("tokens_key", [_TOKENS_KEY, _PATH_TOKENS_KEY])


_CLIENT_KINDS = (".client", ".kiro-path-client")
_STAMPS = itertools.count(1)


def _unstamped(value: str) -> str:
    """A ``client`` value without the engine's stamp, which it drops on every read."""
    doc = json.loads(value)
    doc.pop("created_at", None)
    return json.dumps(doc)


async def _get(server, key):
    value = (await server.answer(kss.METHOD_SECRET_GET, {"key": key})).get("value")
    return _unstamped(value) if value is not None and key.endswith(_CLIENT_KINDS) else value


async def _put(server, key, value):
    """Store as the engine does: it stamps a client anew, also one it has just read."""
    if key.endswith(_CLIENT_KINDS):
        value = json.dumps({**json.loads(value), "created_at": next(_STAMPS)})
    assert await server.answer(kss.METHOD_SECRET_STORE, {"key": key, "value": value}) == {}


async def _drop(server, key):
    assert await server.answer(kss.METHOD_SECRET_DELETE, {"key": key}) == {}


async def _signed_in(tmp_path, client_id, refresh, tokens_key=_TOKENS_KEY):
    """An engine that registered *client_id* and finished its sign-in."""
    engine = _server(tmp_path)
    await _put(engine, _CLIENT_OF[tokens_key], _registration(client_id))
    engine.link_shown(_link(client_id))
    await _put(engine, tokens_key, _sign_in(refresh))
    return engine


def _vault(tmp_path) -> dict[str, str]:
    """What the vault file holds, whatever a read would answer."""
    vault = kss.McpGrantStore(tmp_path)._vault
    saved = {name: vault.get(name).reveal() for name in vault.list_names()}
    return {n: _unstamped(v) if n.endswith(_CLIENT_KINDS) else v for n, v in saved.items()}


def _plant(tmp_path, **entries) -> None:
    """Write entries as an older Crew did: each on its own, a client with no tokens too."""
    vault = kss.McpGrantStore(tmp_path)._vault
    names = {"client": _CLIENT_KEY, "tokens": _TOKENS_KEY, "path_client": _PATH_CLIENT_KEY}
    for kind, value in entries.items():
        vault.set_sync(names[kind], value)


@pytest.fixture
def next_gateway():
    """Call it to act as another gateway process: its shared registrations are its own."""
    return kss._SHARED_CLIENTS.clear


@pytest.mark.asyncio
async def test_an_old_client_with_no_tokens_is_not_served_even_once(tmp_path):
    """The reported case: its server refuses its redirect address, on every retry."""
    _plant(tmp_path, client=_registration("old"))
    engine = _server(tmp_path)
    assert await _get(engine, _CLIENT_KEY) is None
    # A read never writes.
    assert _vault(tmp_path) == {_CLIENT_KEY: _registration("old")}

    await _put(engine, _CLIENT_KEY, _registration("new"))
    await _put(engine, _TOKENS_KEY, _sign_in("R1"))
    assert _vault(tmp_path) == {_CLIENT_KEY: _registration("new"), _TOKENS_KEY: _sign_in("R1")}


@pytest.mark.asyncio
@_PAIR_CASES
async def test_a_client_is_saved_only_with_its_tokens(tmp_path, next_gateway, tokens_key):
    client_key = _CLIENT_OF[tokens_key]
    engine = _server(tmp_path)
    await _put(engine, client_key, _registration("C1"))
    assert _vault(tmp_path) == {}
    assert await _get(engine, client_key) == _registration("C1")

    await _put(engine, tokens_key, _sign_in("R1"))
    assert _vault(tmp_path) == {client_key: _registration("C1"), tokens_key: _sign_in("R1")}
    next_gateway()
    assert await _get(_server(tmp_path), client_key) == _registration("C1")


@pytest.mark.asyncio
@_PAIR_CASES
@pytest.mark.parametrize("last", ["A", "B"])
async def test_two_sign_ins_at_once_each_save_their_own_client(tmp_path, tokens_key, last):
    """Both registered before either finished; the last whole pair is the one saved."""
    client_key = _CLIENT_OF[tokens_key]
    engines = {"A": _server(tmp_path), "B": _server(tmp_path)}
    for engine in engines.values():
        assert await _get(engine, client_key) is None
    for name, engine in engines.items():
        await _put(engine, client_key, _registration(name))
    for name in sorted(engines, key=lambda name: name == last):
        await _put(engines[name], tokens_key, _sign_in(f"R-{name}"))
    assert _vault(tmp_path) == {
        client_key: _registration(last),
        tokens_key: _sign_in(f"R-{last}"),
    }


@pytest.mark.asyncio
async def test_a_refresh_after_another_engines_sign_in_saves_its_own_pair(tmp_path):
    await _signed_in(tmp_path, "C1", "R1")
    engine = _server(tmp_path)
    assert await _get(engine, _TOKENS_KEY) == _sign_in("R1")
    assert await _get(engine, _CLIENT_KEY) == _registration("C1")
    await _signed_in(tmp_path, "C2", "R2")

    await _put(engine, _TOKENS_KEY, _sign_in("R3"))
    assert _vault(tmp_path) == {_CLIENT_KEY: _registration("C1"), _TOKENS_KEY: _sign_in("R3")}


@pytest.mark.asyncio
@pytest.mark.parametrize("asked", [True, False])
async def test_tokens_of_a_configured_client_id_leave_no_other_client_beside_them(
    tmp_path, next_gateway, asked
):
    """A configured ``clientId`` registers nothing and shares the entry names."""
    _plant(tmp_path, client=_registration("old"), path_client=_registration("older"))
    next_gateway()
    engine = _server(tmp_path)
    if asked:
        assert await _get(engine, _CLIENT_KEY) is None
    await _put(engine, _TOKENS_KEY, _sign_in("R1"))
    assert _vault(tmp_path) == {_TOKENS_KEY: _sign_in("R1")}


@pytest.mark.asyncio
async def test_the_other_pairs_sign_in_survives_tokens_with_no_client(tmp_path):
    await _signed_in(tmp_path, "P", "RP", _PATH_TOKENS_KEY)
    await _put(_server(tmp_path), _TOKENS_KEY, _sign_in("R1"))
    assert _vault(tmp_path) == {
        _PATH_CLIENT_KEY: _registration("P"),
        _PATH_TOKENS_KEY: _sign_in("RP"),
        _TOKENS_KEY: _sign_in("R1"),
    }


# The move: the engine writes ``client`` again as ``kiro-path-client``, then deletes it.


@pytest.mark.asyncio
async def test_a_move_cut_short_leaves_the_client_served(tmp_path, next_gateway):
    """The engine died between the write and the delete."""
    await _signed_in(tmp_path, "C1", "R1")
    engine = _server(tmp_path)
    await _put(engine, _PATH_CLIENT_KEY, await _get(engine, _CLIENT_KEY))
    next_gateway()
    later = _server(tmp_path)
    assert await _get(later, _CLIENT_KEY) == _registration("C1")
    # It moves the client again and this time finishes.
    await _put(later, _PATH_CLIENT_KEY, _registration("C1"))
    await _drop(later, _CLIENT_KEY)
    assert _vault(tmp_path) == {
        _PATH_CLIENT_KEY: _registration("C1"),
        _TOKENS_KEY: _sign_in("R1"),
    }
    assert await _get(_server(tmp_path), _PATH_CLIENT_KEY) == _registration("C1")


def _again(client_id: str) -> str:
    """A new registration the server answered with an id it gave out before."""
    return json.dumps({"client_id": client_id, "client_secret": "new"})


@_PAIR_CASES
@pytest.mark.parametrize("other_signed_in", [False, True])
@pytest.mark.asyncio
async def test_a_client_registered_again_under_its_old_id_is_shared(
    tmp_path, tokens_key, other_signed_in
):
    """The saved one has no tokens, so no read is given it: the new one must be found."""
    client_key = _CLIENT_OF[tokens_key]
    if other_signed_in:
        other_tokens = _PATH_TOKENS_KEY if tokens_key == _TOKENS_KEY else _TOKENS_KEY
        await _signed_in(tmp_path, "D", "R-D", other_tokens)
    kss.McpGrantStore(tmp_path)._vault.set_sync(client_key, _registration("C1"))
    saved = _vault(tmp_path)
    engine = _server(tmp_path)
    assert await _get(engine, client_key) is None
    await _put(engine, client_key, _again("C1"))

    assert await _get(engine, client_key) == _again("C1")
    assert await _get(_server(tmp_path), client_key) == _again("C1")
    assert _vault(tmp_path) == saved


@_PAIR_CASES
@pytest.mark.parametrize("held_from", ["read", "sign-in", "move"])
@pytest.mark.asyncio
async def test_a_client_registered_again_after_its_tokens_were_cleared_is_shared(
    tmp_path, tokens_key, held_from
):
    """The engine still holds the client of a sign-in that another engine cleared."""
    client_key = _CLIENT_OF[tokens_key]
    engine = await _signed_in(tmp_path, "C1", "R1", tokens_key)
    if held_from != "sign-in":
        engine = _server(tmp_path)
        client = await _get(engine, client_key)
    if held_from == "move":
        await _drop(engine, client_key)
        client_key = _PATH_CLIENT_KEY if client_key == _CLIENT_KEY else _CLIENT_KEY
        await _put(engine, client_key, client)
    other = _server(tmp_path)
    await _get(other, tokens_key)
    await _drop(other, tokens_key)
    await _put(engine, client_key, _again("C1"))

    assert await _get(engine, client_key) == _again("C1")
    assert await _get(_server(tmp_path), client_key) == _again("C1")


@_PAIR_CASES
@pytest.mark.asyncio
async def test_the_saved_client_registered_again_under_the_other_name_is_served(
    tmp_path, tokens_key
):
    """It goes beside the first, whose tokens are its own too."""
    other_key = _PATH_CLIENT_KEY if tokens_key == _TOKENS_KEY else _CLIENT_KEY
    await _signed_in(tmp_path, "C1", "R1", tokens_key)
    await _put(_server(tmp_path), other_key, _again("C1"))
    assert await _get(_server(tmp_path), other_key) == _again("C1")


@pytest.mark.asyncio
async def test_a_client_no_link_used_is_shared_again_under_the_other_name(tmp_path):
    """The engine still holds it under the first name; another engine's took its place there."""
    engine = _server(tmp_path)
    await _put(engine, _CLIENT_KEY, _registration("A"))
    await _put(_server(tmp_path), _CLIENT_KEY, _registration("B"))
    await _put(engine, _PATH_CLIENT_KEY, _again("A"))
    assert await _get(engine, _PATH_CLIENT_KEY) == _again("A")
    assert await _get(_server(tmp_path), _PATH_CLIENT_KEY) == _again("A")


@_PAIR_CASES
@pytest.mark.asyncio
async def test_a_client_given_up_and_registered_again_is_served(tmp_path, tokens_key):
    """The server answers the engine's new registration with the id it gave up."""
    client_key = _CLIENT_OF[tokens_key]
    await _signed_in(tmp_path, "C1", "R1", tokens_key)
    engine = _server(tmp_path)
    await _get(engine, client_key)
    await _drop(engine, client_key)
    assert await _get(engine, client_key) is None
    await _put(engine, client_key, _again("C1"))
    assert await _get(engine, client_key) == _again("C1")


@_PAIR_CASES
@pytest.mark.asyncio
async def test_a_move_leaves_tokens_saved_under_the_other_name_their_client(tmp_path, tokens_key):
    """Another engine signed in under the name this engine is moving its client to."""
    other_tokens = _PATH_TOKENS_KEY if tokens_key == _TOKENS_KEY else _TOKENS_KEY
    await _signed_in(tmp_path, "C1", "R1", tokens_key)
    engine = _server(tmp_path)
    client = await _get(engine, _CLIENT_OF[tokens_key])
    await _signed_in(tmp_path, "D", "R-D", other_tokens)
    saved = _vault(tmp_path)
    await _put(engine, _CLIENT_OF[other_tokens], client)
    await _drop(engine, _CLIENT_OF[tokens_key])
    assert _vault(tmp_path) == saved


async def _moved(tmp_path, client_id, refresh, tokens_key):
    """A sign-in whose client the engine moved to the other name; the tokens stay."""
    await _signed_in(tmp_path, client_id, refresh, tokens_key)
    source, engine = _CLIENT_OF[tokens_key], _server(tmp_path)
    target = _PATH_CLIENT_KEY if source == _CLIENT_KEY else _CLIENT_KEY
    await _put(engine, target, await _get(engine, source))
    await _drop(engine, source)


@_PAIR_CASES
@pytest.mark.parametrize("registered", [True, False])
@pytest.mark.asyncio
async def test_a_sign_in_over_a_moved_client_puts_it_back_beside_its_tokens(
    tmp_path, tokens_key, registered
):
    """Also when the second sign-in used a configured ``clientId``."""
    other_tokens = _PATH_TOKENS_KEY if tokens_key == _TOKENS_KEY else _TOKENS_KEY
    engine = _server(tmp_path)
    if registered:
        await _put(engine, _CLIENT_OF[other_tokens], _registration("B"))
        engine.link_shown(_link("B"))
    await _moved(tmp_path, "A", "R-A", tokens_key)
    await _put(engine, other_tokens, _sign_in("R-B"))

    both = {
        _CLIENT_OF[tokens_key]: _registration("A"),
        tokens_key: _sign_in("R-A"),
        other_tokens: _sign_in("R-B"),
    }
    if registered:
        both[_CLIENT_OF[other_tokens]] = _registration("B")
    assert _vault(tmp_path) == both
    assert await _get(_server(tmp_path), _CLIENT_OF[tokens_key]) == _registration("A")


@_PAIR_CASES
@pytest.mark.asyncio
async def test_a_failed_save_over_a_moved_client_changes_nothing(tmp_path, monkeypatch, tokens_key):
    """The client put back and the new pair are one write, and the engine can save again."""
    other_tokens = _PATH_TOKENS_KEY if tokens_key == _TOKENS_KEY else _TOKENS_KEY
    engine = _server(tmp_path)
    await _put(engine, _CLIENT_OF[other_tokens], _registration("B"))
    engine.link_shown(_link("B"))
    await _moved(tmp_path, "A", "R-A", tokens_key)
    saved = _vault(tmp_path)
    vault, encrypt, left = engine._store._vault, engine._store._vault._encrypt_entry, [2]

    def fail_on_the_last(name, value):
        left[0] -= 1
        if left[0] < 0:
            raise OSError("disk full")
        return encrypt(name, value)

    with monkeypatch.context() as patch:
        patch.setattr(vault, "_encrypt_entry", fail_on_the_last)
        with pytest.raises(kss.SecretStorageRefused):
            await _put(engine, other_tokens, _sign_in("R-B"))
    assert _vault(tmp_path) == saved
    assert await _get(engine, _CLIENT_OF[other_tokens]) == _registration("B")
    await _put(engine, other_tokens, _sign_in("R-B"))
    assert len(_vault(tmp_path)) == 4


def _refuse_writes(engine, monkeypatch):
    def full(_mutate):
        raise OSError("disk full")

    monkeypatch.setattr(engine._store._vault, "_write_store", full)


@_PAIR_CASES
@pytest.mark.asyncio
async def test_a_failed_client_delete_is_done_by_the_retry(tmp_path, monkeypatch, tokens_key):
    """The last step of a move: the engine must not be told of a delete that did not land."""
    source, target = _CLIENT_OF[tokens_key], _OTHER_CLIENT_OF[tokens_key]
    await _signed_in(tmp_path, "A", "R-A", tokens_key)
    engine = _server(tmp_path)
    await _put(engine, target, await _get(engine, source))
    with monkeypatch.context() as patch:
        _refuse_writes(engine, patch)
        with pytest.raises(kss.SecretStorageRefused):
            await _drop(engine, source)
    await _drop(engine, source)
    assert _vault(tmp_path) == {target: _registration("A"), tokens_key: _sign_in("R-A")}


@_PAIR_CASES
@pytest.mark.asyncio
async def test_a_failed_client_store_leaves_the_client_in_use(tmp_path, monkeypatch, tokens_key):
    """A later refresh of the saved sign-in is saved with the client that obtained it."""
    client_key = _CLIENT_OF[tokens_key]
    await _signed_in(tmp_path, "A", "R1", tokens_key)
    engine = _server(tmp_path)
    await _get(engine, client_key)
    with monkeypatch.context() as patch:
        _refuse_writes(engine, patch)
        with pytest.raises(kss.SecretStorageRefused):
            await _put(engine, client_key, _registration("B"))
    await _put(engine, tokens_key, _sign_in("R2"))
    assert _vault(tmp_path) == {client_key: _registration("A"), tokens_key: _sign_in("R2")}


@_PAIR_CASES
@pytest.mark.asyncio
async def test_two_sign_ins_of_one_client_each_keep_their_copy(tmp_path, tokens_key):
    """A second sign-in with a moved client: no delete of either copy ends a move."""
    other_tokens = _PATH_TOKENS_KEY if tokens_key == _TOKENS_KEY else _TOKENS_KEY
    await _moved(tmp_path, "A", "R1", tokens_key)
    engine = _server(tmp_path)
    await _get(engine, _CLIENT_OF[other_tokens])
    await _put(engine, other_tokens, _sign_in("R2"))
    saved = _vault(tmp_path)
    assert len(saved) == 4
    deleter = _server(tmp_path)
    await _get(deleter, _CLIENT_OF[tokens_key])
    await _drop(deleter, _CLIENT_OF[tokens_key])
    assert _vault(tmp_path) == saved


@_PAIR_CASES
@pytest.mark.asyncio
async def test_a_link_nobody_finishes_leaves_nothing_behind_its_engine(tmp_path, tokens_key):
    client_key = _CLIENT_OF[tokens_key]
    engine, holder = _server(tmp_path), _server(tmp_path)
    await _put(engine, client_key, _registration("unfinished"))
    await _get(holder, client_key)
    engine.link_shown(_link("unfinished"))
    ended = [weakref.ref(engine), weakref.ref(holder)]
    del engine, holder
    gc.collect()
    assert [ref() for ref in ended] == [None, None]
    kept = [value for value in vars(kss).values() if isinstance(value, (dict, set))]
    assert "unfinished" not in repr(kept)


@_PAIR_CASES
@pytest.mark.asyncio
async def test_a_cleared_sign_in_leaves_no_client_to_a_configured_one(tmp_path, tokens_key):
    """The other name's tokens were obtained with a configured ``clientId``."""
    other_tokens = _PATH_TOKENS_KEY if tokens_key == _TOKENS_KEY else _TOKENS_KEY
    client_key = _CLIENT_OF[tokens_key]
    await _signed_in(tmp_path, "old", "R-old", tokens_key)
    await _put(_server(tmp_path), other_tokens, _sign_in("R-configured"))
    engine = _server(tmp_path)
    assert await _get(engine, client_key) == _registration("old")
    await _get(engine, tokens_key)
    await _drop(engine, tokens_key)
    assert _vault(tmp_path) == {other_tokens: _sign_in("R-configured")}
    for reader in (engine, _server(tmp_path)):
        assert await _get(reader, client_key) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("tokens_key", [_TOKENS_KEY, _PATH_TOKENS_KEY])
async def test_clearing_absent_tokens_keeps_the_moved_client(tmp_path, tokens_key):
    """After a move the other name's tokens use the client saved under this one."""
    other_tokens = _PATH_TOKENS_KEY if tokens_key == _TOKENS_KEY else _TOKENS_KEY
    client_key = _CLIENT_OF[tokens_key]
    await _signed_in(tmp_path, "X", "R-X", other_tokens)
    mover = _server(tmp_path)
    moved = await _get(mover, _CLIENT_OF[other_tokens])
    await _put(mover, client_key, moved)
    await _drop(mover, _CLIENT_OF[other_tokens])
    before = _vault(tmp_path)
    assert set(before) == {other_tokens, client_key}
    await _drop(_server(tmp_path), tokens_key)
    assert _vault(tmp_path) == before


_ALL_KEYS = (_CLIENT_KEY, _TOKENS_KEY, _PATH_CLIENT_KEY, _PATH_TOKENS_KEY)


@pytest.mark.asyncio
@pytest.mark.parametrize("tokens_key", [_TOKENS_KEY, _PATH_TOKENS_KEY])
async def test_a_kept_apart_sign_in_is_saved_as_a_pair(tmp_path, tokens_key):
    """A client held under the other name lands beside its tokens, not beside old ones."""
    other_tokens = _PATH_TOKENS_KEY if tokens_key == _TOKENS_KEY else _TOKENS_KEY
    await _signed_in(tmp_path, "old", "R-old", other_tokens)
    engine = _server(tmp_path)
    engine.keep_apart(_ALL_KEYS)
    await _put(engine, _CLIENT_OF[other_tokens], _registration("new"))
    await _put(engine, tokens_key, _sign_in("R-new"))
    pairs = {
        _CLIENT_OF[other_tokens]: _registration("old"),
        other_tokens: _sign_in("R-old"),
        _CLIENT_OF[tokens_key]: _registration("new"),
        tokens_key: _sign_in("R-new"),
    }
    assert _vault(tmp_path) == pairs
    # A later refresh by this engine keeps the pair.
    await _put(engine, tokens_key, _sign_in("R-new-2"))
    assert _vault(tmp_path) == {**pairs, tokens_key: _sign_in("R-new-2")}


@pytest.mark.asyncio
@pytest.mark.parametrize("tokens_key", [_TOKENS_KEY, _PATH_TOKENS_KEY])
async def test_a_kept_apart_configured_sign_in_leaves_no_old_client(tmp_path, tokens_key):
    await _signed_in(tmp_path, "old", "R-old", tokens_key)
    engine = _server(tmp_path)
    await _get(engine, _CLIENT_OF[tokens_key])
    engine.keep_apart(_ALL_KEYS)
    await _put(engine, tokens_key, _sign_in("R-new"))
    assert _vault(tmp_path) == {tokens_key: _sign_in("R-new")}
    # Nor does its next refresh bring back the one it read before.
    await _put(engine, tokens_key, _sign_in("R-new-2"))
    assert _vault(tmp_path) == {tokens_key: _sign_in("R-new-2")}


@pytest.mark.asyncio
@pytest.mark.parametrize("tokens_key", [_TOKENS_KEY, _PATH_TOKENS_KEY])
async def test_an_engine_kept_for_its_refresh_leaves_a_new_pair_alone(tmp_path, tokens_key):
    client_key = _CLIENT_OF[tokens_key]
    await _signed_in(tmp_path, "old", "R-old", tokens_key)
    kept = _server(tmp_path)
    await _get(kept, client_key)
    await _get(kept, tokens_key)
    kept.write_over_seen_only()
    await _put(kept, tokens_key, _sign_in("R-old-2"))
    assert _vault(tmp_path)[tokens_key] == _sign_in("R-old-2")
    await _signed_in(tmp_path, "new", "R-new", tokens_key)
    new = {client_key: _registration("new"), tokens_key: _sign_in("R-new")}
    assert _vault(tmp_path) == new
    assert await _get(kept, client_key) is None
    await _put(kept, client_key, _registration("old"))
    await _put(kept, tokens_key, _sign_in("R-old-3"))
    await _drop(kept, tokens_key)
    await _drop(kept, client_key)
    assert _vault(tmp_path) == new


@pytest.mark.asyncio
@pytest.mark.parametrize("tokens_key", [_TOKENS_KEY, _PATH_TOKENS_KEY])
async def test_an_engine_kept_for_its_refresh_clears_nothing_it_never_read(tmp_path, tokens_key):
    await _signed_in(tmp_path, "new", "R-new", tokens_key)
    saved = _vault(tmp_path)
    kept = _server(tmp_path)
    kept.write_over_seen_only()
    for key in _ALL_KEYS:
        await _drop(kept, key)
    assert _vault(tmp_path) == saved


@pytest.mark.asyncio
@pytest.mark.parametrize("tokens_key", [_TOKENS_KEY, _PATH_TOKENS_KEY])
async def test_a_kept_apart_reset_ends_an_earlier_link(tmp_path, tokens_key):
    """Released, the engine is given the saved sign-in's client, not its old link's."""
    client_key = _CLIENT_OF[tokens_key]
    engine = _server(tmp_path)
    await _put(engine, client_key, _registration("abandoned"))
    engine.link_shown(_link("abandoned"))
    await _signed_in(tmp_path, "other-chat", "R1", tokens_key)
    hold = engine.keep_apart(_ALL_KEYS)
    for key in _ALL_KEYS:
        await _drop(engine, key)
    await _put(engine, client_key, _registration("unfinished"))
    engine.release_apart(hold)
    assert await _get(engine, client_key) == _registration("other-chat")
    assert await _get(engine, tokens_key) == _sign_in("R1")


@pytest.mark.asyncio
async def test_a_client_dropped_during_a_kept_apart_write_stays_beside_its_tokens(tmp_path):
    """A newer attempt's reset clears the held client while the tokens are saved."""
    store = kss.McpGrantStore(tmp_path)
    together, engine = store.store_together, kss.SecretStorageServer(store)
    writes: list[set[str]] = []

    async def write(values, again):
        revisions = await together(values, again)
        writes.append(set(values))
        if len(writes) == 1:
            engine._memory.pop(_CLIENT_KEY)
            engine._memory[_TOKENS_KEY] = _sign_in("R2")
        return revisions

    store.store_together = write
    engine.keep_apart(_ALL_KEYS)
    await _put(engine, _CLIENT_KEY, _registration("new"))
    await _put(engine, _TOKENS_KEY, _sign_in("R1"))
    assert writes == [{_CLIENT_KEY, _TOKENS_KEY}] * 2
    assert _vault(tmp_path) == {_CLIENT_KEY: _registration("new"), _TOKENS_KEY: _sign_in("R2")}


@_PAIR_CASES
@pytest.mark.parametrize("cleared", [False, True], ids=["refreshed", "cleared"])
@pytest.mark.asyncio
async def test_a_second_kept_apart_write_leaves_a_newer_sign_in(tmp_path, tokens_key, cleared):
    """Another engine refreshes or clears the new tokens before the client is written again."""
    client_key = _CLIENT_OF[tokens_key]
    store, other = kss.McpGrantStore(tmp_path), _server(tmp_path)
    together, engine = store.store_together, kss.SecretStorageServer(store)
    writes: list[set[str]] = []

    async def write(values, again):
        revisions = await together(values, again)
        writes.append(set(values))
        if len(writes) == 1:
            engine._memory[client_key] = _registration("later")
            assert await _get(other, client_key) == _registration("new")
            assert await _get(other, tokens_key) == _sign_in("R1")
            await (_drop(other, tokens_key) if cleared else _put(other, tokens_key, _sign_in("R2")))
        return revisions

    store.store_together = write
    engine.keep_apart(_ALL_KEYS)
    await _put(engine, client_key, _registration("new"))
    await _put(engine, tokens_key, _sign_in("R1"))
    assert writes == [{client_key, tokens_key}] * 2
    tokens = {} if cleared else {tokens_key: _sign_in("R2")}
    assert _vault(tmp_path) == {client_key: _registration("new"), **tokens}
    # The engine goes on with the client of the saved sign-in, not the later one.
    assert _unstamped(engine._held[client_key]) == _registration("new")
    if not cleared:
        assert await _get(engine, tokens_key) == _sign_in("R2")
        assert await _get(engine, client_key) == _registration("new")


@pytest.mark.asyncio
async def test_a_client_no_tokens_use_is_not_put_back(tmp_path):
    _plant(tmp_path, client=_registration("old"))
    engine = _server(tmp_path)
    await _put(engine, _CLIENT_KEY, _registration("B"))
    await _put(engine, _TOKENS_KEY, _sign_in("R-B"))
    assert set(_vault(tmp_path)) == {_CLIENT_KEY, _TOKENS_KEY}


@_PAIR_CASES
@pytest.mark.asyncio
async def test_a_replacement_of_a_given_up_client_is_served(tmp_path, tokens_key):
    """Another engine registered, got the old id with a new secret, and signed in."""
    client_key = _CLIENT_OF[tokens_key]
    await _signed_in(tmp_path, "C1", "R1", tokens_key)
    engine, other = _server(tmp_path), _server(tmp_path)
    await _get(engine, client_key)
    await _drop(engine, client_key)
    await _put(other, client_key, _again("C1"))
    other.link_shown(_link("C1"))
    await _put(other, tokens_key, _sign_in("R2"))

    assert await _get(engine, tokens_key) == _sign_in("R2")
    assert await _get(engine, client_key) == _again("C1")


@_PAIR_CASES
@pytest.mark.asyncio
async def test_a_second_link_does_not_make_the_first_ones_client_shareable(tmp_path, tokens_key):
    client_key = _CLIENT_OF[tokens_key]
    engine, holder = _server(tmp_path), _server(tmp_path)
    await _put(engine, client_key, _registration("A"))
    assert await _get(holder, client_key) == _registration("A")
    for client_id in ("A", "B"):
        await _put(engine, client_key, _registration(client_id))
        engine.link_shown(_link(client_id))
    await _put(holder, client_key, _registration("A"))
    assert await _get(_server(tmp_path), client_key) is None

    # The old id with a new secret is a new registration, so it is shared.
    await _put(holder, client_key, _again("A"))
    assert await _get(_server(tmp_path), client_key) == _again("A")


@_PAIR_CASES
@pytest.mark.asyncio
async def test_a_link_ends_the_sharing_under_both_names_for_that_very_client(tmp_path, tokens_key):
    client_key, other_key = _CLIENT_OF[tokens_key], _OTHER_CLIENT_OF[tokens_key]
    engine, holder, same_id = _server(tmp_path), _server(tmp_path), _server(tmp_path)
    await _put(same_id, client_key, _again("A"))
    await _put(holder, other_key, _registration("A"))
    await _put(engine, client_key, _registration("A"))
    engine.link_shown(_link("A"))
    assert await _get(_server(tmp_path), other_key) is None
    await _put(holder, other_key, _registration("A"))
    assert await _get(_server(tmp_path), other_key) is None

    # The link used another registration of that id than this engine holds.
    await _put(same_id, client_key, _again("A"))
    assert await _get(_server(tmp_path), client_key) == _again("A")


@pytest.mark.asyncio
async def test_a_moved_client_can_move_back(tmp_path):
    """Its tokens never moved, so it goes back beside them."""
    await _signed_in(tmp_path, "C1", "R1")
    for source, target in ((_CLIENT_KEY, _PATH_CLIENT_KEY), (_PATH_CLIENT_KEY, _CLIENT_KEY)):
        engine = _server(tmp_path)
        await _put(engine, target, await _get(engine, source))
        await _drop(engine, source)
        assert _vault(tmp_path) == {target: _registration("C1"), _TOKENS_KEY: _sign_in("R1")}
        assert await _get(_server(tmp_path), target) == _registration("C1")


@pytest.mark.asyncio
async def test_a_new_registration_under_the_other_name_is_not_a_move(tmp_path):
    """Its delete of ``client`` must not take the client the saved tokens need."""
    await _signed_in(tmp_path, "C1", "R1")
    saved = _vault(tmp_path)
    engine = _server(tmp_path)
    await _get(engine, _CLIENT_KEY)
    await _put(engine, _PATH_CLIENT_KEY, _registration("C2"))
    await _drop(engine, _CLIENT_KEY)
    assert _vault(tmp_path) == saved


# Deleting tokens.


@pytest.mark.asyncio
async def test_a_clear_after_a_refresh_with_another_client_is_skipped(tmp_path, caplog):
    """The refresh failed for the client this engine used, not for the saved tokens."""
    caplog.set_level(logging.INFO, logger=kss.logger.name)
    await _signed_in(tmp_path, "C1", "R1")
    engine = _server(tmp_path)
    await _get(engine, _CLIENT_KEY)
    await _signed_in(tmp_path, "C2", "R2")
    saved = _vault(tmp_path)
    assert await _get(engine, _TOKENS_KEY) == _sign_in("R2")
    # Also when the engine drops its client first.
    await _drop(engine, _CLIENT_KEY)
    await _drop(engine, _TOKENS_KEY)
    assert _vault(tmp_path) == saved
    assert (
        f"MCP sign-in for server {_HASH[:12]}: clear skipped: the saved sign-in was made with"
        " another client registration than the one this engine used" in caplog.messages
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("client", ["not read", "read", "read and stored again"])
async def test_dead_tokens_are_cleared_by_the_engine_that_read_them(tmp_path, caplog, client):
    """An engine reads the tokens before the client, so it may hold no client yet.

    Before a refresh it stores the client it read once more, with a new stamp.
    """
    caplog.set_level(logging.INFO, logger=kss.logger.name)
    await _signed_in(tmp_path, "C1", "R1")
    engine = _server(tmp_path)
    await _get(engine, _TOKENS_KEY)
    if client != "not read":
        saved = await _get(engine, _CLIENT_KEY)
        if client != "read":
            await _put(engine, _CLIENT_KEY, saved)
    await _drop(engine, _TOKENS_KEY)
    assert _TOKENS_KEY not in _vault(tmp_path)
    assert (
        f"MCP sign-in for server {_HASH[:12]}: cleared: it was the entry this engine last read"
        " or saved" in caplog.messages
    )
    # The client left behind is nobody's.
    assert await _get(_server(tmp_path), _CLIENT_KEY) is None


@pytest.mark.asyncio
@_PAIR_CASES
async def test_storing_the_saved_client_again_writes_nothing(tmp_path, tokens_key):
    """Its new stamp is no change, and a new revision would fail other engines' deletes."""
    client_key = _CLIENT_OF[tokens_key]
    await _signed_in(tmp_path, "C1", "R1", tokens_key)
    store, engine = kss.McpGrantStore(tmp_path), _server(tmp_path)
    saved = store.get(client_key)
    await _put(engine, client_key, await _get(engine, client_key))
    assert store.get(client_key) == saved
    # The engine's own delete still finds the entry it read.
    await _drop(engine, tokens_key)
    await _drop(engine, client_key)
    assert _vault(tmp_path) == {}


@pytest.mark.asyncio
async def test_a_client_is_given_up_on_the_loop_and_not_by_a_failed_delete(tmp_path, monkeypatch):
    """The delete is decided on a worker thread while the loop may read the same record."""
    await _signed_in(tmp_path, "C1", "R1")
    engine = _server(tmp_path)
    await _get(engine, _CLIENT_KEY)
    change = engine._store._change_sync

    def change_then_fail(decide):
        change(decide)
        assert engine._given_up == set()
        raise OSError("disk full")

    with monkeypatch.context() as m:
        m.setattr(engine._store, "_change_sync", change_then_fail)
        with pytest.raises(kss.SecretStorageRefused):
            await _drop(engine, _CLIENT_KEY)
    assert await _get(engine, _CLIENT_KEY) == _registration("C1")
    await _drop(engine, _CLIENT_KEY)
    assert await _get(engine, _CLIENT_KEY) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("stored", ["before", "after"])
async def test_a_client_given_up_stays_given_up_when_another_engine_stores_it_again(
    tmp_path, stored
):
    await _signed_in(tmp_path, "C1", "R1")
    engine, other = _server(tmp_path), _server(tmp_path)
    await _get(engine, _CLIENT_KEY)
    if stored == "after":
        await _drop(engine, _CLIENT_KEY)
    await _put(other, _CLIENT_KEY, await _get(other, _CLIENT_KEY))
    if stored == "before":
        await _drop(engine, _CLIENT_KEY)
    assert await _get(engine, _CLIENT_KEY) is None
    assert await _get(_server(tmp_path), _CLIENT_KEY) == _registration("C1")


@pytest.mark.asyncio
async def test_dead_tokens_with_no_client_are_cleared(tmp_path):
    _plant(tmp_path, tokens=_sign_in("R1"))
    engine = _server(tmp_path)
    await _get(engine, _TOKENS_KEY)
    await _put(engine, _CLIENT_KEY, _registration("C9"))
    await _drop(engine, _TOKENS_KEY)
    assert _vault(tmp_path) == {}


@pytest.mark.asyncio
async def test_a_refresh_by_another_engine_keeps_the_client_comparable(tmp_path):
    """Each refresh rewrites the client entry, so its revision says nothing."""
    first = await _signed_in(tmp_path, "C1", "R1")
    engine = _server(tmp_path)
    await _get(engine, _CLIENT_KEY)
    await _put(first, _TOKENS_KEY, _sign_in("R2"))
    await _get(engine, _TOKENS_KEY)
    await _drop(engine, _TOKENS_KEY)
    assert _TOKENS_KEY not in _vault(tmp_path)


# Deleting a client.


@pytest.mark.asyncio
@pytest.mark.parametrize("read_first", [True, False])
async def test_a_client_delete_cannot_strand_saved_tokens(tmp_path, read_first):
    await _signed_in(tmp_path, "C1", "R1")
    saved = _vault(tmp_path)
    engine = _server(tmp_path)
    if read_first:
        await _get(engine, _CLIENT_KEY)
    await _drop(engine, _CLIENT_KEY)
    assert _vault(tmp_path) == saved
    # The engine that gave it up is not handed it again: it registers and heals the pair.
    assert await _get(engine, _CLIENT_KEY) is None
    await _put(engine, _CLIENT_KEY, _registration("C2"))
    await _put(engine, _TOKENS_KEY, _sign_in("R2"))
    assert _vault(tmp_path) == {_CLIENT_KEY: _registration("C2"), _TOKENS_KEY: _sign_in("R2")}


@pytest.mark.asyncio
@pytest.mark.parametrize("order", [(_CLIENT_KEY, _TOKENS_KEY), (_TOKENS_KEY, _CLIENT_KEY)])
async def test_a_reset_of_both_makes_the_next_engine_register(tmp_path, order):
    await _signed_in(tmp_path, "C1", "R1")
    engine = _server(tmp_path)
    for key in order:
        await _drop(engine, key)
    assert _TOKENS_KEY not in _vault(tmp_path)
    for server in (engine, _server(tmp_path)):
        assert await _get(server, _CLIENT_KEY) is None


# Sharing a registration no sign-in has used yet.


def _link(client_id: str) -> str:
    return f"https://auth.example.com/authorize?response_type=code&client_id={client_id}&state=s"


@pytest.mark.asyncio
async def test_ten_session_starts_register_once(tmp_path, next_gateway):
    """The engine's recorded order on a server nobody is signed in to; no person takes part."""
    registered = []
    for _ in range(10):
        engine = _server(tmp_path)
        assert await _get(engine, _TOKENS_KEY) is None
        if await _get(engine, _CLIENT_KEY) is None:
            registered.append(_registration(f"C{len(registered)}"))
            await _put(engine, _CLIENT_KEY, registered[-1])
        assert await _get(engine, _TOKENS_KEY) is None
        await _put(engine, _VERIFIER_KEY, "v")
    assert len(registered) == 1
    assert _vault(tmp_path) == {}
    # Another gateway on the same data home never sees it.
    next_gateway()
    assert await _get(_server(tmp_path), _CLIENT_KEY) is None


@pytest.mark.asyncio
async def test_a_registration_shown_in_a_link_is_not_handed_on(tmp_path):
    first, second = _server(tmp_path), _server(tmp_path)
    await _put(first, _CLIENT_KEY, _registration("C1"))
    assert await _get(second, _CLIENT_KEY) == _registration("C1")

    second.link_shown(_link("other"))
    assert await _get(_server(tmp_path), _CLIENT_KEY) == _registration("C1")
    second.link_shown(_link("C1"))
    # Not to a new engine, nor to the open one that made it: each registers anew.
    for engine in (_server(tmp_path), first):
        assert await _get(engine, _CLIENT_KEY) is None
    # The sign-in under way still has it, for its code and for the save, and
    # storing it again under the other name does not share it again.
    await _put(second, _PATH_CLIENT_KEY, _registration("C1"))
    assert await _get(_server(tmp_path), _PATH_CLIENT_KEY) is None
    assert await _get(second, _CLIENT_KEY) == _registration("C1")
    await _put(second, _TOKENS_KEY, _sign_in("R1"))
    assert _vault(tmp_path) == {_CLIENT_KEY: _registration("C1"), _TOKENS_KEY: _sign_in("R1")}


@pytest.mark.asyncio
async def test_a_link_shown_while_its_client_is_being_stored_is_not_handed_on(
    tmp_path, monkeypatch
):
    engine = _server(tmp_path)
    change = engine._store.change

    async def change_then_link(decide):
        revisions = await change(decide)
        engine.link_shown(_link("C1"))
        return revisions

    monkeypatch.setattr(engine._store, "change", change_then_link)
    await _put(engine, _CLIENT_KEY, _registration("C1"))
    assert await _get(_server(tmp_path), _CLIENT_KEY) is None
    assert await _get(engine, _CLIENT_KEY) == _registration("C1")


@pytest.mark.asyncio
@_PAIR_CASES
@pytest.mark.parametrize("restored", [False, True])
async def test_a_code_is_swapped_by_the_client_of_its_own_link(tmp_path, tokens_key, restored):
    """Another engine signs in between this engine's link and its callback."""
    client_key = _CLIENT_OF[tokens_key]
    engine = _server(tmp_path)
    await _put(engine, client_key, _registration("A"))
    engine.link_shown(_link("A"))
    await _signed_in(tmp_path, "B", "R-B", tokens_key)
    if restored:
        await _put(engine, client_key, _registration("A", "again"))

    assert json.loads(await _get(engine, client_key))["client_id"] == "A"
    await _put(engine, tokens_key, _sign_in("R-A"))
    saved = _vault(tmp_path)
    assert json.loads(saved[client_key])["client_id"] == "A"
    assert saved[tokens_key] == _sign_in("R-A")


@pytest.mark.asyncio
@_PAIR_CASES
@pytest.mark.parametrize("drops_client", [False, True])
async def test_an_abandoned_link_gives_way_to_the_saved_sign_in(tmp_path, tokens_key, drops_client):
    """Once it is served another engine's tokens, an engine is served their client."""
    client_key = _CLIENT_OF[tokens_key]
    engine = _server(tmp_path)
    await _put(engine, client_key, _registration("A"))
    engine.link_shown(_link("A"))
    await _signed_in(tmp_path, "B", "R-B", tokens_key)
    if drops_client:
        assert await _get(engine, client_key) == _registration("A")
        await _drop(engine, client_key)

    assert await _get(engine, tokens_key) == _sign_in("R-B")
    assert await _get(engine, client_key) == _registration("B")
    await _put(engine, tokens_key, _sign_in("R-B2"))
    assert _vault(tmp_path) == {client_key: _registration("B"), tokens_key: _sign_in("R-B2")}


@pytest.mark.asyncio
async def test_a_moved_sign_in_ends_the_link_under_the_other_name(tmp_path):
    engine = _server(tmp_path)
    await _put(engine, _PATH_CLIENT_KEY, _registration("A"))
    engine.link_shown(_link("A"))
    await _signed_in(tmp_path, "B", "R-B")
    other = _server(tmp_path)
    await _put(other, _PATH_CLIENT_KEY, await _get(other, _CLIENT_KEY))
    await _drop(other, _CLIENT_KEY)

    assert await _get(engine, _TOKENS_KEY) == _sign_in("R-B")
    assert await _get(engine, _PATH_CLIENT_KEY) == _registration("B")


@pytest.mark.asyncio
async def test_a_deleted_client_is_not_served_for_its_link(tmp_path):
    engine = _server(tmp_path)
    await _put(engine, _CLIENT_KEY, _registration("A"))
    engine.link_shown(_link("A"))
    await _drop(engine, _CLIENT_KEY)
    assert await _get(engine, _CLIENT_KEY) is None


@pytest.mark.asyncio
async def test_a_client_another_engines_link_used_is_not_shared_again(tmp_path):
    """Its maker stores it once more after the other engine showed a link with it."""
    maker, other = _server(tmp_path), _server(tmp_path)
    await _put(maker, _CLIENT_KEY, _registration("A"))
    await _get(other, _CLIENT_KEY)
    other.link_shown(_link("A"))
    await _put(maker, _CLIENT_KEY, _registration("A"))
    for engine in (_server(tmp_path), maker):
        assert await _get(engine, _CLIENT_KEY) is None

    # The engine found none, so what it stores now is a registration of its own.
    await _put(maker, _CLIENT_KEY, _again("A"))
    assert await _get(_server(tmp_path), _CLIENT_KEY) == _again("A")


@pytest.mark.asyncio
async def test_a_new_registration_replaces_the_one_of_an_earlier_link(tmp_path):
    engine = _server(tmp_path)
    await _put(engine, _CLIENT_KEY, _registration("A"))
    engine.link_shown(_link("A"))
    await _put(engine, _CLIENT_KEY, _registration("A2"))
    for server in (engine, _server(tmp_path)):
        assert await _get(server, _CLIENT_KEY) == _registration("A2")


_OTHER_CLIENT_KEY = f"kiro.mcp.{'12' * 32}.client"
_OTHER_TOKENS_KEY = f"kiro.mcp.{'12' * 32}.tokens"


@pytest.mark.asyncio
async def test_giving_up_a_client_leaves_another_servers_client_of_the_same_id(tmp_path):
    first = await _signed_in(tmp_path, "same", "R1")
    await _put(first, _OTHER_CLIENT_KEY, _registration("same", "other"))
    await _put(first, _OTHER_TOKENS_KEY, _sign_in("R2"))
    engine = _server(tmp_path)
    await _drop(engine, _CLIENT_KEY)
    assert await _get(engine, _CLIENT_KEY) is None
    assert await _get(engine, _OTHER_CLIENT_KEY) == _registration("same", "other")


@pytest.mark.asyncio
async def test_a_link_leaves_another_servers_client_of_the_same_id_shared(tmp_path):
    engine, other = _server(tmp_path), _server(tmp_path)
    await _put(engine, _CLIENT_KEY, _registration("same"))
    await _put(other, _OTHER_CLIENT_KEY, _registration("same", "other"))
    engine.link_shown(_link("same"))
    assert await _get(_server(tmp_path), _CLIENT_KEY) is None
    assert await _get(_server(tmp_path), _OTHER_CLIENT_KEY) == _registration("same", "other")


@pytest.mark.asyncio
@pytest.mark.parametrize("read_first", [True, False])
async def test_a_client_that_does_not_open_is_replaced(tmp_path, read_first):
    await _signed_in(tmp_path, "C1", "R1")
    vault = kss.McpGrantStore(tmp_path)._vault
    broken = {"nonce": "00" * 12, "ct": "00" * 32}
    vault._write_store(lambda entries: {**entries, _CLIENT_KEY: broken})
    engine = _server(tmp_path)
    if read_first:
        assert await _get(engine, _CLIENT_KEY) is None
    else:
        await _drop(engine, _CLIENT_KEY)
        assert _vault(tmp_path) == {_TOKENS_KEY: _sign_in("R1")}
    await _put(engine, _CLIENT_KEY, _registration("C2"))
    await _put(engine, _TOKENS_KEY, _sign_in("R2"))
    assert _vault(tmp_path) == {_CLIENT_KEY: _registration("C2"), _TOKENS_KEY: _sign_in("R2")}


@pytest.mark.asyncio
async def test_a_registration_an_engine_gave_up_is_not_shared(tmp_path):
    first, second = _server(tmp_path), _server(tmp_path)
    await _put(first, _CLIENT_KEY, _registration("C1"))
    await _get(second, _CLIENT_KEY)
    await _drop(second, _CLIENT_KEY)
    assert await _get(_server(tmp_path), _CLIENT_KEY) is None


@pytest.mark.asyncio
async def test_a_finished_sign_in_ends_the_sharing(tmp_path):
    engine = _server(tmp_path)
    await _put(engine, _CLIENT_KEY, _registration("C1"))
    engine.link_shown(_link("C1"))
    await _put(_server(tmp_path), _CLIENT_KEY, _registration("C2"))
    await _put(engine, _TOKENS_KEY, _sign_in("R1"))
    await _drop(engine, _TOKENS_KEY)
    assert await _get(_server(tmp_path), _CLIENT_KEY) is None


@pytest.mark.asyncio
async def test_a_registration_reaches_no_other_server_or_data_home(tmp_path):
    await _put(_server(tmp_path / "one"), _CLIENT_KEY, _registration("C1"))
    assert await _get(_server(tmp_path / "two"), _CLIENT_KEY) is None
    engine = _server(tmp_path / "one")
    other = f"kiro.mcp.{'12' * 32}."
    assert await _get(engine, other + "client") is None
    assert await _get(engine, _PATH_CLIENT_KEY) is None
    # Nor does it join the other server's tokens, or end with its sign-in.
    await _put(engine, other + "tokens", _sign_in("R1"))
    assert _vault(tmp_path / "one") == {other + "tokens": _sign_in("R1")}
    assert await _get(engine, _CLIENT_KEY) == _registration("C1")


@pytest.mark.asyncio
async def test_a_second_gateway_on_one_data_home_keeps_whole_pairs(tmp_path, monkeypatch):
    """Two gateways share only the vault file."""
    ours, theirs = _server(tmp_path), _server(tmp_path)
    await _put(ours, _CLIENT_KEY, _registration("ours"))
    with monkeypatch.context() as other:
        other.setattr(kss, "_SHARED_CLIENTS", {})
        assert await _get(theirs, _CLIENT_KEY) is None
        await _put(theirs, _CLIENT_KEY, _registration("theirs"))
        await _put(theirs, _TOKENS_KEY, _sign_in("R-theirs"))
    await _put(ours, _TOKENS_KEY, _sign_in("R-ours"))
    assert _vault(tmp_path) == {
        _CLIENT_KEY: _registration("ours"),
        _TOKENS_KEY: _sign_in("R-ours"),
    }


@pytest.fixture
def audited(monkeypatch) -> list[str]:
    """The entry names the secret-read audit is told of, in order."""
    names: list[str] = []
    monkeypatch.setattr("kiro_crew.secrets.vault._note_reads", names.extend)
    return names


@pytest.mark.asyncio
async def test_a_client_that_is_read_but_not_served_is_audited(tmp_path, audited):
    """Both registrations are opened to compare them, so both reads are on record."""
    await _signed_in(tmp_path, "C2", "r2", _PATH_TOKENS_KEY)
    _plant(tmp_path, client=_registration("C1"))
    engine = _server(tmp_path)
    audited.clear()
    assert await _get(engine, _CLIENT_KEY) is None
    assert sorted(audited) == [_CLIENT_KEY, _PATH_CLIENT_KEY]


@pytest.mark.asyncio
async def test_a_client_opened_twice_for_one_read_is_audited_once(tmp_path, audited):
    """It is opened to compare it and again to serve it: one read, one record."""
    await _signed_in(tmp_path, "C1", "r1", _PATH_TOKENS_KEY)
    _plant(tmp_path, client=_registration("C1"))
    engine = _server(tmp_path)
    audited.clear()
    assert await _get(engine, _CLIENT_KEY) == _registration("C1")
    assert sorted(audited) == [_CLIENT_KEY, _PATH_CLIENT_KEY]


@pytest.mark.asyncio
async def test_a_client_read_for_a_write_that_fails_is_audited(tmp_path, audited, monkeypatch):
    await _signed_in(tmp_path, "C1", "r1")
    store = kss.McpGrantStore(tmp_path)
    write = store._vault._write_store

    def _fails_at_the_file(mutate):
        def _then_fail(entries):
            mutate(entries)
            raise OSError("disk full")

        write(_then_fail)

    monkeypatch.setattr(store._vault, "_write_store", _fails_at_the_file)
    audited.clear()
    with pytest.raises(OSError, match="disk full"):
        await store.change(lambda saved: {_CLIENT_KEY: saved.client(_CLIENT_KEY)})
    assert audited == [_CLIENT_KEY]
