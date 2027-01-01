"""The inline image's two hops: the invoke route's facts and reply, and the shim's rebuild.

Contract:

* ``POST /api/computer-use/invoke`` builds ``InlineFacts`` only for a call that sets
  ``inline: true`` on a request whose declared ``X-Session-Key`` equals the body's
  ``session_key`` and which the transport attests for that key: the middleware's
  ``peer_verified``, or an ``X-Session-Token`` that verifies to the key. The
  platform, harness and image support come from the gateway's own state, and the
  agent and app from the dashboard chat slot on that key, as the chat turn passes
  them to the PreToolUse gate; never the body or the session manager's agent. A
  ``TextWithImage`` answer adds ``"image": {"data", "mimeType"}`` to the reply; every
  other reply is ``{"text": ...}`` alone, and every withheld call's one allowed SEL
  record names its reason.
* The host platform is pinned to macOS (``_macos_host``) unless a test says otherwise,
  so the outcome does not depend on the machine the suite runs on.
* ``mcp_computer._call_tool_inner`` returns a ``TextWithImage`` only for a
  ``computer_get_state`` call with ``inline`` set to True whose text is not an
  ``Error:`` refusal and whose ``image`` member names ``image/jpeg`` or ``image/png``
  with non-empty strict-base64 data of at most ``imaging.MAX_IMAGE_B64_BYTES``
  characters; every other reply is the plain text. ``build_tool_response`` frames the
  ``TextWithImage`` as a text block then an image block. The transcript row reads the
  text alone.
"""

from __future__ import annotations

import asyncio
import base64
import json
import threading
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from computer_use_api_helpers import _reset_ctx  # noqa: F401
from computer_use_api_helpers import profiles_dir_fixture  # noqa: F401
from computer_use_api_helpers import _grant_internal_auth
from mcp_computer_helpers import fake_backend_fixture  # noqa: F401
from mcp_computer_helpers import home_fixture  # noqa: F401
from mcp_computer_helpers import keystone_fixture  # noqa: F401
from mcp_computer_helpers import _SESSION, _enable

from kiro_crew import mcp_computer, platform_compat, session_token_sig
from kiro_crew.acp._dispatch_parts.tool_result_events import _mcp_content_text
from kiro_crew.acp_backends import ACP_BACKEND_CLAUDE, ACP_BACKEND_KAS, ACP_BACKEND_KIRO
from kiro_crew.computer_use import inline_image, live_source, screencast
from kiro_crew.computer_use.inline_image import (
    INLINE_ATTACHED_NOTE,
    INLINE_WITHHELD_WARNING,
    WITHHELD_REASONS,
    InlineFacts,
)
from kiro_crew.computer_use.types import (
    ERROR_PREFIX,
    SCREENSHOT_DIR_NAME,
    TOOL_CLICK,
    TOOL_GET_STATE,
)
from kiro_crew.dashboard.handlers import computer_use as cu_api
from kiro_crew.dashboard.handlers import computer_use_inline
from kiro_crew.imaging import MAX_IMAGE_B64_BYTES
from kiro_crew.platform import governance_profiles as gp
from kiro_crew.testing.fake_computer_use import FAKE_FILES_APP, FAKE_JPEG_BYTES
from kiro_crew.testing.wait import async_wait_until, default_timeout
from kiro_crew.validation import TextWithImage, build_tool_response

_FAKE_B64 = base64.b64encode(FAKE_JPEG_BYTES).decode("ascii")
_TOKEN = "t" * 64


#: The ``client`` of the provider the fake session map holds, which a running chat
#: turn publishes on its slot as ``_acp_client``.
_LIVE_CLIENT = object()


def _wrapped(runtime: object) -> object:
    """The shape the live session map holds: an ``AcpProvider`` over its session provider."""
    from kiro_crew.acp.session_provider import AcpSessionProvider
    from kiro_crew.providers.acp import AcpProvider

    inner = AcpSessionProvider.__new__(AcpSessionProvider)
    inner._runtime = runtime  # type: ignore[assignment]
    outer = AcpProvider.__new__(AcpProvider)
    outer._client = inner  # type: ignore[assignment]
    return outer


