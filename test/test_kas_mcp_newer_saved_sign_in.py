"""A sign-in saved elsewhere is tried once before a chat asks for one, on the KAS backend.

The engine hands a later chat a server's old failure. The engine double answers
``_kiro/mcp/resetServer`` as KAS does: with ``startOAuth`` false it reads the saved
sign-in, lists ``connecting``, then ``connected`` or ``failed``, and answers last.
"""

from __future__ import annotations

import asyncio
import json

import pytest

from kiro_crew import mcp_discovery, mcp_grant_kas
from kiro_crew.acp import kas_secret_storage as kss
from kiro_crew.acp.mcp_session_report import BUCKET_CAP
from kiro_crew.acp.runtime import AcpRuntime
from kiro_crew.acp.session_handle import AcpSessionHandle
from kiro_crew.acp.types import ACP_BACKEND_KAS, METHOD_KAS_MCP_STATUS, JsonRpcMessage
from kiro_crew.connections import crew_oauth_proxy
from kiro_crew.testing.wait import finished

pytestmark = pytest.mark.asyncio

_URL = "https://docs.example.edu/mcp"
_TOKENS = mcp_grant_kas.kas_tokens_entry_name(_URL)
_PATH_TOKENS = mcp_grant_kas.kas_tokens_entry_names(_URL)[1]
_OTHER_TOKENS = mcp_grant_kas.kas_tokens_entry_name("https://notes.example.edu/mcp")
_FALLBACK_405 = "SSE error: Non-200 status code (405)"
_FALLBACK_503 = "SSE error: Non-200 status code (503)"


def _sign_in(refresh: str) -> str:
    """A ``tokens`` value shaped like the engine's."""
    return json.dumps({"access_token": f"at-{refresh}", "refresh_token": refresh})


class _Chat:
    """A chat whose server ``docs`` the engine lists as failed with the 405 fallback."""

    def __init__(self, monkeypatch, tmp_path) -> None:
        monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
        self.works = True
        self.lists_try = True
        self.error = _FALLBACK_405
        self.error_code = ""
        self.needs_sign_in = False
        self.vault = kss.McpGrantStore(tmp_path)
        self.secrets = kss.SecretStorageServer(self.vault)
        self.probe_started = asyncio.Event()
        self.probe_may_answer = asyncio.Event()
        self.probe_may_answer.set()
        self.reset_started = asyncio.Event()
        self.reset_may_act = asyncio.Event()
        self.reset_may_act.set()
        self.sign_in_may_end = asyncio.Event()
        self.sign_in_may_end.set()
        #: The ``startOAuth`` of each reset sent, in order: False is a try, True an ask.
        self.resets: list[bool] = []
        self.runtime = AcpRuntime(acp_backend=ACP_BACKEND_KAS)
        self.runtime._mcp_secret_server = self.secrets
        self.runtime._send_and_await = self._reset
        self.runtime.is_alive = lambda: True
        queue: asyncio.Queue = asyncio.Queue()
        self.runtime._session_queues["s1"] = queue
        self.handle = AcpSessionHandle("s1", queue, self.runtime)
        self.handle._mcp_network_urls = {"docs": _URL}
        self.handle._mcp_report.begin_session([])
        # The runtime reads the same report, as for a session it opened.
        self.runtime._session_mcp_reports["s1"] = self.handle._mcp_report
        self.handle._turn_done.clear()  # a turn is reading

        rows = [mcp_discovery.McpServerInfo(name="docs", url=_URL)]
        monkeypatch.setattr(mcp_discovery, "list_servers", lambda: rows)
        monkeypatch.setattr(mcp_discovery, "probe_server", self._probe)
        monkeypatch.setattr(crew_oauth_proxy, "is_connection_server", lambda *_: False)

    async def _probe(self, server):
        self.probe_started.set()
        await self.probe_may_answer.wait()
        server.status = "needs_auth"
        return server

    async def engine_reads(self, key: str = _TOKENS) -> str | None:
        answer = await self.secrets.answer(kss.METHOD_SECRET_GET, {"key": key})
        return answer.get("value")

    async def _reset(self, _method, params, *, timeout):
        self.resets.append(params["startOAuth"])
        if params["startOAuth"]:
            # A sign-in the person leaves unfinished: the engine first drops what it holds.
            for name in (_TOKENS, _PATH_TOKENS):
                await self.secrets.answer(kss.METHOD_SECRET_DELETE, {"key": name})
            await self.sign_in_may_end.wait()
            return {"success": False}
        self.reset_started.set()
        await self.reset_may_act.wait()
        connected = await self.engine_reads() is not None and self.works
        if not self.lists_try:
            return {"success": connected}
        self.lists("connecting")
        self.lists("connected" if connected else "failed")
        return {"success": connected}

    def lists(self, status: str) -> None:
        """Deliver one status snapshot, as the dispatch loop reads it."""
        server = {"name": "docs", "status": status, "failedAuthorization": self.needs_sign_in}
        if status == "failed":
            server["errorMessage"] = self.error
            server["errorCode"] = self.error_code
        frame = JsonRpcMessage(
            method=METHOD_KAS_MCP_STATUS, params={"sessionId": "s1", "servers": [server]}
        )
        self.handle._mcp_report.record_frame(frame, owned=True)
        self.handle._note_mcp_sign_in_status(frame, offer=True)

    async def settles(self) -> None:
        """Wait for the probe, then for every reset it led to to be answered."""
        await finished(asyncio.gather(*self.handle._mcp_sign_in_probes.values()), "the probe")
        while self.runtime._answer_tasks:
            await finished(asyncio.gather(*self.runtime._answer_tasks), "the resets")

    async def still_saved(self) -> bool:
        """Whether another chat's engine still finds the saved sign-in."""
        other = kss.SecretStorageServer(self.vault)
        answer = await other.answer(kss.METHOD_SECRET_GET, {"key": _TOKENS})
        return answer.get("value") == _sign_in("R1")

    def reads(self) -> tuple[list[str], list[str]]:
        payload = self.handle._mcp_report.payload()
        return payload["awaiting_auth"], payload["failed"]


