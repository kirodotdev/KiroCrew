"""Every way renewing a Crew-held sign-in can end, and that it ends without its caller.

Two promises are pinned. Once a renewal runs, it holds the lock and reaches the vault
write whoever leaves. And only a grant known to be absent or refused reads as
``needs_auth``: an outage or an unreadable vault says nothing about the grant.
"""

from __future__ import annotations

import asyncio
import json
import threading
import types
from typing import Any

import pytest

from kiro_crew import pre_exec_stops
from kiro_crew.apps import connection_calls as calls
from kiro_crew.connections import crew_oauth, crew_oauth_dcr, renewal_tasks
from kiro_crew.connections.crew_oauth import CrewOAuthError, Tokens, TokenStore
from kiro_crew.dashboard import connect_card_raise
from kiro_crew.secrets import SecretVault
from kiro_crew.testing.wait import async_wait_until, await_until, finished

SLUG = "github"
RENEWED = {"access_token": "a2", "refresh_token": "r2", "expires_in": 3600}


class Endpoint:
    """A token endpoint that answers when told to."""

    def __init__(self) -> None:
        self.asked = asyncio.Event()
        self.answer = asyncio.Event()
        self.sent: list[str] = []
        self.doc: dict[str, Any] = dict(RENEWED)
        self.error: Exception | None = None

    async def post(self, _slug: str, form: dict[str, str]) -> dict[str, Any]:
        self.sent.append(form["refresh_token"])
        self.asked.set()
        await self.answer.wait()
        if self.error is not None:
            raise self.error
        return self.doc


@pytest.fixture
def store(tmp_path, monkeypatch) -> TokenStore:
    held = TokenStore(SecretVault(tmp_path))
    held.replace(SLUG, Tokens("a1", "r1", 1.0, ""))
    monkeypatch.setattr(crew_oauth, "TokenStore", lambda *_a: held)
    monkeypatch.setattr(crew_oauth, "_refresh_locks", {})
    monkeypatch.setattr(renewal_tasks, "_running", set())
    monkeypatch.setattr(connect_card_raise, "_dead", {})
    client = types.SimpleNamespace(client_id="id", client_secret="sec")
    monkeypatch.setattr(crew_oauth, "_client", lambda _slug: client)
    return held


@pytest.fixture
def endpoint(monkeypatch) -> Endpoint:
    made = Endpoint()
    monkeypatch.setattr(crew_oauth, "_post_token", made.post)
    return made


async def _leave(task: asyncio.Task[Any]) -> None:
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


def _access(store: TokenStore) -> str | None:
    held = store.read(SLUG)
    return held[0].access if held else None


# --- the caller leaves -------------------------------------------------------


@pytest.mark.asyncio
async def test_a_caller_leaving_during_the_request_does_not_lose_the_new_pair(store, endpoint):
    caller = asyncio.create_task(crew_oauth.access_grant(SLUG))
    await await_until(endpoint.asked)
    await _leave(caller)
    assert crew_oauth._refresh_locks[SLUG].locked(), "the renewal still holds the lock"
    second = asyncio.create_task(crew_oauth.access_grant(SLUG))
    endpoint.answer.set()
    assert (await second)[0] == "a2"
    await renewal_tasks.drain_renewals()
    assert _access(store) == "a2"
    assert endpoint.sent == ["r1"], "the single-use token is spent once"
    assert not crew_oauth._refresh_locks[SLUG].locked()


@pytest.mark.asyncio
async def test_a_caller_leaving_during_the_vault_write_keeps_the_lock_until_it_lands(
    store, endpoint, monkeypatch
):
    loop = asyncio.get_running_loop()
    writing, write = asyncio.Event(), threading.Event()
    commit = store.commit

    def _slow(slug: str, tokens: Tokens, expected: str | None) -> str | None:
        if tokens.access == "a2":
            loop.call_soon_threadsafe(writing.set)
            assert write.wait(30), "the test never let the write go"
        return commit(slug, tokens, expected)

    monkeypatch.setattr(store, "commit", _slow)
    endpoint.answer.set()
    caller = asyncio.create_task(crew_oauth.access_grant(SLUG))
    try:
        await await_until(writing)
        await _leave(caller)
        assert crew_oauth._refresh_locks[SLUG].locked()
    finally:
        write.set()
    await renewal_tasks.drain_renewals()
    assert _access(store) == "a2"
    assert not crew_oauth._refresh_locks[SLUG].locked()


