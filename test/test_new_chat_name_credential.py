"""A new chat cannot be named with a credential.

A chat's key is made of its name and is written wherever the chat is named, with the label
a redaction rule needs already folded away. So the name is judged where the key is made.
One table asks every caller that can bring a name from a person or another program, on the
real dashboard app. The other tests hold what is not refused: a chat that is there already,
the names the gateway makes itself, and ordinary names.
"""

from __future__ import annotations

import asyncio
import dataclasses
import json
import logging
import uuid
from types import SimpleNamespace

import pytest
import test_dashboard_server_startup_coverage as startup
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from kiro_crew import chat_names
from kiro_crew import sel as sel_module
from kiro_crew.apps import worker_slots
from kiro_crew.apps.chat_slot_sdk import ChatSlotSDK
from kiro_crew.apps.worker_slots import acquire_worker_slot
from kiro_crew.config import KiroCrewConfig
from kiro_crew.dashboard import chat_handlers, openai_compat, owed_tabs, slot_ownership
from kiro_crew.dashboard.card_send import CARD_ORIGIN
from kiro_crew.dashboard.channel_slots import channel_slot_name
from kiro_crew.dashboard.chat_persistence import (
    _rehydrate_slot_from_history,
    rehydrate_slot_from_history_async,
    restore_recent_sessions,
    restore_recent_sessions_async,
)
from kiro_crew.dashboard.state import SlotOrigin, _normalize_slot_key
from kiro_crew.history import ConversationLog
from kiro_crew.platform.bootstrap import build_default_context
from kiro_crew.platform.context import set_context
from kiro_crew.platform.defaults import DefaultCredentialPolicy
from kiro_crew.session_surface import cron_tab_name
from kiro_crew.testing.synthetic_credentials import SAMPLE_SLACK_BOT_TOKEN
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, async_wait_until, await_until

VALUE = "tulip-orchard-quartz"
#: What any cut of the value still starts with.
STEM = "tulip"
NAME = f"badge code: {VALUE}"
KEY = _normalize_slot_key(NAME)
#: A name the core rules read, on every install.
CORE = "password: " + "hunter2" * 2
#: One every caller can spell: these two take the characters of a key only.
TOKEN = SAMPLE_SLACK_BOT_TOKEN
CODE = "slot_name_holds_credential"
SAVED = '{"_type": "metadata", "title": "old"}\n{"role": "user", "content": "hello"}\n'


class _Edition(DefaultCredentialPolicy):
    """An edition's rule: what follows the label is hidden, and nothing without it."""

    def redact(self, text: str) -> str:
        head, label, _tail = super().redact(text).partition("badge code: ")
        return f"{head}{label}[HIDDEN]" if label else head


class _Failing(DefaultCredentialPolicy):
    def redact(self, text: str) -> str:
        raise RuntimeError("rule file gone")


def _install(policy: DefaultCredentialPolicy) -> None:
    set_context(dataclasses.replace(build_default_context(KiroCrewConfig()), credentials=policy))


class _App:
    """The running dashboard app, its owner's client, and what it wrote."""

    def __init__(self, client: TestClient, state, monkeypatch) -> None:
        self.client, self.state = client, state
        self.rows: list[dict] = []
        self.lines: list[str] = []
        log_class = type(sel_module.sel())
        real = log_class.log

        def seen(log, event, **kwargs):
            self.rows.append(dataclasses.asdict(event))
            return real(log, event, **kwargs)

        # Patched on the class: a patch on the singleton instance is undone by setting
        # the bound method back on the instance, which then hides every later class
        # patch of this method for the rest of the worker.
        monkeypatch.setattr(log_class, "log", seen)

    async def post(self, path: str, body: dict, **headers: str) -> tuple[int, dict]:
        origin = {"Origin": str(self.client.make_url("/")).rstrip("/")}
        call = self.client.post(path, json=body, headers={**origin, **headers})
        async with call as answer:
            text = await answer.text()
            return answer.status, json.loads(text) if text.startswith("{") else {}