class _Sessions:
    """The session manager's two reads the route makes, over one live runtime."""

    def __init__(self, runtime: object, agent: str = "kirocrew", *, wrapped: bool = False) -> None:
        if runtime is None:
            self._provider: object = None
        elif wrapped:
            self._provider = _wrapped(runtime)
        else:
            self._provider = SimpleNamespace(_runtime=runtime, client=_LIVE_CLIENT)
        self._agent = agent
        self.asked: list[str] = []

    @property
    def live_client(self) -> object:
        """The ``client`` a turn that claimed this session publishes on its slot."""
        return getattr(self._provider, "client", None)

    def get_provider(self, key: str) -> object:
        self.asked.append(key)
        return self._provider

    def get_agent(self, key: str) -> str:
        return self._agent


def _runtime(backend: str = ACP_BACKEND_KAS, image: bool = True) -> SimpleNamespace:
    return SimpleNamespace(acp_backend=backend, supports_image_prompt=image)


def _slot(
    key: str = "main",
    *,
    agent: "str | None" = "kirocrew",
    app: "str | None" = "",
    turn: str = "running",
    client: object = _LIVE_CLIENT,
) -> object:
    """A dashboard chat slot as the route reads it: ``key`` gives ``dashboard:<key>``.

    *turn* is its own chat turn on that key: ``running`` (claimed the session, as
    during the turn whose tool call this is, and published *client*), ``queued``
    (still waiting for the session) or ``idle``.
    """
    session = key if key.startswith("dashboard:") else f"dashboard:{key}"
    return SimpleNamespace(
        key=key,
        linked_session_key="",
        agent=agent,
        _app=app,
        _active_turn_session_key="" if turn == "idle" else session,
        _acp_client=client if turn == "running" else None,
    )


#: The slots of a dashboard whose one chat runs on ``_SESSION`` as ``kirocrew``.
_MAIN_SLOT = {"main": _slot()}


@pytest.fixture(autouse=True)
def _macos_host(_floor_monkeypatch: pytest.MonkeyPatch) -> None:
    _floor_monkeypatch.setattr(platform_compat, "IS_MACOS", True)


def _app(sessions: object, *, verified: bool, slots: "dict[str, object]") -> web.Application:
    @web.middleware
    async def _peer(request: web.Request, handler):
        # Stands in for ``_verify_unix_peer``: the kernel-verified declared key.
        if verified:
            request["peer_verified"] = True
        return await handler(request)

    app = web.Application(middlewares=[_grant_internal_auth, _peer])
    app["state"] = SimpleNamespace(owner_id="", sessions=sessions, _slots=slots)
    app.router.add_post("/api/computer-use/invoke", cu_api.api_computer_use_invoke)
    return app


async def _post_recorded(
    sessions: object,
    *,
    verified: bool = True,
    header: "str | None" = _SESSION,
    token: "str | None" = None,
    body_key: str = _SESSION,
    args: "dict[str, Any] | None" = None,
    body_extra: "dict[str, Any] | None" = None,
    slots: "dict[str, object] | None" = None,
) -> "tuple[dict, list[dict]]":
    """The invoke reply and the SEL tool-invocation records the dispatcher wrote."""
    call_args = {"app": FAKE_FILES_APP.name, "inline": True} if args is None else args
    headers = {} if header is None else {"X-Session-Key": header}
    if token is not None:
        headers["X-Session-Token"] = token
    body = {"tool": TOOL_GET_STATE, "args": call_args, "session_key": body_key}
    server = _app(sessions, verified=verified, slots=_MAIN_SLOT if slots is None else slots)
    with patch("kiro_crew.computer_use.tools.sel") as factory:
        recorder = MagicMock()
        factory.return_value = recorder
        async with TestClient(TestServer(server)) as client:
            resp = await client.post(
                "/api/computer-use/invoke", json={**body, **(body_extra or {})}, headers=headers
            )
            assert resp.status == 200
            reply = await resp.json()
    return reply, [call.kwargs for call in recorder.log_tool_invocation.call_args_list]


async def _post(sessions: object, **kwargs: Any) -> dict:
    return (await _post_recorded(sessions, **kwargs))[0]


def _allowed_metadata(rows: list[dict]) -> list[object]:
    return [row["metadata"] for row in rows if row["outcome"] == "allowed"]


