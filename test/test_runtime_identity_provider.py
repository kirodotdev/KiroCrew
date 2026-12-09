"""The organization (identity provider) sign-in of KAS Enterprise-Managed Authorization:
it runs on a process with no session, its link is held on the runtime only while Crew's
sign-in runs, and it shares the one link slot with a server's sign-in."""

from __future__ import annotations

import asyncio

import pytest

from kiro_crew.acp import runtime_identity_provider as idp
from kiro_crew.acp.runtime import AcpRuntime
from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS
from kiro_crew.testing.wait import finished

_IDP_URL = "https://acme.okta.example.com/oauth2/v1/authorize?client_id=x"


def _capture_answers(runtime: AcpRuntime, monkeypatch) -> list[tuple]:
    answers: list[tuple] = []

    async def send_response(request_id, result):
        answers.append(("result", request_id, result))

    async def send_error(request_id, code, message):
        answers.append(("error", request_id, message))

    monkeypatch.setattr(runtime, "send_response", send_response)
    monkeypatch.setattr(runtime, "send_error", send_error)
    return answers


def _held(runtime: AcpRuntime, monkeypatch, answer=None) -> asyncio.Event:
    """Make the engine hold its signIn answer until the returned event is set."""
    gate = asyncio.Event()
    sent: list[tuple[str, dict]] = []

    async def send_and_await(method, params, timeout=0):
        sent.append((method, params))
        await gate.wait()
        if isinstance(answer, Exception):
            raise answer
        return answer if answer is not None else {"success": True}

    monkeypatch.setattr(runtime, "_send_and_await", send_and_await)
    gate.sent = sent  # type: ignore[attr-defined]
    return gate


async def _settle(runtime: AcpRuntime) -> None:
    await finished(asyncio.gather(*list(runtime._answer_tasks)), "the sign-in task")


@pytest.mark.asyncio
async def test_the_link_is_held_for_the_sign_in_crew_started(monkeypatch):
    runtime = AcpRuntime(acp_backend=ACP_BACKEND_KAS)
    replies = _capture_answers(runtime, monkeypatch)
    gate = _held(runtime, monkeypatch)

    assert runtime.begin_identity_provider_sign_in()
    await asyncio.sleep(0)
    assert gate.sent == [(idp.METHOD_KAS_IDP_SIGN_IN, {})]
    await runtime._answer_open_external_url(7, {"url": _IDP_URL, "identityProviderSignIn": True})

    assert replies == [("result", 7, {"success": True})]
    assert runtime.identity_provider_link() == _IDP_URL
    assert runtime.identity_provider_result() is None
    gate.set()
    await _settle(runtime)
    assert runtime.identity_provider_result() is True
    assert not runtime.identity_provider_sign_in_holds()


@pytest.mark.asyncio
async def test_a_link_the_engine_opens_by_itself_is_refused(monkeypatch):
    runtime = AcpRuntime(acp_backend=ACP_BACKEND_KAS)
    replies = _capture_answers(runtime, monkeypatch)

    await runtime._answer_open_external_url(7, {"url": _IDP_URL, "identityProviderSignIn": True})

    assert replies == [("error", 7, "no organization sign-in is in flight")]
    assert runtime.identity_provider_link() is None


@pytest.mark.asyncio
async def test_a_non_http_link_is_refused(monkeypatch):
    runtime = AcpRuntime(acp_backend=ACP_BACKEND_KAS)
    replies = _capture_answers(runtime, monkeypatch)
    _held(runtime, monkeypatch)
    assert runtime.begin_identity_provider_sign_in()

    await runtime._answer_open_external_url(
        7, {"url": "javascript:alert(1)", "identityProviderSignIn": True}
    )

    assert [kind for kind, _id, _msg in replies] == ["error"]
    assert runtime.identity_provider_link() is None


@pytest.mark.asyncio
@pytest.mark.parametrize("answer", [{"success": False}, RuntimeError("engine said no")])
async def test_a_sign_in_that_does_not_succeed_reads_false_and_frees_the_slot(monkeypatch, answer):
    runtime = AcpRuntime(acp_backend=ACP_BACKEND_KAS)
    gate = _held(runtime, monkeypatch, answer)
    assert runtime.begin_identity_provider_sign_in()
    gate.set()
    await _settle(runtime)
    assert runtime.identity_provider_result() is False
    assert not runtime.identity_provider_sign_in_holds()


@pytest.mark.asyncio
async def test_one_link_slot_is_shared_with_server_sign_ins(monkeypatch):
    runtime = AcpRuntime(acp_backend=ACP_BACKEND_KAS)
    runtime._session_queues["s1"] = asyncio.Queue()
    gate = _held(runtime, monkeypatch)

    assert runtime.begin_identity_provider_sign_in()
    assert not runtime.begin_identity_provider_sign_in()
    assert not runtime.begin_mcp_sign_in("s1", "remote")
    gate.set()
    await _settle(runtime)

    runtime._mcp_sign_in = ("s1", "remote")
    assert not runtime.begin_identity_provider_sign_in()


def test_keeping_mcp_on_marks_the_runtime():
    runtime = AcpRuntime(acp_backend=ACP_BACKEND_KAS)
    assert runtime._mcp_kept_on is False
    runtime.keep_mcp_on_for_identity_provider()
    assert runtime._mcp_kept_on is True