@pytest.fixture
def served(tmp_path, monkeypatch, caplog):
    """Run *use* against the real app with an edition's rule installed."""
    from kiro_crew.dashboard.token_auth import generate_token

    monkeypatch.setattr(startup.srv, "warm_own_host_names", lambda: None)
    monkeypatch.setattr(chat_handlers, "schedule_eager_spawn", lambda *args, **kwargs: None)

    async def run_chat(_st, slot, _message, **_kwargs):
        slot.append("done", "", "done", broadcast=False)

    monkeypatch.setattr(chat_handlers, "_run_chat", run_chat)
    monkeypatch.setattr(openai_compat, "_run_chat", run_chat)

    async def ready(*_args, **_kwargs) -> None:
        return None

    for module in (chat_handlers, openai_compat):  # no CLI on a test host
        monkeypatch.setattr(module, "reject_if_kiro_unverified", ready, raising=False)

    async def run(use, policy: DefaultCredentialPolicy | None = None):
        async with startup._dashboard(tmp_path, monkeypatch) as (runner, state, _spies):
            (tmp_path / "chats").mkdir()
            state.conversation_log = ConversationLog(base_dir=tmp_path / "chats")
            state.sessions.channel_key_for_stem = lambda _stem: None
            state._channel_slot_reconciler.cancel()  # it opens a saved channel's chat by itself
            server = startup._RunningAppServer(runner, host="127.0.0.1", port=0)
            async with TestClient(server) as client:
                token = generate_token("local-app", session=True)
                client.session.cookie_jar.update_cookies({f"mc_token_{client.port}": token})
                _install(policy or _Edition())  # the boot installs its own
                app = _App(client, state, monkeypatch)
                caplog.clear()
                caplog.set_level(logging.DEBUG)
                return await use(app)

    return run


async def _create(app: _App, name: str):
    return await app.post("/api/chat/slots", {"name": name})


async def _send(app: _App, name: str):
    return await app.post("/api/chat?ws=1", {"slot": name, "message": "hi"})


async def _send_unattended(app: _App, name: str):
    """As ``kirocrew chat --headless``: its own audit row comes before the name is judged."""
    body = {"slot": name, "message": "hi", "unattended": True, "run_id": "ab12cd34"}
    answer = await app.post("/api/chat?ws=1", body)
    assert [row["outcome"] for row in app.rows if row["operation"] == "chat_headless_run"] == [
        "allowed"
    ]
    return answer


async def _resume(app: _App, name: str):
    """Opens a saved chat under a name of its own."""
    app.state.conversation_log._path("dashboard:plain").write_text(SAVED, encoding="utf-8")
    return await app.post(f"/api/chat/slots/{name}/resume", {"key": "dashboard:plain"})


async def _resume_nothing(app: _App, name: str):
    return await app.post(f"/api/chat/slots/{name}/resume", {})


async def _open(app: _App, name: str):
    """Opens a saved chat as the dashboard does: under its own name, by its own key."""
    return await app.post(f"/api/chat/slots/{name}/resume", {"key": f"dashboard:{KEY}"})


async def _create_muted(app: _App, name: str):
    """Refused for a person, with an audit row that names the chat."""
    return await app.post("/api/chat/slots", {"name": name, "muted": True})


async def _complete(app: _App, name: str):
    body = {"id": name, "model": "kirocrew", "messages": [{"role": "user", "content": "hi"}]}
    return await app.post("/v1/chat/completions", body)


async def _raised(call) -> tuple[int, dict]:
    """What the App SDK raises, as a route would answer it."""
    try:
        await call
    except ValueError as exc:
        return 400, {"error": str(exc), "code": CODE if "password or key" in str(exc) else ""}
    return 200, {}


async def _sdk(app: _App, name: str):
    return await _raised(ChatSlotSDK("probe").open(app.state, f"probe-{name}"))


async def _worker(app: _App, name: str):
    lease = acquire_worker_slot(app.state, app="probe", key=f"probe-{name}", project="/tmp")
    return await _raised(lease)


CALLERS = [_create, _send, _send_unattended, _resume, _resume_nothing, _complete, _sdk, _worker]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("caller", "name"),
    [(caller, TOKEN) for caller in CALLERS]
    + [(c, name) for c in CALLERS if c not in (_complete, _sdk) for name in (NAME, CORE)],
)
async def test_a_new_name_with_a_credential_is_refused(served, caplog, tmp_path, caller, name):
    value = name.rpartition(": ")[2]

    async def use(app: _App) -> None:
        before = set(app.state._slots)

        status, answer = await caller(app, name)

        assert (status, answer.get("code")) == (400, CODE), answer
        assert value not in str(answer) and "Use another" in str(answer["error"])
        assert set(app.state._slots) == before
        assert not [path for path in tmp_path.rglob("*") if value in path.name]
        (row,) = [row for row in app.rows if row["error"] == CODE]
        assert row["outcome"] == "denied" and value not in str(row)
        assert row["caller_identity"] == ("probe" if caller in (_sdk, _worker) else "")
        if caller not in (_resume, _resume_nothing):  # their path holds the name, as on main
            assert value not in str(app.rows) + caplog.text

    await served(use)