def _warning(reason: str) -> str:
    return INLINE_WITHHELD_WARNING.format(reason=WITHHELD_REASONS[reason])


def _assert_withheld(reply: dict, rows: list[dict], reason: str) -> None:
    assert set(reply) == {"text"}
    assert reply["text"].endswith(_warning(reason))
    assert _allowed_metadata(rows) == [{"inline": f"withheld:{reason}"}]


@pytest.fixture(name="signed_tokens")
def signed_tokens_fixture(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A real token -> key mapping store under a tmp dir, signed with a test root.

    ``publish_session_token`` and ``verify_session_token`` run as in the gateway; only
    where the mappings live and the SEL trust root they are signed with are fixed.
    """
    cfg = tmp_path / "token-cfg"
    cfg.mkdir()
    monkeypatch.setattr(session_token_sig, "config_dir", lambda: cfg)
    monkeypatch.setattr(session_token_sig, "_load_hmac_key", lambda: b"K" * 32)


# ── the route ──


@pytest.mark.asyncio
async def test_a_verified_kas_session_gets_the_image_member(keystone: Path, fake_backend):
    _enable(keystone)
    reply, rows = await _post_recorded(_Sessions(_runtime()))
    assert reply["image"] == {"data": _FAKE_B64, "mimeType": "image/jpeg"}
    assert reply["text"].endswith(INLINE_ATTACHED_NOTE)
    assert "Screenshot:" in reply["text"]
    assert _allowed_metadata(rows) == [{"inline": "attached"}]


@pytest.mark.asyncio
async def test_a_token_attested_session_gets_the_image_without_peer_verified(
    keystone: Path, fake_backend, signed_tokens
):
    """The second proof of condition 3: a signed token naming the declared key."""
    _enable(keystone)
    session_token_sig.publish_session_token(_TOKEN, _SESSION)
    assert session_token_sig.verify_session_token(_TOKEN) == _SESSION
    reply, rows = await _post_recorded(_Sessions(_runtime()), verified=False, token=_TOKEN)
    assert reply["image"] == {"data": _FAKE_B64, "mimeType": "image/jpeg"}
    assert _allowed_metadata(rows) == [{"inline": "attached"}]


@pytest.mark.asyncio
async def test_a_token_for_another_key_without_peer_verified_is_withheld_as_session(
    keystone: Path, fake_backend, signed_tokens
):
    _enable(keystone)
    session_token_sig.publish_session_token(_TOKEN, "dashboard:other")
    reply, rows = await _post_recorded(_Sessions(_runtime()), verified=False, token=_TOKEN)
    _assert_withheld(reply, rows, inline_image.WITHHELD_SESSION)


@pytest.mark.asyncio
async def test_a_real_provider_wrapper_is_read_through_its_session_provider(
    keystone: Path, fake_backend
):
    """The session map holds ``AcpProvider``, whose runtime is on ``client._runtime``."""
    _enable(keystone)
    sessions = _Sessions(_runtime(), wrapped=True)
    reply = await _post(sessions, slots={"main": _slot(client=sessions.live_client)})
    assert reply["image"] == {"data": _FAKE_B64, "mimeType": "image/jpeg"}
    kiro = _Sessions(_runtime(ACP_BACKEND_KIRO), wrapped=True)
    withheld, rows = await _post_recorded(kiro, slots={"main": _slot(client=kiro.live_client)})
    _assert_withheld(withheld, rows, inline_image.WITHHELD_HARNESS)


@pytest.mark.asyncio
async def test_without_inline_the_reply_is_text_alone_and_no_fact_is_read(
    keystone: Path, fake_backend
):
    _enable(keystone)
    sessions = _Sessions(_runtime())
    reply = await _post(sessions, args={"app": FAKE_FILES_APP.name, "screenshot": True})
    assert set(reply) == {"text"}
    assert sessions.asked == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("verified", "header", "body_key"),
    [
        (False, _SESSION, _SESSION),
        (True, None, "unresolved:4242"),
    ],
    ids=["neither-proof", "unresolved-key"],
)
async def test_an_unverified_session_is_withheld_as_session(
    keystone: Path, fake_backend, verified, header, body_key
):
    _enable(keystone)
    reply, rows = await _post_recorded(
        _Sessions(_runtime()), verified=verified, header=header, body_key=body_key
    )
    _assert_withheld(reply, rows, inline_image.WITHHELD_SESSION)


@pytest.mark.asyncio
@pytest.mark.parametrize("header", [None, "dashboard:other"], ids=["no-header", "header-differs"])
async def test_a_body_key_the_header_does_not_name_is_refused_before_any_facts(
    keystone: Path, fake_backend, header
):
    """The route refuses it (403 ``session_key_mismatch``), so no image can be decided."""
    _enable(keystone)
    sessions = _Sessions(_runtime())
    headers = {} if header is None else {"X-Session-Key": header}
    body = {
        "tool": TOOL_GET_STATE,
        "args": {"app": FAKE_FILES_APP.name, "inline": True},
        "session_key": _SESSION,
    }
    server = _app(sessions, verified=True, slots=_MAIN_SLOT)
    async with TestClient(TestServer(server)) as client:
        resp = await client.post("/api/computer-use/invoke", json=body, headers=headers)
        assert resp.status == 403
        reply = await resp.json()
    assert reply["code"] == "session_key_mismatch" and "image" not in reply
    assert sessions.asked == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("runtime", "reason"),
    [
        (None, inline_image.WITHHELD_HARNESS),
        (_runtime(ACP_BACKEND_KIRO), inline_image.WITHHELD_HARNESS),
        (_runtime(ACP_BACKEND_CLAUDE), inline_image.WITHHELD_HARNESS),
        (_runtime(ACP_BACKEND_KAS, image=False), inline_image.WITHHELD_IMAGE_SUPPORT),
    ],
    ids=["no-live-runtime", "kiro-cli", "claude", "no-image-support"],
)
async def test_the_live_runtime_decides_harness_and_image_support(
    keystone: Path, fake_backend, runtime, reason
):
    _enable(keystone)
    reply, rows = await _post_recorded(_Sessions(runtime))
    _assert_withheld(reply, rows, reason)


@pytest.mark.asyncio
async def test_the_facts_come_from_the_gateway_not_the_body(home: Path, monkeypatch):
    seen: dict = {}

    def _fake_dispatch(tool_name, args, *, session_key, inline_facts=None, **_kw):
        seen["facts"] = inline_facts
        return "ok"

    monkeypatch.setattr("kiro_crew.computer_use.tools.dispatch_tool", _fake_dispatch)
    await _post(
        _Sessions(_runtime(), agent="session-manager-agent"),
        body_extra={"agent": "kirocrew", "app": "notes"},
        slots={"main": _slot(agent="researcher", app="research-app")},
    )
    assert seen["facts"] == InlineFacts(
        session_key=_SESSION,
        macos_host=True,
        acp_backend=ACP_BACKEND_KAS,
        supports_image_prompt=True,
        agent="researcher",
        app="research-app",
    )


@pytest.mark.asyncio
async def test_an_unreadable_session_manager_fails_closed(home: Path, monkeypatch):
    seen: dict = {}

    def _fake_dispatch(tool_name, args, *, session_key, inline_facts=None, **_kw):
        seen["facts"] = inline_facts
        return "ok"

    broken = MagicMock()
    broken.get_provider.side_effect = RuntimeError("map torn down")
    broken.get_agent.side_effect = RuntimeError("map torn down")
    monkeypatch.setattr("kiro_crew.computer_use.tools.dispatch_tool", _fake_dispatch)
    await _post(broken)
    facts = seen["facts"]
    assert facts.acp_backend is None and facts.supports_image_prompt is False
    # The slot's turn cannot be tied to the live session, so it is no record, and
    # the session manager's agent is never asked for in its place.
    assert (facts.agent, facts.app) == (None, None)
    broken.get_agent.assert_not_called()


# ── condition 4 on the route: the host platform ──


@pytest.mark.asyncio
async def test_a_host_other_than_macos_is_withheld_as_platform(
    keystone: Path, fake_backend, monkeypatch: pytest.MonkeyPatch
):
    _enable(keystone)
    monkeypatch.setattr(platform_compat, "IS_MACOS", False)
    reply, rows = await _post_recorded(_Sessions(_runtime()))
    _assert_withheld(reply, rows, inline_image.WITHHELD_PLATFORM)


# ── condition 6 on the route: the gate's identity, from the chat slot ──


def _spool_read_deny_bound_to(profiles_dir: Path, bind_type: str, bind_id: str) -> None:
    """A governance profile bound to one app or task that denies reading the spool."""
    name = f"{bind_type}-{bind_id}"
    (profiles_dir / f"{name}.json").write_text(
        json.dumps(
            {
                "name": name,
                "bind": {"type": bind_type, "id": bind_id},
                "filesystem": {"read": {"mode": "deny", "deny": [f"**/{SCREENSHOT_DIR_NAME}/**"]}},
            }
        ),
        encoding="utf-8",
    )
    gp.reset_store()


@pytest.mark.asyncio
async def test_a_spool_read_deny_bound_to_the_slots_app_withholds_as_governance(
    keystone: Path, fake_backend, profiles_dir: Path
):
    """The app is the slot's, as the gate gets it; the body's app plays no part."""
    _enable(keystone)
    _spool_read_deny_bound_to(profiles_dir, "app", "notes")
    reply, rows = await _post_recorded(
        _Sessions(_runtime()), slots={"main": _slot(app="notes")}, body_extra={"app": ""}
    )
    _assert_withheld(reply, rows, inline_image.WITHHELD_GOVERNANCE)

    attached, rows = await _post_recorded(
        _Sessions(_runtime()), slots={"main": _slot(app="")}, body_extra={"app": "notes"}
    )
    assert attached["image"] == {"data": _FAKE_B64, "mimeType": "image/jpeg"}
    assert _allowed_metadata(rows) == [{"inline": "attached"}]


@pytest.mark.asyncio
async def test_a_spool_read_deny_bound_to_the_slots_agent_withholds_as_governance(
    keystone: Path, fake_backend, profiles_dir: Path
):
    """The agent's task profile binds for the slot's agent, whatever the session
    manager or the body says."""
    _enable(keystone)
    _spool_read_deny_bound_to(profiles_dir, "task", "researcher")
    reply, rows = await _post_recorded(
        _Sessions(_runtime(), agent="kirocrew"),
        slots={"main": _slot(agent="researcher")},
        body_extra={"agent": "kirocrew"},
    )
    _assert_withheld(reply, rows, inline_image.WITHHELD_GOVERNANCE)

    attached, rows = await _post_recorded(
        _Sessions(_runtime(), agent="researcher"),
        slots={"main": _slot(agent="kirocrew")},
        body_extra={"agent": "researcher"},
    )
    assert attached["image"] == {"data": _FAKE_B64, "mimeType": "image/jpeg"}
    assert _allowed_metadata(rows) == [{"inline": "attached"}]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("key", "slots"),
    [("cron:nightly-report", _MAIN_SLOT), (_SESSION, {})],
    ids=["cron-key-beside-a-chat", "no-chat-slot"],
)
async def test_a_session_no_chat_slot_holds_is_withheld_as_governance(
    keystone: Path, fake_backend, profiles_dir: Path, key: str, slots: dict
):
    """No recorded identity: attested, live KAS, no policy, and still no image."""
    _enable(keystone)
    reply, rows = await _post_recorded(_Sessions(_runtime()), header=key, body_key=key, slots=slots)
    _assert_withheld(reply, rows, inline_image.WITHHELD_GOVERNANCE)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "slot",
    [_slot(app=""), _slot(app=None), _slot(agent=None)],
    ids=["app-empty", "app-unset", "agent-unset"],
)
async def test_an_empty_agent_or_app_in_a_slot_is_judged_not_missing(
    keystone: Path, fake_backend, profiles_dir: Path, slot: object
):
    """An unset field is ``""`` to the gate (``or ""``), a value the check judges."""
    _enable(keystone)
    reply, rows = await _post_recorded(_Sessions(_runtime()), slots={"main": slot})
    assert reply["image"] == {"data": _FAKE_B64, "mimeType": "image/jpeg"}
    assert _allowed_metadata(rows) == [{"inline": "attached"}]


@pytest.mark.asyncio
async def test_slots_on_one_key_naming_different_identities_are_withheld_as_governance(
    keystone: Path, fake_backend, profiles_dir: Path
):
    """The call cannot be tied to one of them, so neither identity is used.

    ``main`` and ``dashboard:main`` are two unlinked slot keys on one session key.
    """
    _enable(keystone)
    twin = _slot(_SESSION, agent="researcher")
    reply, rows = await _post_recorded(_Sessions(_runtime()), slots={"main": _slot(), "twin": twin})
    _assert_withheld(reply, rows, inline_image.WITHHELD_GOVERNANCE)

    same = _slot(_SESSION, agent="kirocrew")
    attached = await _post(_Sessions(_runtime()), slots={"main": _slot(), "twin": same})
    assert attached["image"] == {"data": _FAKE_B64, "mimeType": "image/jpeg"}


def _slot_running_on(key: str) -> object:
    """Slot ``main``, whose own turn holds the session of *key*, not ``dashboard:main``."""
    slot = _slot()
    slot._active_turn_session_key = key
    return slot


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "slot",
    [
        _slot(turn="idle"),
        _slot(turn="queued"),
        _slot_running_on("dashboard:other"),
        _slot(client=object()),
    ],
    ids=["idle", "queued", "turn-on-another-key", "session-reset-under-it"],
)
async def test_an_unlinked_slot_whose_own_turn_does_not_hold_the_session_is_no_record(
    keystone: Path, fake_backend, profiles_dir: Path, slot: object
):
    """Another surface's turn holds the key: a Slack thread that belongs to this
    chat runs on ``dashboard:main`` while the tab, reopened, is idle, still waits
    for the session, or runs a turn elsewhere. The Slack gate was given its channel
    agent, not the tab's. ``session-reset-under-it`` is a running turn whose session
    a reset popped: the map holds a successor provider (another client), which the
    reset's woken waiter, the Slack turn, now runs on."""
    _enable(keystone)
    reply, rows = await _post_recorded(_Sessions(_runtime()), slots={"main": slot})
    _assert_withheld(reply, rows, inline_image.WITHHELD_GOVERNANCE)


@pytest.mark.asyncio
async def test_only_the_slot_whose_turn_holds_the_session_names_the_identity(
    keystone: Path, fake_backend, profiles_dir: Path
):
    """An idle twin on the key does not decide: a deny bound to its agent leaves
    the running chat's call attached, and one bound to the running chat's withholds."""
    _enable(keystone)
    slots = {
        "main": _slot(agent="kirocrew"),
        "twin": _slot(_SESSION, agent="researcher", turn="idle"),
    }
    _spool_read_deny_bound_to(profiles_dir, "task", "researcher")
    attached, rows = await _post_recorded(_Sessions(_runtime()), slots=slots)
    assert attached["image"] == {"data": _FAKE_B64, "mimeType": "image/jpeg"}
    assert _allowed_metadata(rows) == [{"inline": "attached"}]

    _spool_read_deny_bound_to(profiles_dir, "task", "kirocrew")
    reply, rows = await _post_recorded(_Sessions(_runtime()), slots=slots)
    _assert_withheld(reply, rows, inline_image.WITHHELD_GOVERNANCE)


def test_a_session_map_that_exposes_no_client_ties_no_slot_to_the_session():
    """With no live client to compare, an unpublished ``None`` is not a match."""
    state = SimpleNamespace(_slots={"main": _slot(turn="queued")})
    assert computer_use_inline._gate_identity(state, _SESSION, None) == (None, None)


def _linked_slot(key: str, link: str, *, agent: str = "kirocrew") -> object:
    """A tab that shows another surface's session, as ``cron_inject`` builds one."""
    return SimpleNamespace(key=key, linked_session_key=link, agent=agent, _app="")


_CRON_KEY = "cron:nightly-report"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("key", "slots"),
    [
        (_CRON_KEY, {"cron-nightly-report": _linked_slot("cron-nightly-report", _CRON_KEY)}),
        (
            _CRON_KEY,
            {
                "main": _slot(),
                "cron-nightly-report": _linked_slot(
                    "cron-nightly-report", _CRON_KEY, agent="m_0123"
                ),
            },
        ),
        (_SESSION, {"main": _slot(), "twin": _linked_slot("twin", _SESSION)}),
        ("slack:1700000000.000100", {"t": _linked_slot("t", "slack:1700000000.000100")}),
    ],
    ids=["cron-tab", "cron-tab-member-id-beside-a-chat", "linked-twin-same-identity", "channel"],
)
async def test_a_key_a_linked_slot_holds_is_withheld_as_governance(
    keystone: Path, fake_backend, profiles_dir: Path, key: str, slots: dict
):
    """A linked tab's ``agent`` is not the identity its surface hands the gate.

    A cron job's gate gets the Bot's alias (``cap.gate_agent``) while its tab holds
    the persisted member id, so the tab is no record. Attested, live KAS, no policy,
    an identity the tab names, and still no image.
    """
    _enable(keystone)
    reply, rows = await _post_recorded(_Sessions(_runtime()), header=key, body_key=key, slots=slots)
    _assert_withheld(reply, rows, inline_image.WITHHELD_GOVERNANCE)