@pytest.mark.asyncio
async def test_a_caller_leaving_the_queue_starts_no_renewal(store, endpoint):
    first = asyncio.create_task(crew_oauth.access_grant(SLUG))
    await await_until(endpoint.asked)
    queued = asyncio.create_task(crew_oauth.access_grant(SLUG))
    lock = crew_oauth._refresh_locks[SLUG]
    await async_wait_until(lambda: len(getattr(lock, "_waiters", None) or ()) == 1)
    await _leave(queued)
    endpoint.error = CrewOAuthError("token_unreachable")
    endpoint.answer.set()
    with pytest.raises(CrewOAuthError):
        await first
    await renewal_tasks.drain_renewals()
    assert endpoint.sent == ["r1"]


@pytest.mark.asyncio
async def test_a_refusal_marks_the_card_when_the_caller_has_left(store, endpoint):
    endpoint.doc = {"error": "invalid_grant"}
    caller = asyncio.create_task(crew_oauth.access_grant(SLUG))
    await await_until(endpoint.asked)
    await _leave(caller)
    endpoint.answer.set()
    await renewal_tasks.drain_renewals()
    assert connect_card_raise._dead == {SLUG: store.revision(SLUG)}


@pytest.mark.asyncio
async def test_an_app_calls_deadline_does_not_lose_the_new_pair(store, endpoint, monkeypatch):
    async def _deadline(work: Any, timeout: float) -> Any:
        # ``wait_for`` at its deadline, reached exactly when the provider has the request.
        task = asyncio.ensure_future(work)
        await await_until(endpoint.asked)
        task.cancel()
        await asyncio.wait({task})
        raise asyncio.TimeoutError

    timed = types.SimpleNamespace(**{**vars(asyncio), "wait_for": _deadline})
    monkeypatch.setattr(calls, "asyncio", timed)
    monkeypatch.setattr(calls, "_in_flight", {})
    monkeypatch.setattr(calls, "resolve_proxy", lambda _url: None)
    monkeypatch.setattr(calls, "app_connection_calls", lambda _app: frozenset({"github/read"}))
    seams = calls.Seams(
        endpoint=lambda _slug: "https://mcp.invalid/mcp",
        sign_in_state=lambda _slug: "ok",
        governance_denial=lambda *_a: None,
    )
    with pytest.raises(calls.ConnectionCallError) as err:
        await calls.call_connection_tool("app", SLUG, "read", {}, caller="hook", seams=seams)
    assert (err.value.status, err.value.code) == (504, "connection_unreachable")
    endpoint.answer.set()
    await renewal_tasks.drain_renewals()
    assert _access(store) == "a2"


@pytest.mark.asyncio
async def test_a_disconnect_finishes_when_its_caller_leaves(store, monkeypatch):
    revoking, revoke = asyncio.Event(), asyncio.Event()

    async def _revoke(_slug: str, _tokens: Tokens) -> bool:
        revoking.set()
        await revoke.wait()
        return True

    monkeypatch.setattr(crew_oauth, "_revoke", _revoke)
    caller = asyncio.create_task(crew_oauth.disconnect(SLUG))
    await await_until(revoking)
    await _leave(caller)
    revoke.set()
    await renewal_tasks.drain_renewals()
    assert store.read(SLUG) is None


@pytest.mark.asyncio
async def test_a_disconnect_revokes_the_pair_it_renewed_when_a_reader_writes_the_grant_id(
    store, endpoint, monkeypatch
):
    """A pair stored without a grant id gets one from the first reader, at a new revision."""
    store.replace("slack", Tokens("a1", "r1", 1.0, ""))
    revoked: list[str] = []

    async def _revoke(_slug: str, tokens: Tokens) -> bool:
        revoked.append(tokens.access)
        return True

    monkeypatch.setattr(crew_oauth, "_revoke", _revoke)
    caller = asyncio.create_task(crew_oauth.disconnect("slack"))
    await await_until(endpoint.asked)
    await asyncio.to_thread(crew_oauth.ensure_grant_id, "slack", store)  # an app call's read
    endpoint.answer.set()
    assert await caller == {"removed": True, "revoked": True}
    assert revoked == ["a2"], "the live pair is the one revoked"
    assert store.read("slack") is None