@pytest.mark.asyncio
@pytest.mark.parametrize("caller", CALLERS)
async def test_a_rule_that_fails_refuses_a_name_from_outside(served, caller):
    async def use(app: _App) -> None:
        status, answer = await caller(app, "nightly")
        assert (status, answer.get("code")) == (400, CODE), answer

    await served(use, _Failing())


@pytest.mark.asyncio
async def test_an_open_chat_with_such_a_name_keeps_working(served):
    async def use(app: _App) -> None:
        _install(DefaultCredentialPolicy())
        app.state.get_or_create_slot(NAME)
        _install(_Edition())

        assert (await _create(app, NAME))[0] == 200
        assert (await _send(app, NAME))[0] == 200
        assert (await _resume_nothing(app, NAME))[0] == 200
        async with app.client.delete(
            f"/api/chat/slots/{KEY}",
            headers={"Origin": str(app.client.make_url("/")).rstrip("/")},
        ) as answer:
            assert answer.status == 200
        assert KEY not in app.state._slots

    await served(use)


@pytest.mark.asyncio
@pytest.mark.parametrize("policy", [_Edition, _Failing])
@pytest.mark.parametrize(
    ("saved", "asked", "tab"),
    [
        (f"dashboard:{KEY}", KEY, KEY),
        ("slack_1766500000.123456", "slack_1766500000.123456", "slack_1766500000.123456"),
        ("cron:1a2b3c4d", "cron_1a2b3c4d", "cron-1a2b3c4d"),
    ],
)
async def test_a_closed_chat_opens_from_history_and_by_no_other_way(
    served, policy, saved, asked, tab
):
    """A send or a create would make its key anew, and is told to open it first."""
    if policy is _Edition:
        asked = NAME if tab == KEY else asked

    async def use(app: _App) -> None:
        _saved(app, saved)
        if policy is _Failing or tab == KEY:
            for call in (_create, _send):
                status, answer = await call(app, asked)
                assert (status, answer["code"]) == (400, CODE) and "History" in answer["error"]
        assert not app.state._slots

        path = f"/api/chat/slots/{asked}/resume"
        status, answer = await app.post(path, {"key": saved.replace(":", "_")})

        assert status == 200, answer
        assert list(app.state._slots) == [tab]
        assert (await _send(app, tab))[0] == 200

    await served(use, policy())


@pytest.mark.asyncio
async def test_the_gateways_own_names_are_taken_when_every_rule_fails(served):
    async def use(app: _App) -> None:
        state = app.state
        for key in ("cron:1a2b3c4d", "cron:1a2b3c4d:1766500000"):
            assert state.get_or_create_slot(cron_tab_name(key), origin="cron").key
        state.conversation_log._path("dashboard:kept").write_text(SAVED, encoding="utf-8")
        assert _rehydrate_slot_from_history(state, "kept").key == "kept"
        body = {"model": "kirocrew", "messages": [{"role": "user", "content": "hi"}]}
        assert (await app.post("/v1/chat/completions", body))[0] == 200
        assert (await app.post("/api/chat/slots", {}))[0] == 200
        assert (await app.post("/api/chat?ws=1", {"message": "hi"}))[0] == 200

    await served(use, _Failing())


#: The shapes of the names code makes, those that are judged included.
SHAPES = [
    "chat-12-1766400000",
    str(cron_tab_name("cron:1a2b3c4d:1766500000")),
    channel_slot_name("slack:C0123456789:1766500000.123456"),
    channel_slot_name("discord:1234567890123456789:9876543210987654321"),
    channel_slot_name("telegram:-1001234567890:42"),
    f"workflow-{uuid.UUID(int=0x0F8FAD5BD9CB469FA16570867728950E).hex}",
    "resp-g-0f8fad5bd9cb469fa16570867728950e",
    "task-review-0f8fad5bd9cb469fa16570867728950e",
    "oai-chatcmpl-0f8fad5bd9cb469fa1657086",
    "probe-0f8fad5b-d9cb-469f-a165-70867728950e",
    "auto-improvement-fix-b9a4850f950cbf1d7a7f8fd4ac1f6a1cf4ea9d10",
    "probe-Zk3vQ9xT7bLm2RwY8nPc5HsD1fGj4KaE",
    "mochi-7f3a9c01",
    "Artifact: Release notes, week 51",
    "Reset the password page",
    "token budget for the search index",
    "\u4f1a\u8bae\u8bb0\u5f55 12-22",
]