@pytest.mark.asyncio
async def test_a_call_the_next_prompt_passes_while_it_is_attested_keeps_its_own_turn(
    home: Path, monkeypatch: pytest.MonkeyPatch
):
    """The route reads the call's turn before the attestation leaves the event loop.

    A stop and a new prompt may pass the call there, as they may while it waits for a
    worker. Its dispatch then runs under the turn the gateway accepted it in, which
    the registry's fence treats as late: it opens nothing in the turn that came since.
    """
    registry = live_source.DrivingRegistry(clock=lambda: 500.0)
    monkeypatch.setattr(live_source, "_shared_driving", registry)
    attesting, go_on = threading.Event(), threading.Event()
    ran_under: list[object] = []

    def attested(_request: object, _key: str) -> bool:
        attesting.set()
        assert go_on.wait(default_timeout())
        return True

    def dispatch(_tool: str, _args: object, **_: object) -> str:
        ran_under.append(screencast.active_turn())
        return "ok"

    monkeypatch.setattr(computer_use_inline, "session_key_is_attested", attested)
    monkeypatch.setattr("kiro_crew.computer_use.tools.dispatch_tool", dispatch)
    live_source.prompt_began(_SESSION)
    accepted = registry.turn_of(_SESSION)
    body = {
        "tool": TOOL_GET_STATE,
        "args": {"app": FAKE_FILES_APP.name, "inline": True},
        "session_key": _SESSION,
    }
    server = _app(_Sessions(_runtime()), verified=True, slots=_MAIN_SLOT)
    async with TestClient(TestServer(server)) as client:
        late = asyncio.ensure_future(
            client.post("/api/computer-use/invoke", json=body, headers={"X-Session-Key": _SESSION})
        )
        await async_wait_until(attesting.is_set)
        live_source.prompt_began(_SESSION)
        go_on.set()
        assert (await late).status == 200
    assert ran_under == [accepted]
    assert registry.turn_of(_SESSION) > accepted
    view = registry.view(_SESSION)
    assert (view.target, view.turn_open, view.in_flight) == (None, False, 0)