@pytest.mark.asyncio
async def test_a_disconnect_revokes_once_when_a_reader_writes_the_grant_id(store, monkeypatch):
    revoked: list[str] = []

    async def _revoke(_slug: str, tokens: Tokens) -> bool:
        revoked.append(tokens.access)
        await asyncio.to_thread(crew_oauth.ensure_grant_id, SLUG, store)
        return len(revoked) == 1  # a provider refuses a token it already revoked

    monkeypatch.setattr(crew_oauth, "_revoke", _revoke)
    assert await crew_oauth.disconnect(SLUG) == {"removed": True, "revoked": True}
    assert revoked == ["a1"]


@pytest.mark.asyncio
async def test_a_disconnect_still_revokes_when_the_grant_id_cannot_be_saved(store, monkeypatch):
    revoked: list[str] = []

    async def _revoke(_slug: str, tokens: Tokens) -> bool:
        revoked.append(tokens.access)
        return True

    monkeypatch.setattr(crew_oauth, "_revoke", _revoke)
    monkeypatch.setattr(store, "commit", _raises(OSError("disk full")))
    assert await crew_oauth.disconnect(SLUG) == {"removed": True, "revoked": True}
    assert revoked == ["a1"]


# --- the gateway leaves ------------------------------------------------------


@pytest.mark.asyncio
async def test_the_last_step_of_a_restart_waits_for_a_renewal(store, endpoint):
    """Both in-place restarts, the dashboard's and Slack's, end in this drain."""
    caller = asyncio.create_task(crew_oauth.access_grant(SLUG))
    await await_until(endpoint.asked)
    await _leave(caller)
    endpoint.answer.set()
    await pre_exec_stops.drain_queued_writes()
    assert _access(store) == "a2"


@pytest.mark.asyncio
async def test_the_exit_wait_is_bounded_and_free_when_nothing_runs(store, endpoint, caplog):
    await finished(renewal_tasks.drain_renewals(600, by="restart"), "nothing to wait for")
    renewal_tasks.reopen_renewals()
    caller = asyncio.create_task(crew_oauth.access_grant(SLUG))
    await await_until(endpoint.asked)
    for timeout in (0.05, -1.0):
        await finished(renewal_tasks.drain_renewals(timeout), "a hung renewal is left")
    assert "still running at exit" in caplog.text
    endpoint.answer.set()
    await caller


@pytest.mark.asyncio
async def test_no_renewal_starts_once_a_restart_looked_for_running_ones(store, endpoint):
    endpoint.answer.set()
    await pre_exec_stops.drain_queued_writes()  # nothing runs: it closes admission all the same
    with pytest.raises(calls.ConnectionCallError) as err:
        await calls._access_token(SLUG, None)
    assert (err.value.status, err.value.code) == (502, "connection_unreachable")
    assert "Try again" in err.value.message
    assert endpoint.sent == [], "the provider is not asked, so the refresh token is not spent"
    assert _access(store) == "a1" and connect_card_raise._dead == {}
    assert not crew_oauth._refresh_locks[SLUG].locked()


@pytest.mark.asyncio
async def test_a_renewal_queued_behind_the_one_a_restart_waits_for_is_refused(store, endpoint):
    first = asyncio.create_task(crew_oauth.access_grant(SLUG))
    await await_until(endpoint.asked)
    queued = asyncio.create_task(crew_oauth.access_grant(SLUG))
    lock = crew_oauth._refresh_locks[SLUG]
    await async_wait_until(lambda: len(getattr(lock, "_waiters", None) or ()) == 1)
    drain = asyncio.create_task(renewal_tasks.drain_renewals())
    await asyncio.sleep(0)  # the drain takes its snapshot
    endpoint.error = CrewOAuthError("token_unreachable")
    endpoint.answer.set()
    ended = await asyncio.gather(first, queued, return_exceptions=True)
    await drain
    assert [getattr(e, "code", None) for e in ended] == ["token_unreachable", "gateway_restarting"]
    assert crew_oauth.is_transient("gateway_restarting"), "chat is told to try again"
    assert endpoint.sent == ["r1"]


@pytest.mark.asyncio
async def test_a_restart_that_an_exit_cut_short_does_not_open_admission_again(store, endpoint):
    endpoint.answer.set()
    await pre_exec_stops.drain_queued_writes()
    await renewal_tasks.drain_renewals()  # the exit path's own drain
    pre_exec_stops.restart_called_off()
    with pytest.raises(CrewOAuthError) as err:
        await crew_oauth.access_grant(SLUG)
    assert err.value.code == "gateway_restarting" and endpoint.sent == []