@pytest.mark.asyncio
@pytest.mark.parametrize("policy", [DefaultCredentialPolicy, _Edition])
async def test_an_ordinary_name_is_taken(served, policy):
    async def use(app: _App) -> None:
        for name in SHAPES:
            status, answer = await _create(app, name)
            assert (status, answer.get("key")) == (200, _normalize_slot_key(name)), (name, answer)

    await served(use, policy())


def _saved(app: _App, key: str) -> None:
    app.state.conversation_log._path(key).write_text(SAVED, encoding="utf-8")


@pytest.mark.asyncio
async def test_a_refused_create_costs_no_creation_and_logs_no_name(served, monkeypatch, caplog):
    """With one creation left, the corrected name is taken. The agent's name is not known,
    which the route logs together with the chat's."""
    from kiro_crew.shared_crew import admission_gate

    left = [1]

    class Service:
        def check_session_create(self, _who):
            left[0] -= 1
            if left[0] < 0:
                refused = SimpleNamespace(
                    refusal_response=lambda: web.json_response({}, status=429)
                )
                return refused
            return None

    async def service():
        return Service()

    async def use(app: _App) -> None:
        monkeypatch.setattr(admission_gate, "current_service", service)
        monkeypatch.setattr(admission_gate, "actor_budget", lambda _request: "me")

        status, answer = await app.post("/api/chat/slots", {"name": NAME, "agent": "nobody-here"})
        assert (status, answer["code"]) == (400, CODE)
        assert left == [1] and STEM not in caplog.text
        assert (await _create(app, "badge talk"))[0] == 200
        assert left == [0]

    await served(use)


async def _card(app: _App, name: str):
    return await app.post("/api/chat?ws=1", {"slot": name, "message": "hi", "origin": CARD_ORIGIN})


async def _launch(app: _App, name: str):
    return await app.post("/api/chat/slots", {"name": name, "app_launch": "probe"})


async def _file(app: _App, name: str):
    return await app.post("/api/chat/slots", {"name": name, "folder_id": "gone"})


def _starts_over(app: _App) -> None:
    """Back to the first moment of a start: which chats are saved is not read yet."""
    owed_tabs._OWED.pop(app.state, None)
    app.state.begin_slot_list_rebuild()
    app.state.owed_slot_keys_known.clear()


async def _as_app(app: _App, call, name: str, granted: bool = False) -> tuple[int, dict]:
    """*call* as an app's own page or backend makes it."""

    @web.middleware
    async def as_app(request: web.Request, handler):
        request["app"] = "probe"
        request[slot_ownership._SESSION_GRANT_KEY] = granted
        return await handler(request)

    own = web.Application(middlewares=[as_app])
    own["state"] = app.state
    own.router.add_post("/api/chat/slots", chat_handlers.api_chat_slot_create)
    own.router.add_post("/api/chat/slots/{slot}/resume", chat_handlers.api_chat_slot_resume)
    own.router.add_post("/api/chat", chat_handlers.api_chat)
    own.router.add_post("/v1/chat/completions", openai_compat.api_completions)
    owner = app.client
    async with TestClient(TestServer(own)) as app.client:
        try:
            return await call(app, name)
        finally:
            app.client = owner


@pytest.mark.asyncio
@pytest.mark.parametrize("policy", [_Edition, _Failing])
@pytest.mark.parametrize("state", ["missing", "open", "loading"])
async def test_a_launch_from_an_apps_page_gets_one_answer_for_such_a_name(served, policy, state):
    """The page's launch goes out as the person, with no app on the request."""

    async def use(app: _App) -> None:
        asked = "badge-talk" if policy is _Failing else NAME
        if state == "open":
            app.state.get_or_create_slot(_trusted(_normalize_slot_key(asked)))
        elif state == "loading":
            app.state.restoring_open_slot_keys = frozenset({_normalize_slot_key(asked)})
        app.rows.clear()

        body = {"name": asked, "app_launch": TOKEN}
        status, answer = await app.post("/api/chat/slots", body)

        assert (status, answer["code"]) == (403, "app_chat_launch_refused")
        assert asked.rpartition(": ")[2] not in str(app.rows) and TOKEN not in str(app.rows)

    await served(use, policy())


APP_CALLS = [_create, _launch, _file, _send, _card, _open, _resume_nothing, _complete]


