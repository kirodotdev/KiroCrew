"""The inline image's two hops: the invoke route's facts and reply, and the shim's rebuild.

Contract:

* ``POST /api/computer-use/invoke`` builds ``InlineFacts`` only for a call that sets
  ``inline: true`` on a request whose declared ``X-Session-Key`` equals the body's
  ``session_key`` and which the transport attests for that key: the middleware's
  ``peer_verified``, or an ``X-Session-Token`` that verifies to the key. Harness,
  image support, agent and app come from the gateway's state for that key, never the
  body. A ``TextWithImage`` answer adds ``"image": {"data", "mimeType"}`` to the
  reply; every other reply is ``{"text": ...}`` alone, and every withheld call's one
  allowed SEL record names its reason.
* ``mcp_computer._call_tool_inner`` returns a ``TextWithImage`` for a well-formed
  ``image`` member (non-empty string data, ``image/jpeg`` or ``image/png``) and the
  plain text otherwise, and ``build_tool_response`` frames it as a text block then an
  image block. The transcript row reads the text alone.
"""

from __future__ import annotations

import base64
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

from kiro_crew import mcp_computer, session_token_sig
from kiro_crew.acp._dispatch_parts.tool_result_events import _mcp_content_text
from kiro_crew.acp_backends import ACP_BACKEND_CLAUDE, ACP_BACKEND_KAS, ACP_BACKEND_KIRO
from kiro_crew.computer_use import inline_image
from kiro_crew.computer_use.inline_image import (
    INLINE_ATTACHED_NOTE,
    INLINE_WITHHELD_WARNING,
    WITHHELD_REASONS,
    InlineFacts,
)
from kiro_crew.computer_use.types import TOOL_GET_STATE
from kiro_crew.dashboard.handlers import computer_use as cu_api
from kiro_crew.testing.fake_computer_use import FAKE_FILES_APP, FAKE_JPEG_BYTES
from kiro_crew.validation import TextWithImage, build_tool_response

_FAKE_B64 = base64.b64encode(FAKE_JPEG_BYTES).decode("ascii")
_TOKEN = "t" * 64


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
            self._provider = SimpleNamespace(_runtime=runtime)
        self._agent = agent
        self.asked: list[str] = []

    def get_provider(self, key: str) -> object:
        self.asked.append(key)
        return self._provider

    def get_agent(self, key: str) -> str:
        return self._agent


def _runtime(backend: str = ACP_BACKEND_KAS, image: bool = True) -> SimpleNamespace:
    return SimpleNamespace(acp_backend=backend, supports_image_prompt=image)


def _app(sessions: object, *, verified: bool) -> web.Application:
    @web.middleware
    async def _peer(request: web.Request, handler):
        # Stands in for ``_verify_unix_peer``: the kernel-verified declared key.
        if verified:
            request["peer_verified"] = True
        return await handler(request)

    app = web.Application(middlewares=[_grant_internal_auth, _peer])
    app["state"] = SimpleNamespace(owner_id="", sessions=sessions, _slots={})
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
) -> "tuple[dict, list[dict]]":
    """The invoke reply and the SEL tool-invocation records the dispatcher wrote."""
    call_args = {"app": FAKE_FILES_APP.name, "inline": True} if args is None else args
    headers = {} if header is None else {"X-Session-Key": header}
    if token is not None:
        headers["X-Session-Token"] = token
    body = {"tool": TOOL_GET_STATE, "args": call_args, "session_key": body_key}
    with patch("kiro_crew.computer_use.tools.sel") as factory:
        recorder = MagicMock()
        factory.return_value = recorder
        async with TestClient(TestServer(_app(sessions, verified=verified))) as client:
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
    reply = await _post(_Sessions(_runtime(), wrapped=True))
    assert reply["image"] == {"data": _FAKE_B64, "mimeType": "image/jpeg"}
    withheld, rows = await _post_recorded(_Sessions(_runtime(ACP_BACKEND_KIRO), wrapped=True))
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
        (True, None, _SESSION),
        (True, "dashboard:other", _SESSION),
        (True, None, "unresolved:4242"),
    ],
    ids=["neither-proof", "no-header", "header-differs", "unresolved-key"],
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
        _Sessions(_runtime(), agent="researcher"),
        body_extra={"agent": "kirocrew", "app": "notes"},
    )
    assert seen["facts"] == InlineFacts(
        session_key=_SESSION,
        acp_backend=ACP_BACKEND_KAS,
        supports_image_prompt=True,
        agent="researcher",
        app="",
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
    assert facts.agent is None


# ── the shim ──


def _shim_reply(payload: dict) -> str:
    with patch.object(mcp_computer.enable_state, "is_enabled", return_value=True):
        with patch.object(mcp_computer, "_invoke", return_value=payload):
            return mcp_computer._call_tool_inner(TOOL_GET_STATE, {"app": "Finder"})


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


def test_the_rebuilt_answer_frames_text_then_image_and_audits_as_text():
    payload = {"text": "tree", "image": {"data": _FAKE_B64, "mimeType": "image/jpeg"}}
    with patch("kiro_crew.mcp_shared_calls.sel") as factory:
        recorder = MagicMock()
        factory.return_value = recorder
        with patch.object(mcp_computer.enable_state, "is_enabled", return_value=True):
            with patch.object(mcp_computer, "_invoke", return_value=payload):
                answer = mcp_computer._call_tool(TOOL_GET_STATE, {"app": "Finder"})
    assert isinstance(answer, TextWithImage)
    assert recorder.log_tool_invocation.call_args.kwargs["outcome"] == "completed"
    frame = build_tool_response(answer)
    assert frame["content"] == [
        {"type": "text", "text": "tree"},
        {"type": "image", "data": _FAKE_B64, "mimeType": "image/jpeg"},
    ]
    # The dashboard's transcript row keeps the text and drops the base64.
    assert _mcp_content_text(frame) == "tree"