@pytest.fixture
def chat(monkeypatch, tmp_path) -> _Chat:
    return _Chat(monkeypatch, tmp_path)


async def test_a_new_chat_tries_a_sign_in_saved_since_the_failure_and_asks_nothing(chat):
    assert await chat.engine_reads() is None  # the connect that failed
    await chat.vault.store(_TOKENS, _sign_in("R1"))  # Settings, or another chat
    chat.handle.want_mcp_sign_in_named("Sign in to docs")
    chat.lists("failed")
    await chat.settles()
    assert chat.resets == [False]
    assert chat.reads() == ([], [])
    assert chat.handle._mcp_sign_in_needed == set()


async def test_a_sign_in_saved_while_the_probe_runs_is_tried(chat):
    assert await chat.engine_reads() is None
    chat.probe_may_answer.clear()
    chat.lists("failed")
    await finished(chat.probe_started.wait(), "the probe's start")
    await chat.vault.store(_TOKENS, _sign_in("R1"))
    chat.probe_may_answer.set()
    await chat.settles()
    assert chat.resets == [False]
    assert chat.reads() == ([], [])


async def test_a_saved_sign_in_that_is_refused_is_tried_once_and_then_asked_for(chat):
    chat.works = False
    assert await chat.engine_reads() is None
    await chat.vault.store(_TOKENS, _sign_in("R1"))
    chat.handle.want_mcp_sign_in_named("Sign in to docs")
    chat.lists("failed")
    await chat.settles()
    # The refusal is listed before the reset is answered; the held ask still starts one.
    assert chat.resets == [False, True]
    assert chat.reads() == (["docs"], [])
    chat.lists("failed")
    chat.handle._reattempt_failed_mcp_servers()
    await chat.settles()
    assert chat.resets == [False, True]
    assert await chat.still_saved()