@pytest.mark.asyncio
@pytest.mark.parametrize("call", APP_CALLS)
@pytest.mark.parametrize("policy", [_Edition, _Failing])
async def test_an_app_cannot_tell_a_foreign_chat_from_a_missing_one(served, call, policy):
    async def use(app: _App) -> None:
        asked = "badge-talk" if policy is _Failing else TOKEN if call is _complete else NAME
        key = _normalize_slot_key(asked)
        app.rows.clear()

        missing = await _as_app(app, call, asked)
        value = asked.rpartition(": ")[2]
        assert value not in str(app.rows) and missing[0] >= 400
        assert not app.state._slots

        _saved(app, f"dashboard:{key}")
        assert await _as_app(app, call, asked) == missing, "saved"
        for owner in ("", "another-app"):
            app.state.get_or_create_slot(_trusted(key), app=owner)
            assert await _as_app(app, call, asked) == missing, f"open, of {owner!r}"
            app.state._slots.clear()

    await served(use, policy())


def _trusted(key: str) -> str:
    """*key* as code of the gateway names a chat that is there."""
    return getattr(chat_names, "ClearedName", str)(key)


@pytest.mark.asyncio
@pytest.mark.parametrize("policy", [_Edition, _Failing])
async def test_an_apps_own_open_chat_goes_on(served, policy):
    async def use(app: _App) -> None:
        app.state.get_or_create_slot(_trusted(KEY), app="probe")
        for call in (_create, _send, _open):
            assert (await _as_app(app, call, NAME))[0] == 200, call

    await served(use, policy())


@pytest.mark.asyncio
@pytest.mark.parametrize("policy", [_Edition, _Failing])
async def test_an_apps_own_closed_chat_opens_again(served, policy):
    async def use(app: _App) -> None:
        meta = SAVED.replace('"title": "old"', '"title": "old", "app": "probe"')
        path = app.state.conversation_log._path(f"dashboard:{KEY}")
        path.write_text(meta, encoding="utf-8")
        assert (await _as_app(app, _open, NAME))[0] == 200
        assert app.state._slots[KEY]._app == "probe"

    await served(use, policy())


@pytest.mark.asyncio
@pytest.mark.parametrize("app_name", ["probe", "an-app-of-five-long-parts"])
async def test_a_chat_that_goes_away_while_a_worker_waits_is_not_made_again(
    served, monkeypatch, app_name
):
    async def use(app: _App) -> None:
        state, asked = app.state, f"{app_name}-{CORE}"
        key = _normalize_slot_key(asked)
        busy = await acquire_worker_slot(state, app=app_name, key=f"{app_name}-1", project="/tmp")
        state.get_or_create_slot(_trusted(key), app=app_name)
        reserving, real = asyncio.Event(), worker_slots._reserve

        async def reserve(*args) -> None:
            reserving.set()
            await real(*args)

        monkeypatch.setattr(worker_slots, "_reserve", reserve)
        waits = asyncio.ensure_future(
            acquire_worker_slot(state, app=app_name, key=asked, project="/tmp")
        )
        await asyncio.wait_for(reserving.wait(), FALLBACK_TIMEOUT_SECS)
        assert not waits.done()
        del state._slots[key]
        await busy.release()

        assert (await _raised(waits)) == (400, {"error": chat_names.MESSAGE, "code": CODE})
        assert key not in state._slots
        (row,) = [row for row in app.rows if row["error"] == CODE]
        assert (row["operation"], row["caller_identity"]) == ("worker_slot_acquire", app_name)
        assert "hunter2" not in str(row)

    await served(use)


@pytest.mark.asyncio
@pytest.mark.parametrize("call", [_create, _send, _complete])
async def test_a_chat_that_closes_while_a_request_waits_is_not_made_again(
    served, monkeypatch, caplog, call
):
    """It is the credential refusal: it costs no creation, and no row or line has the name."""
    from kiro_crew.dashboard import remote_dispatch_headroom
    from kiro_crew.shared_crew import admission_gate

    async def use(app: _App) -> None:
        asked = TOKEN if call is _complete else NAME
        key, value = _normalize_slot_key(asked), asked.rpartition(": ")[2]
        app.state.get_or_create_slot(_trusted(key))
        charged: list[object] = []

        def closes(answer: object):
            async def step(*_args, **_kwargs):
                app.state._slots.pop(key, None)
                return answer

            return step

        async def service():
            return SimpleNamespace(check_session_create=charged.append)

        monkeypatch.setattr(admission_gate, "current_service", service)
        monkeypatch.setattr(admission_gate, "actor_budget", lambda _request: "me")
        monkeypatch.setattr(remote_dispatch_headroom, "create_admission", closes((None, None)))
        monkeypatch.setattr(chat_handlers, "_loading_refusal", closes(None))
        monkeypatch.setattr(app.state, "session_still_loading", closes(False))
        app.rows.clear()
        caplog.clear()

        status, answer = await call(app, asked)

        assert (status, answer["code"]) == (400, CODE) and key not in app.state._slots
        assert charged == []
        assert len([row for row in app.rows if row["error"] == CODE]) == 1
        assert value not in str(app.rows) + caplog.text

    await served(use)