# --- how it ends -------------------------------------------------------------


def _raises(error: Exception) -> Any:
    def _fail(*_a: Any, **_k: Any) -> Any:
        raise error

    return _fail


@pytest.mark.asyncio
@pytest.mark.parametrize("error", [OSError("disk"), ValueError("Restore the original vault key")])
async def test_a_vault_that_does_not_open_is_not_an_absent_grant(store, monkeypatch, error):
    monkeypatch.setattr(store, "read_held", _raises(error))
    with pytest.raises(CrewOAuthError) as err:
        await crew_oauth.access_grant(SLUG)
    assert err.value.code == "grant_unreadable"


@pytest.mark.asyncio
@pytest.mark.parametrize("answer", ["refused", "renewed"])
async def test_a_vault_unreadable_after_the_request_is_not_an_absent_grant(
    store, endpoint, monkeypatch, answer
):
    if answer == "refused":
        endpoint.error = CrewOAuthError("invalid_grant")
    caller = asyncio.create_task(crew_oauth.access_grant(SLUG))
    await await_until(endpoint.asked)
    monkeypatch.setattr(store, "commit", lambda *_a: None)
    monkeypatch.setattr(store, "read_held", _raises(OSError("disk")))
    endpoint.answer.set()
    with pytest.raises(CrewOAuthError) as err:
        await caller
    assert err.value.code == "grant_unreadable"
    assert connect_card_raise._dead == {}


@pytest.mark.asyncio
async def test_a_grant_removed_during_an_outage_reads_as_absent(store, endpoint):
    endpoint.error = CrewOAuthError("token_http_503")
    caller = asyncio.create_task(crew_oauth.access_grant(SLUG))
    await await_until(endpoint.asked)
    store.delete(SLUG)
    endpoint.answer.set()
    with pytest.raises(CrewOAuthError) as err:
        await caller
    assert err.value.code == "needs_auth"


@pytest.mark.asyncio
async def test_a_failed_vault_write_is_coded_and_leaves_the_pair(store, endpoint, monkeypatch):
    endpoint.answer.set()
    crew_oauth.ensure_grant_id(SLUG, store)
    monkeypatch.setattr(store, "commit", _raises(OSError("disk full")))
    with pytest.raises(CrewOAuthError) as err:
        await crew_oauth.access_grant(SLUG)
    assert (err.value.code, err.value.rejected) == ("renewal_failed", False)
    assert _access(store) == "a1"
    assert connect_card_raise._dead == {}
    assert not crew_oauth._refresh_locks[SLUG].locked()


@pytest.mark.asyncio
@pytest.mark.parametrize(("revision", "code"), [(None, "needs_auth"), ("r", "grant_unreadable")])
async def test_an_unreadable_registration_is_not_a_missing_one(revision, code):
    clients = types.SimpleNamespace(read=lambda _slug: (None, revision))
    with pytest.raises(CrewOAuthError) as err:
        await crew_oauth_dcr.refresh("stripe", "r1", clients)
    assert err.value.code == code


@pytest.mark.parametrize("status", [407, 408, 429, 500, 503])
def test_an_outage_is_coded_by_its_status_whatever_its_body_says(status):
    code = crew_oauth.token_error(status, "invalid_grant").code
    assert code == f"token_http_{status}" and crew_oauth.is_transient(code)


@pytest.mark.parametrize(
    ("status", "error", "code"),
    [(400, "invalid_grant", "invalid_grant"), (401, None, "token_http_401")],
)
def test_a_refusal_keeps_the_providers_own_code(status, error, code):
    assert crew_oauth.token_error(status, error).code == code
    assert not crew_oauth.is_transient(code)