@pytest.mark.parametrize("first", [_FALLBACK_405, _FALLBACK_503])
@pytest.mark.parametrize(
    "error, code",
    [
        (_FALLBACK_503, ""),
        ("Error POSTing to endpoint: unavailable", ""),
        (_FALLBACK_405, "client_secret_required"),
    ],
)
async def test_a_try_that_ends_without_a_refusal_asks_nothing(chat, first, error, code):
    chat.works = False
    chat.error = first
    await chat.engine_reads()
    await chat.vault.store(_TOKENS, _sign_in("R1"))
    chat.handle.want_mcp_sign_in_named("Sign in to docs")
    chat.lists("failed")
    chat.error, chat.error_code = error, code
    await chat.settles()
    chat.lists("failed")
    chat.handle._reattempt_failed_mcp_servers()
    await chat.settles()
    assert (chat.resets, chat.reads()) == ([False], ([], ["docs"]))
    assert await chat.still_saved()


async def test_a_try_that_runs_out_of_time_is_re_attempted_as_a_start_timeout(chat):
    chat.works = False
    await chat.engine_reads()
    await chat.vault.store(_TOKENS, _sign_in("R1"))
    chat.lists("failed")
    chat.error = "MCP server 'docs' connection timed out after 20000ms"
    await chat.settles()
    assert (chat.resets, chat.handle._mcp_reattempt_phase) == ([False], {"docs": "failed"})
    chat.works = True
    chat.handle._reattempt_failed_mcp_servers()
    await chat.settles()
    assert (chat.resets, chat.reads()) == ([False, False], ([], []))


@pytest.mark.parametrize("saved", ["none", "already-refused", "another-server"])
async def test_with_no_newer_sign_in_for_the_server_the_chat_asks_at_once(chat, saved):
    if saved == "already-refused":
        await chat.vault.store(_TOKENS, _sign_in("R1"))
    await chat.engine_reads()
    if saved == "another-server":
        await chat.vault.store(_OTHER_TOKENS, _sign_in("R1"))
    chat.lists("failed")
    await chat.settles()
    assert chat.resets == []
    assert chat.reads() == (["docs"], [])


async def test_a_try_the_runtime_refuses_is_sent_at_the_next_turn_start(chat):
    await chat.engine_reads()
    await chat.vault.store(_TOKENS, _sign_in("R1"))
    chat.runtime._mcp_sign_in = ("s2", "notes")  # another chat's sign-in holds the slot
    chat.lists("failed")
    await chat.settles()
    assert (chat.resets, chat.reads()) == ([], ([], ["docs"]))
    chat.runtime._mcp_sign_in = None
    chat.handle._reattempt_failed_mcp_servers()
    await chat.settles()
    assert (chat.resets, chat.reads()) == ([False], ([], []))


@pytest.mark.parametrize("later", ["connected", "failed"])
async def test_a_try_that_is_never_listed_leaves_the_server_failed(chat, later):
    await chat.engine_reads()
    await chat.vault.store(_TOKENS, _sign_in("R1"))
    chat.lists_try = False
    chat.lists("failed")
    await chat.settles()
    chat.handle._reattempt_failed_mcp_servers()
    await chat.settles()
    assert (chat.resets, chat.reads()) == ([False], ([], ["docs"]))
    # The engine reports the server later; a sign-in it then needs is left unfinished.
    chat.needs_sign_in = later == "failed"
    chat.lists(later)
    chat.handle.want_mcp_sign_in_named("Sign in to docs")
    chat.handle._offer_mcp_sign_in()
    await chat.settles()
    assert chat.resets == ([False, True] if later == "failed" else [False])
    assert await chat.still_saved()


async def test_a_sign_in_saved_between_the_two_vault_reads_is_the_one_the_try_keeps(
    chat, monkeypatch
):
    chat.works = False
    chat.error = _FALLBACK_503
    await chat.engine_reads()
    observed = mcp_grant_kas.kas_grant_observed

    async def _then_saved(url):
        held = await observed(url)
        if held is not True:
            await chat.vault.store(_TOKENS, _sign_in("R1"))
        return held

    monkeypatch.setattr(mcp_grant_kas, "kas_grant_observed", _then_saved)
    chat.lists("failed")
    await chat.settles()
    assert (chat.resets, chat.reads()) == ([False], ([], ["docs"]))
    assert await chat.still_saved()