@pytest.mark.asyncio
@pytest.mark.parametrize("policy", [_Edition, _Failing])
async def test_an_app_that_may_send_to_a_persons_chat_still_may(served, policy):
    """`permissions.sessionApproval`: the send route decides who may use an open chat."""

    async def use(app: _App) -> None:
        asked = "badge-talk" if policy is _Failing else NAME
        key = _normalize_slot_key(asked)
        missing = await _as_app(app, _send, asked, granted=True)
        slot = app.state.get_or_create_slot(_trusted(key), origin=SlotOrigin.USER)

        assert missing == await _as_app(app, _send, asked) and missing[0] == 404
        assert (await _as_app(app, _send, asked, granted=True))[0] == 200
        assert slot.messages

    await served(use, policy())


@pytest.mark.asyncio
@pytest.mark.parametrize("name", ["n" * 244, "member-" + "n" * 237])
async def test_a_transcript_that_cannot_be_asked_about_is_a_missing_chat(served, name):
    """Its file name would be too long, which the file system answers with an error."""

    async def use(app: _App) -> None:
        missing = await _as_app(app, _open_own, "gone")
        assert missing[0] == 404
        assert await _as_app(app, _open_own, name) == missing
        assert name not in str(app.rows)

    await served(use, _Failing())


@pytest.mark.asyncio
async def test_the_owner_too_gets_the_refusal_for_such_a_transcript(served):
    async def use(app: _App) -> None:
        status, answer = await _open_own(app, "n" * 244)
        assert (status, answer["code"]) == (400, CODE)

    await served(use, _Failing())


@pytest.mark.asyncio
@pytest.mark.parametrize("policy", [DefaultCredentialPolicy, _Edition])
async def test_a_display_name_of_an_open_chat_gets_no_other_transcript(served, policy):
    """`dashboard notes` is `notes`, as each route folds it."""

    async def use(app: _App) -> None:
        notes = app.state.get_or_create_slot(_trusted("notes"))
        _saved(app, "dashboard:other")

        status, answer = await app.post(
            "/api/chat/slots/dashboard notes/resume", {"key": "dashboard:other"}
        )

        assert (status, answer.get("key")) == (200, "notes")
        assert notes.messages == [] and list(app.state._slots) == ["notes"]

    await served(use, policy())


@pytest.mark.asyncio
@pytest.mark.parametrize("transcript", ["dashboard:notes", "dashboard:other"])
async def test_an_open_chat_is_found_by_its_display_name_while_a_rule_fails(served, transcript):
    async def use(app: _App) -> None:
        app.state.get_or_create_slot(_trusted("notes"))
        _saved(app, transcript)

        status, answer = await app.post(
            "/api/chat/slots/dashboard notes/resume", {"key": transcript}
        )

        assert (status, answer.get("key")) == (200, "notes")
        assert list(app.state._slots) == ["notes"]

    await served(use, _Failing())


@pytest.mark.asyncio
@pytest.mark.parametrize("caller", [_create, _create_muted, _send, _complete])
@pytest.mark.parametrize("read", [True, False], ids=["plan read", "plan not read"])
async def test_a_tab_the_restore_still_owes_is_loading_and_not_refused(
    served, monkeypatch, caller, read
):
    monkeypatch.setattr(owed_tabs, "SEND_WAIT_SECONDS", 0)

    async def use(app: _App) -> None:
        if read:
            app.state.restoring_open_slot_keys = frozenset({"nightly"})
        else:
            _starts_over(app)

        status, answer = await caller(app, "nightly")

        assert (status, answer.get("code")) == (409, "session_loading"), answer
        assert "nightly" not in str(app.rows)
        assert not app.state._slots
        owed_tabs.end(app.state)
        assert (await caller(app, "other"))[1].get("code") == CODE

    await served(use, _Failing())