# --- what the app is told ----------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("code", "told"),
    [
        ("needs_auth", (409, "connection_sign_in_required")),
        ("client_not_configured", (409, "connection_unavailable")),
        ("grant_unreadable", (502, "connection_unreachable")),
        ("incorrect_client_credentials", (409, "connection_unavailable")),
        ("invalid_client", (409, "connection_unavailable")),
        ("token_http_400", (409, "connection_unavailable")),
        ("discovery_failed", (502, "connection_unreachable")),
        ("gateway_restarting", (502, "connection_unreachable")),
        ("renewal_failed", (502, "connection_unreachable")),
        ("token_bad_answer", (502, "connection_unreachable")),
        ("token_http_429", (502, "connection_unreachable")),
        ("token_http_503", (502, "connection_unreachable")),
        ("token_unreachable", (502, "connection_unreachable")),
    ],
)
async def test_only_an_absent_or_refused_grant_asks_an_app_for_a_sign_in(monkeypatch, code, told):
    async def _fails(*_a: Any, **_k: Any) -> Any:
        raise CrewOAuthError(code)

    monkeypatch.setattr(crew_oauth, "usable_grant", _fails)
    # Connect serves the slug here: test_app_connection_connect_block covers where it does not.
    monkeypatch.setattr(calls, "connect_block", lambda _slug: None)
    with pytest.raises(calls.ConnectionCallError) as err:
        await calls._access_token(SLUG, None)
    assert (err.value.status, err.value.code) == told
    assert (calls.SIGN_IN_HINT in err.value.message) is (code == "needs_auth")
    assert ("connect again" in err.value.message) is (code == "grant_unreadable")
    # A provider that rejected the OAuth app needs the operator, not a retry.
    rejected = code in ("incorrect_client_credentials", "invalid_client", "token_http_400")
    assert ("Try again" in err.value.message) is (told[1] == "connection_unreachable")
    assert ("Check the OAuth app in Settings → Connections." in err.value.message) is rejected
    assert (f"({code})" in err.value.message) is (
        code not in ("needs_auth", "client_not_configured")
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "code",
    [
        "needs_auth",
        "client_not_configured",
        "gateway_restarting",
        "discovery_failed",
        "grant_unreadable",
        "renewal_failed",
        "token_bad_answer",
        "token_http_400",
        "token_http_404",
        "token_http_429",
        "token_http_503",
        "token_unreachable",
        "slow_down",
        "invalid_client",
        "invalid_scope",
        "incorrect_client_credentials",
    ],
)
async def test_chat_and_an_app_read_a_failed_renewal_the_same_way(monkeypatch, code) -> None:
    from kiro_crew.connections import crew_oauth_proxy

    async def _fails(*_a: Any, **_k: Any) -> Any:
        raise CrewOAuthError(code)

    dead: list[str] = []

    async def _noted(slug: str, _revision: Any) -> None:
        dead.append(slug)

    monkeypatch.setattr(crew_oauth, "usable_grant", _fails)
    monkeypatch.setattr(calls, "connect_block", lambda _slug: None)
    monkeypatch.setattr(calls, "_note_dead", _noted)
    with pytest.raises(calls.ConnectionCallError) as err:
        await calls._access_token(SLUG, None)
    app_retries = err.value.code == "connection_unreachable"
    app_settings = "Settings → Connections" in err.value.message and not app_retries
    # Chat reads needs_auth on its own path before the refusal table.
    if code != "needs_auth":
        chat = json.loads(crew_oauth_proxy._refresh_refusal(code).body)["error"]
        assert ("try again" in chat) is app_retries
        assert ("Settings → Connections" in chat and "try again" not in chat) is app_settings
    assert (dead == [SLUG]) is (code == "needs_auth")


# --- the refused mark cannot be written --------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("doc", "broken", "ends_with"),
    [
        ({"error": "invalid_grant"}, "mark_dead_grant", "needs_auth"),
        (RENEWED, "settle_dead_grant", "a2"),
    ],
)
async def test_a_mark_that_fails_does_not_change_how_the_renewal_ends(
    store, endpoint, monkeypatch, caplog, doc, broken, ends_with
):
    async def _fail(*_args: Any) -> None:
        raise RuntimeError("cannot schedule new futures after shutdown")

    monkeypatch.setattr(connect_card_raise, broken, _fail)
    endpoint.doc = dict(doc)
    endpoint.answer.set()
    with caplog.at_level("WARNING", logger=crew_oauth.logger.name):
        try:
            ended = (await crew_oauth.access_grant(SLUG))[0]
        except CrewOAuthError as refused:
            ended = refused.code
    assert ended == ends_with
    assert not crew_oauth._refresh_locks[SLUG].locked()
    assert [r for r in caplog.records if "refused" in r.getMessage() and SLUG in r.getMessage()]