async def test_with_no_re_attempt_left_the_chat_asks_and_keeps_the_saved_sign_in(chat):
    await chat.engine_reads()
    await chat.vault.store(_TOKENS, _sign_in("R1"))
    chat.handle._mcp_reattempt_counts["docs"] = 1
    chat.handle.want_mcp_sign_in_named("Sign in to docs")
    chat.lists("failed")
    await chat.settles()
    assert (chat.resets, chat.reads()) == ([True], (["docs"], []))
    assert await chat.still_saved()


async def test_a_sign_in_the_engine_would_not_be_given_is_not_unread(chat):
    await chat.vault.store(_TOKENS, _sign_in("R1"))
    assert await chat.secrets.holds_unread_sign_in(_URL) is True
    hold = chat.secrets.keep_apart(mcp_grant_kas.kas_saved_sign_in_names(_URL))
    assert await chat.secrets.holds_unread_sign_in(_URL) is False
    chat.secrets.release_apart(hold)
    await chat.engine_reads()
    assert await chat.secrets.holds_unread_sign_in(_URL) is False
    await chat.vault.store(_TOKENS, _sign_in("R2"))
    assert await chat.secrets.holds_unread_sign_in(_URL) is True
    chat.secrets.write_over_seen_only()
    assert await chat.secrets.holds_unread_sign_in(_URL) is False


async def test_a_turn_that_starts_while_the_try_is_unanswered_leaves_it(chat):
    await chat.engine_reads()
    await chat.vault.store(_TOKENS, _sign_in("R1"))
    chat.reset_may_act.clear()
    chat.lists("failed")
    await finished(chat.reset_started.wait(), "the try's start")
    chat.handle._reattempt_failed_mcp_servers()
    assert (chat.resets, chat.reads()) == ([False], ([], ["docs"]))
    chat.reset_may_act.set()
    await chat.settles()
    assert (chat.resets, chat.reads()) == ([False], ([], []))


async def test_a_newer_sign_in_beside_one_the_engine_read_is_unread(chat):
    await chat.vault.store(_TOKENS, _sign_in("R1"))
    await chat.engine_reads()
    await chat.vault.store(_PATH_TOKENS, _sign_in("R2"))
    assert await chat.secrets.holds_unread_sign_in(_URL) is True
    await chat.engine_reads(_PATH_TOKENS)
    assert await chat.secrets.holds_unread_sign_in(_URL) is False


@pytest.mark.parametrize("read", [False, True])
async def test_after_a_status_that_passes_only_an_unread_sign_in_is_tried(chat, read):
    chat.error = _FALLBACK_503
    await chat.vault.store(_TOKENS, _sign_in("R1"))
    if read:
        await chat.engine_reads()
    chat.lists("failed")
    await chat.settles()
    assert (chat.resets, chat.reads()) == (([], ([], ["docs"])) if read else ([False], ([], [])))


def _another_chats_re_attempt(chat) -> None:
    """Another chat on this engine re-attempts a server of its own; unanswered until set."""
    chat.runtime._session_queues["s2"] = asyncio.Queue()
    chat.reset_may_act.clear()
    chat.lists_try = False
    assert chat.runtime.begin_mcp_reattempt("s2", "aws")


@pytest.mark.parametrize("found_by", ["the-engine", "the-probe"])
async def test_an_ask_a_re_attempt_held_off_is_made_when_the_last_one_ends(chat, found_by):
    _another_chats_re_attempt(chat)
    chat.handle.want_mcp_sign_in_named("Sign in to docs")
    chat.needs_sign_in = found_by == "the-engine"
    chat.lists("failed")
    if found_by == "the-probe":
        await finished(asyncio.gather(*chat.handle._mcp_sign_in_probes.values()), "the probe")
    await finished(chat.reset_started.wait(), "the other chat's re-attempt")
    assert (chat.resets, chat.reads()) == ([False], (["docs"], []))
    chat.reset_may_act.set()
    await chat.settles()
    assert chat.resets == [False, True]
    chat.lists("failed")
    await chat.settles()
    assert chat.resets == [False, True]  # one ask, one sign-in