@pytest.mark.asyncio
@pytest.mark.parametrize("call", [_sdk, _worker, _send, _create])
@pytest.mark.parametrize("owner", ["probe", "another-app"])
async def test_an_app_waits_for_its_own_chat_and_for_no_other(served, monkeypatch, call, owner):
    """Right after a restart the chat is saved and has no slot yet. Another app's is missing at
    once, as it is once that chat is back."""

    async def use(app: _App) -> None:
        by_page = call in (_send, _create)
        key = _normalize_slot_key("nightly" if by_page else "probe-nightly")
        app.state.conversation_log._path(f"dashboard:{key}").write_text(
            SAVED.replace('"title"', f'"app": "{owner}", "title"'), encoding="utf-8"
        )
        _starts_over(app)
        app.state.restoring_open_slot_keys = frozenset({key})
        app.state.owed_slot_keys_known.set()
        asking = _as_app(app, call, "nightly") if by_page else call(app, "nightly")
        task = asyncio.create_task(asking)
        if owner == "probe":
            await async_wait_until(lambda: owed_tabs.asked_for(app.state, key))
            assert not task.done()
            with owed_tabs.building(app.state, key):
                app.state.get_or_create_slot(_trusted(key), app=owner)
            owed_tabs.settle(app.state, key)

        status, answer = await await_until(task, what="the app's request")

        if owner == "probe":
            assert status == 200, answer
            assert list(app.state._slots) == [key]
        else:
            assert status == (404 if by_page else 400) and not app.state._slots, answer
            assert not owed_tabs.asked_for(app.state, key)

    await served(use, _Failing())


def test_a_transcript_that_cannot_be_read_leaves_no_name_in_the_log(tmp_path, caplog):
    log = ConversationLog(base_dir=tmp_path)
    log._path(KEY).mkdir(parents=True)  # it is there, and opening it fails

    assert log.get_metadata(KEY) == {}

    assert "could not read metadata" in caplog.text
    assert "tulip" not in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize("call", [_sdk, _worker])
@pytest.mark.parametrize("policy", [_Edition, _Failing])
async def test_an_apps_backend_gets_one_answer_for_a_missing_and_a_foreign_chat(
    served, call, policy
):
    async def use(app: _App) -> None:
        asked = "nightly" if policy is _Failing else TOKEN
        missing = await call(app, asked)
        assert missing[1].get("code") == CODE and asked not in str(missing)
        for owner in ("", "another-app"):
            key = _normalize_slot_key(f"probe-{asked}")
            app.state.get_or_create_slot(_trusted(key), app=owner)
            assert await call(app, asked) == missing, owner
            del app.state._slots[key]

    await served(use, policy())


@pytest.mark.asyncio
async def test_a_worker_gets_its_open_chat_by_its_display_name_while_a_rule_fails(served):
    async def use(app: _App) -> None:
        slot = app.state.get_or_create_slot(_trusted("probe-nightly_build"), app="probe")

        lease = await acquire_worker_slot(
            app.state, app="probe", key="probe-nightly build", project="/tmp"
        )

        assert lease.slot is slot and list(app.state._slots) == ["probe-nightly_build"]
        await lease.release()

    await served(use, _Failing())


async def _open_own(app: _App, name: str):
    return await app.post(f"/api/chat/slots/{name}/resume", {"key": f"dashboard:{name}"})


@pytest.mark.parametrize(
    "prefix",
    ["0f8fad5b-d9cb-469f-a165-70867728950e-", "team-a-b-c-d-e-f-", "notes_of_", "a:b:c:d:e:f:"],
)
def test_no_prefix_hides_a_token(prefix):
    assert chat_names.holds_credential(prefix + TOKEN)


@pytest.mark.asyncio
async def test_the_whole_name_is_judged(served, caplog):
    """The route logs a name whole beside an agent it does not know."""

    async def use(app: _App) -> None:
        body = {"name": f"{'notes ' * 300}{NAME}", "agent": "nobody-here"}
        status, answer = await app.post("/api/chat/slots", body)

        assert (status, answer["code"]) == (400, CODE) and STEM not in caplog.text

    await served(use)


@pytest.mark.asyncio
@pytest.mark.parametrize("caller", [_create, _worker])
async def test_no_file_is_asked_about(served, monkeypatch, caller):
    async def use(app: _App) -> None:
        asked: list[str] = []
        monkeypatch.setattr(
            app.state.conversation_log,
            "has_log",
            lambda key: asked.append(key) or False,
        )
        assert (await caller(app, NAME))[0] == 400
        assert asked == [], "the answer does not depend on what is saved"

        with pytest.raises(ValueError, match="password or key"):
            app.state.get_or_create_slot(NAME)  # a caller that asked nothing
        assert asked == [] and KEY not in app.state._slots

    await served(use)