# ── the shim ──


_INLINE_ARGS = {"app": "Finder", "inline": True}
_IMAGE = {"data": _FAKE_B64, "mimeType": "image/jpeg"}


def _shim_reply(payload: dict, *, tool: str = TOOL_GET_STATE, args: dict | None = None) -> str:
    call_args = dict(_INLINE_ARGS if args is None else args)
    with patch.object(mcp_computer.enable_state, "is_enabled", return_value=True):
        with patch.object(mcp_computer, "_invoke", return_value=payload):
            return mcp_computer._call_tool_inner(tool, call_args)


@pytest.mark.parametrize("mime", ["image/jpeg", "image/png"])
def test_the_shim_rebuilds_a_well_formed_image_member(mime):
    reply = _shim_reply({"text": "tree", "image": {"data": _FAKE_B64, "mimeType": mime}})
    assert isinstance(reply, TextWithImage)
    assert str(reply) == "tree"
    assert reply.image == (_FAKE_B64, mime)


@pytest.mark.parametrize(
    "member",
    [
        None,
        "AAAA",
        {"mimeType": "image/jpeg"},
        {"data": "", "mimeType": "image/jpeg"},
        {"data": 7, "mimeType": "image/jpeg"},
        {"data": _FAKE_B64},
        {"data": _FAKE_B64, "mimeType": "image/svg+xml"},
        {"data": _FAKE_B64, "mimeType": 3},
    ],
    ids=[
        "null",
        "string",
        "no-data",
        "empty-data",
        "data-not-string",
        "no-mime",
        "svg",
        "mime-not-string",
    ],
)
def test_the_shim_relays_text_alone_for_a_malformed_member(member):
    reply = _shim_reply({"text": "tree", "image": member})
    assert type(reply) is str and reply == "tree"