@pytest.mark.parametrize("meanwhile", ["the-turn-ended", "the-chat-left"])
async def test_a_held_off_ask_that_is_over_starts_no_sign_in(chat, meanwhile):
    _another_chats_re_attempt(chat)
    chat.needs_sign_in = True
    chat.handle.want_mcp_sign_in_named("Sign in to docs")
    chat.lists("failed")
    if meanwhile == "the-turn-ended":
        chat.handle._turn_done.set()
    else:
        assert "s1" in chat.runtime._mcp_sign_in_offers
        chat.runtime.unregister_session("s1")
        assert "s1" not in chat.runtime._mcp_sign_in_offers
    chat.reset_may_act.set()
    await chat.settles()
    assert chat.resets == [False]


#: What an unread status says of the server, and whether it still needs a sign-in.
_UNREAD = {
    "still-failed": ([{"status": "failed", "failedAuthorization": True}], True),
    "connected": ([{"status": "connected"}], False),
    "disabled": ([{"status": "disabled"}], False),
    "removed": ([], False),
}


def _arrives_unread(chat, says: str) -> bool:
    """The runtime's reader folds and queues a status; whether it still needs a sign-in."""
    entries, needs = _UNREAD[says]
    (name,) = chat.handle._mcp_network_urls
    frame = JsonRpcMessage(
        method=METHOD_KAS_MCP_STATUS,
        params={"sessionId": "s1", "servers": [{"name": name, **entry} for entry in entries]},
    )
    chat.handle._mcp_report.fold_frame(frame)
    chat.handle._queue.put_nowait(frame)
    return needs


def _turn_reads(chat) -> None:
    """The turn's loop takes the queued status off the queue."""
    chat.handle._note_mcp_sign_in_status(chat.handle._queue.get_nowait(), offer=True)


@pytest.mark.parametrize("budget", ["left", "spent"])
@pytest.mark.parametrize("saved", ["saved", "none", "another-in-progress"])
@pytest.mark.parametrize("name", ["docs", "team  docs"])
@pytest.mark.parametrize("says", list(_UNREAD))
async def test_an_ask_held_off_by_a_re_attempt_is_made_from_the_unread_status(
    chat, says, name, saved, budget
):
    await chat.engine_reads()
    if saved == "saved":
        await chat.vault.store(_TOKENS, _sign_in("R1"))
    if budget == "spent":
        chat.handle._mcp_reattempt_counts.update({f"other-{n}": 1 for n in range(BUCKET_CAP)})
    chat.handle._mcp_network_urls = {name: _URL}
    _another_chats_re_attempt(chat)
    chat.handle.want_mcp_sign_in_named("Sign in to team docs")
    chat.handle._mcp_sign_in_needed = {name}
    chat.handle._match_mcp_sign_in_ask()
    chat.handle._offer_mcp_sign_in()
    assert chat.handle._mcp_sign_in_wanted == {name}
    needs = _arrives_unread(chat, says)
    if saved == "another-in-progress":
        # A chat that waited longer took the one sign-in slot.
        chat.runtime._mcp_sign_in_offers = {
            "s2": lambda: chat.runtime.begin_mcp_sign_in("s2", "aws"),
            **chat.runtime._mcp_sign_in_offers,
        }
        chat.sign_in_may_end.clear()
    chat.reset_may_act.set()
    await finished(asyncio.gather(*chat.runtime._answer_tasks), "the other chat's re-attempt")
    others = [True] if saved == "another-in-progress" else []
    # Nothing is asked from the old state.
    assert chat.runtime._mcp_sign_in == (("s2", "aws") if others else None)
    _turn_reads(chat)
    starts = needs and not others
    assert chat.handle._mcp_sign_in_wanted == ({name} if needs and others else set())
    chat.sign_in_may_end.set()
    await chat.settles()
    assert chat.resets == [False, *others, *([True] if starts else [])]
    if saved == "saved" and not starts:
        assert await chat.still_saved()