@pytest.mark.asyncio
@pytest.mark.parametrize("caller", [_create, _worker])
async def test_a_name_too_long_for_a_file_is_refused_like_any_other(served, caller):
    async def use(app: _App) -> None:
        status, answer = await caller(app, f"{NAME}-{'x' * (244 - len(NAME) - 1)}")

        assert (status, answer.get("code")) == (400, CODE) and STEM not in str(answer)

    await served(use)


def test_the_forms_read_for_a_name_are_bounded(monkeypatch):
    read: list[int] = []
    monkeypatch.setattr(chat_names, "_changed", lambda form: read.append(len(form)) and False)

    assert not chat_names.holds_credential("-" * 255, "probe")

    assert 255 <= len(read) <= 265 and max(read) <= 255


def test_a_name_over_a_bound_is_refused_before_it_is_read(monkeypatch):
    """At its 256th separator, or by its length alone."""
    looked: list[int] = []

    class Counted(str):
        def strip(self, _chars=None):
            return self

        def __iter__(self):
            for char in super().__iter__():
                looked.append(1)
                yield char

    monkeypatch.setattr(chat_names, "unquote", Counted)
    monkeypatch.setattr("kiro_crew.dashboard.state._normalize_slot_key", None)
    monkeypatch.setattr(chat_names, "_changed", None)

    assert chat_names.holds_credential("-" * 4_000) and len(looked) == 256
    looked.clear()
    assert chat_names.holds_credential("x" * 4_097) and looked == []


@pytest.mark.asyncio
@pytest.mark.parametrize("app_name", ["probe", "an-app-of-five-long-parts"])
async def test_an_apps_own_prefix_hides_no_label(served, app_name):
    async def use(app: _App) -> None:
        for call in (
            acquire_worker_slot(app.state, app=app_name, key=f"{app_name}-{CORE}", project="/tmp"),
            ChatSlotSDK(app_name).open(app.state, f"{app_name}-{TOKEN}"),
        ):
            assert (await _raised(call))[0] == 400
        assert not app.state._slots

    await served(use)


@pytest.mark.asyncio
@pytest.mark.parametrize("how", ["startup", "recent", "one"])
async def test_every_restore_brings_saved_chats_back_while_a_rule_fails(served, monkeypatch, how):
    """Its name is trusted, not judged again: no rule is asked and no file is looked for."""

    async def use(app: _App) -> None:
        _saved(app, "dashboard:kept")
        judged: list[str] = []
        real = chat_names.holds_credential
        monkeypatch.setattr(
            chat_names, "holds_credential", lambda name: judged.append(name) or real(name)
        )
        if how == "one":
            await rehydrate_slot_from_history_async(app.state, "kept")
        elif how == "recent":
            await restore_recent_sessions_async(app.state, 60)
        else:
            assert restore_recent_sessions(app.state, 60)

        assert "kept" in app.state._slots and judged == []

    await served(use, _Failing())


@pytest.mark.asyncio
@pytest.mark.parametrize("read", ["get_metadata", "read_messages_chained", "usable"])
async def test_a_resume_does_not_make_the_key_of_a_chat_that_was_deleted_meanwhile(
    served, monkeypatch, read
):
    """It let the name pass, and goes away before or while a transcript is read."""

    async def use(app: _App) -> None:
        log = app.state.conversation_log
        _saved(app, f"dashboard:{KEY}")
        path = log._path(f"dashboard:{KEY}")
        where = chat_names if read == "usable" else log
        real = getattr(where, read)

        def then_deleted(*args, **kwargs):
            got = real(*args, **kwargs)
            path.unlink(missing_ok=True)
            return got

        async def judged_then_deleted(*args, **kwargs):
            verdict = await real(*args, **kwargs)
            path.unlink(missing_ok=True)
            return verdict

        step = judged_then_deleted if read == "usable" else then_deleted
        monkeypatch.setattr(where, read, step)

        status, _answer = await _open(app, NAME)

        assert status in (400, 409) and KEY not in app.state._slots
        assert not path.exists()
        rows = [row for row in app.rows if row["error"] == CODE]
        assert len(rows) == (status == 400) and VALUE not in str(rows)

    await served(use)


@pytest.mark.asyncio
async def test_a_saved_chats_name_does_not_open_another_chat(served):
    """Nothing watches the chat of that name while the other one is read."""

    async def use(app: _App) -> None:
        _saved(app, f"dashboard:{KEY}")

        status, answer = await _resume(app, NAME)

        assert (status, answer["code"]) == (400, CODE) and KEY not in app.state._slots

    await served(use)
