"""``ctx.pods.api`` turns YOLO on for a whole pod through the pod's real routes.

What is pinned: on a fresh pod home, with YOLO off in its Settings (the default),
``POST /api/chat/mode`` with ``yolo`` is refused by the pod itself (``yolo_off``); the
seam's ``POST /api/chat/yolo-scope`` with ``gateway`` reaches the pod's real
``mode_scope.api_yolo_scope`` and arms the real gateway grant, after which a chat's
tool call is one the pod answers itself (``_session_auto_approves``); and every other
scope value is refused by the seam with nothing sent. The pod's handlers run for real;
only the transport between the seam and the pod (``runtime.pod_api``) is replaced by a
call into the handler with the body the seam sent, as the owner the pod sees.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from aiohttp.test_utils import make_mocked_request
from test_chat_yolo import home  # noqa: F401 -- home is a fixture

from kiro_crew import safety_override as so
from kiro_crew.apps import pods_sdk as pods
from kiro_crew.dashboard import chat_runner  # noqa: F401 -- wires the turn modules' globals
from kiro_crew.dashboard import chat_yolo, mode_scope
from kiro_crew.dashboard.chat_api import slot_approval
from kiro_crew.dashboard.chat_turn.decisions_hooks import _session_auto_approves
from kiro_crew.pod import runtime as rt
from kiro_crew.pod.config import PodConfig
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

APP = "pod-app"
POD = "wt"


@pytest.fixture()
def pod(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> SimpleNamespace:
    """A pinned pod whose API is the real mode routes, as its owner sees them."""
    monkeypatch.setenv("KIROCREW_POD_ROOT", str(tmp_path / "pods"))
    monkeypatch.setenv("KIROCREW_POD_ENV_DIR", str(tmp_path / "env"))
    (tmp_path / "env").mkdir()
    checkout = tmp_path / "wts" / POD
    checkout.mkdir(parents=True)
    rt.write_env_file(PodConfig.load(), POD, {"CHECKOUT": str(checkout)})
    monkeypatch.setattr(pods, "grant_refusal", lambda _app: "")
    monkeypatch.setattr(
        "kiro_crew.sel.sel", lambda: SimpleNamespace(log_api_access=lambda **_: None)
    )
    from kiro_crew.dashboard import owner_identity
    from kiro_crew.dashboard.handlers import source_providers

    # The mode route asks the owner check's own module, the scope route its facade.
    for asked in (owner_identity, source_providers):
        monkeypatch.setattr(asked, "is_host_owner_dashboard_request", lambda _r: True)
    monkeypatch.setattr(so, "yolo_policy_permits", lambda: True)
    from chat_test_helpers import _make_state

    state = _make_state(tmp_path / "pod-home")
    seen = SimpleNamespace(state=state, sent=[], loop=None, checkout=str(checkout))
    handlers = {
        "/api/chat/mode": slot_approval.api_chat_mode,
        "/api/chat/yolo-scope": mode_scope.api_yolo_scope,
    }

    def _pod_api(cfg: Any, name: str, method: str, path: str, **kw: Any) -> tuple[int, str]:
        seen.sent.append((method, path, kw["data"]))
        request = make_mocked_request(method, path, app={"state": state})
        request["is_dashboard_user"] = True

        async def _read(_request: Any) -> tuple[dict[str, Any], None]:
            return json.loads(kw["data"] or "{}"), None

        from kiro_crew.dashboard import chat_handlers

        monkeypatch.setattr(chat_handlers, "read_bounded_json", _read)
        monkeypatch.setattr(slot_approval, "read_bounded_json", _read, raising=False)
        answer = asyncio.run_coroutine_threadsafe(handlers[path](request), seen.loop).result(
            FALLBACK_TIMEOUT_SECS
        )
        return answer.status, answer.text or ""

    monkeypatch.setattr(rt, "pod_api", _pod_api)
    return seen


def _api(pod: SimpleNamespace, path: str, body: str) -> Any:
    async def _call() -> Any:
        pod.loop = asyncio.get_running_loop()
        return await pods.AppPodsSDK(APP).api(
            POD, "POST", path, body, expected_checkout=pod.checkout
        )

    return asyncio.run(asyncio.wait_for(_call(), FALLBACK_TIMEOUT_SECS))


def test_an_agent_turns_yolo_on_for_a_fresh_pod_and_a_tool_call_needs_no_click(
    pod: SimpleNamespace,
) -> None:
    chat = pod.state.get_or_create_slot("pod-chat")
    assert chat_yolo.scope() == chat_yolo.SCOPE_OFF
    assert not _session_auto_approves(pod.state, chat)

    refused = _api(pod, "/chat/mode", '{"mode": "yolo"}')
    assert refused.status == 409 and json.loads(refused.body)["code"] == "yolo_off"

    answer = _api(pod, "/chat/yolo-scope", '{"scope": "gateway"}')
    assert answer.status == 200, answer.body
    assert json.loads(answer.body) == {"ok": True, "scope": chat_yolo.SCOPE_GATEWAY}
    assert so.safety_override().has_grant()
    assert _session_auto_approves(pod.state, chat)


@pytest.mark.parametrize(
    "body",
    [
        '{"scope": "off"}',
        '{"scope": "chat"}',
        '{"scope": "all"}',
        "{}",
        '{"scope": "gateway", "x": "1"}',
    ],
)
def test_every_other_scope_is_refused_with_nothing_sent(pod: SimpleNamespace, body: str) -> None:
    with pytest.raises(pods.AppPodRefused) as caught:
        _api(pod, "/chat/yolo-scope", body)
    assert caught.value.code == pods.WRITE_NOT_ALLOWED
    assert pod.sent == []
    assert not so.safety_override().has_grant()