def test_a_reply_without_a_member_is_plain_text():
    reply = _shim_reply({"text": "tree"})
    assert type(reply) is str and reply == "tree"


@pytest.mark.parametrize(
    ("tool", "args"),
    [
        (TOOL_CLICK, {"app": "Finder", "element_index": 3, "inline": True}),
        (TOOL_GET_STATE, {"app": "Finder"}),
        (TOOL_GET_STATE, {"app": "Finder", "inline": False}),
    ],
    ids=["other-tool", "no-inline", "inline-false"],
)
def test_the_shim_drops_a_member_on_a_call_that_did_not_ask_for_one(tool, args):
    """Only ``computer_get_state`` with ``inline`` set to True can carry an image."""
    reply = _shim_reply({"text": "tree", "image": _IMAGE}, tool=tool, args=args)
    assert type(reply) is str and reply == "tree"


def test_the_shim_drops_a_member_beside_a_refusal():
    reply = _shim_reply({"text": f"{ERROR_PREFIX}refused", "image": _IMAGE})
    assert type(reply) is str and reply == f"{ERROR_PREFIX}refused"


def test_the_shim_accepts_data_at_the_inline_size_limit_and_drops_it_just_above():
    """The bound is the gateway's own fit, ``imaging.MAX_IMAGE_B64_BYTES`` characters.

    One base64 quantum (4 characters) over is the smallest still-valid base64 past it,
    so only the length check can refuse it.
    """
    at_limit = "AAAA" * (MAX_IMAGE_B64_BYTES // 4)
    assert len(at_limit) == MAX_IMAGE_B64_BYTES
    reply = _shim_reply({"text": "tree", "image": {"data": at_limit, "mimeType": "image/jpeg"}})
    assert isinstance(reply, TextWithImage) and reply.image == (at_limit, "image/jpeg")

    over = at_limit + "AAAA"
    reply = _shim_reply({"text": "tree", "image": {"data": over, "mimeType": "image/jpeg"}})
    assert type(reply) is str and reply == "tree"


@pytest.mark.parametrize(
    "data",
    ["not base64!", f"{_FAKE_B64[:8]}\n{_FAKE_B64[8:]}", "AAA", "ÿØÿà"],
    ids=["alphabet", "newline", "bad-padding", "non-ascii"],
)
def test_the_shim_drops_data_that_is_not_strict_base64(data):
    reply = _shim_reply({"text": "tree", "image": {"data": data, "mimeType": "image/jpeg"}})
    assert type(reply) is str and reply == "tree"


@pytest.mark.parametrize("mime", ["image/gif", "image/webp", "text/plain", "IMAGE/JPEG"])
def test_the_shim_drops_a_member_naming_another_mime(mime):
    reply = _shim_reply({"text": "tree", "image": {"data": _FAKE_B64, "mimeType": mime}})
    assert type(reply) is str and reply == "tree"


def test_the_rebuilt_answer_frames_text_then_image_and_audits_as_text():
    payload = {"text": "tree", "image": {"data": _FAKE_B64, "mimeType": "image/jpeg"}}
    with patch("kiro_crew.mcp_shared.sel") as factory:
        recorder = MagicMock()
        factory.return_value = recorder
        with patch.object(mcp_computer.enable_state, "is_enabled", return_value=True):
            with patch.object(mcp_computer, "_invoke", return_value=payload):
                answer = mcp_computer._call_tool(TOOL_GET_STATE, dict(_INLINE_ARGS))
    assert isinstance(answer, TextWithImage)
    assert recorder.log_tool_invocation.call_args.kwargs["outcome"] == "completed"
    frame = build_tool_response(answer)
    assert frame["content"] == [
        {"type": "text", "text": "tree"},
        {"type": "image", "data": _FAKE_B64, "mimeType": "image/jpeg"},
    ]
    # The dashboard's transcript row keeps the text and drops the base64.
    assert _mcp_content_text(frame) == "tree"