@pytest.mark.parametrize("budget", ["left", "spent"])
@pytest.mark.parametrize("saved", ["saved", "none"])
@pytest.mark.parametrize("says", list(_UNREAD))
async def test_a_probe_that_answers_before_an_unread_status_is_read_asks_from_it(
    chat, says, saved, budget
):
    await chat.engine_reads()
    if saved == "saved":
        await chat.vault.store(_TOKENS, _sign_in("R1"))
    if budget == "spent":
        chat.handle._mcp_reattempt_counts.update({f"other-{n}": 1 for n in range(BUCKET_CAP)})
    chat.lists_try = False
    chat.probe_may_answer.clear()
    chat.handle.want_mcp_sign_in_named("Sign in to docs")
    chat.lists("failed")
    await finished(chat.probe_started.wait(), "the probe's start")
    needs = _arrives_unread(chat, says)
    chat.probe_may_answer.set()
    await chat.settles()
    # A saved sign-in is still tried once while a re-attempt is left; it deletes nothing.
    tried = [False] if saved == "saved" and budget == "left" else []
    assert chat.resets == tried
    _turn_reads(chat)
    await chat.settles()
    assert chat.resets == [*tried, *([True] if needs else [])]
    if saved == "saved":
        assert await chat.still_saved()


@pytest.mark.parametrize("first", [_FALLBACK_405, _FALLBACK_503])
@pytest.mark.parametrize("spent_by", ["others", "itself"])
@pytest.mark.parametrize("slot", ["free", "another-in-progress"])
async def test_a_probe_that_finds_no_re_attempt_left_asks_and_keeps_the_saved_one(
    chat, first, spent_by, slot
):
    await chat.engine_reads()
    await chat.vault.store(_TOKENS, _sign_in("R1"))
    spent = ["docs"] if spent_by == "itself" else [f"other-{n}" for n in range(BUCKET_CAP)]
    chat.handle._mcp_reattempt_counts.update(dict.fromkeys(spent, 1))
    if slot == "another-in-progress":
        chat.runtime._mcp_sign_in = ("s2", "notes")
    chat.error = first
    chat.handle.want_mcp_sign_in_named("Sign in to docs")
    chat.lists("failed")
    await chat.settles()
    asked = slot == "free"
    assert (chat.resets, chat.reads()) == ([True] if asked else [], (["docs"], []))
    assert chat.handle._mcp_sign_in_wanted == (set() if asked else {"docs"})
    assert await chat.still_saved()


@pytest.mark.parametrize("budget", ["left", "spent"])
@pytest.mark.parametrize("saved", ["saved", "none"])
async def test_a_server_whose_config_changed_while_the_probe_ran_is_not_asked_for(
    chat, monkeypatch, saved, budget
):
    await chat.engine_reads()
    if saved == "saved":
        await chat.vault.store(_TOKENS, _sign_in("R1"))
    if budget == "spent":
        chat.handle._mcp_reattempt_counts.update({f"other-{n}": 1 for n in range(BUCKET_CAP)})
    moved = [mcp_discovery.McpServerInfo(name="docs", url="https://docs.example.org/mcp")]
    monkeypatch.setattr(mcp_discovery, "list_servers", lambda: moved)
    chat.handle.want_mcp_sign_in_named("Sign in to docs")
    chat.lists("failed")
    await chat.settles()
    assert (chat.resets, chat.reads()) == ([], ([], ["docs"]))
    assert await chat.still_saved() is (saved == "saved")


@pytest.mark.parametrize("last_one", ["spent-before", "spent-at-this-turn-start"])
async def test_a_deferred_try_with_no_re_attempt_left_asks_and_keeps_the_saved_one(chat, last_one):
    await chat.engine_reads()
    await chat.vault.store(_TOKENS, _sign_in("R1"))
    chat.runtime._mcp_sign_in = ("s2", "notes")  # another chat's sign-in holds the slot
    chat.lists("failed")
    await chat.settles()
    assert (chat.resets, chat.reads()) == ([], ([], ["docs"]))
    chat.runtime._mcp_sign_in = None
    counts = chat.handle._mcp_reattempt_counts
    counts.update({f"other-{n}": 1 for n in range(BUCKET_CAP)})
    tries = []
    if last_one == "spent-at-this-turn-start":
        del counts["other-0"]
        chat.handle._mcp_reattempt_waiting.add("aws")
        chat.lists_try = False
        tries = [False]
    chat.handle.want_mcp_sign_in_named("Sign in to docs")
    chat.handle._reattempt_failed_mcp_servers()
    await chat.settles()
    assert (chat.resets, chat.reads()) == ([*tries, True], (["docs"], []))
    assert await chat.still_saved()
