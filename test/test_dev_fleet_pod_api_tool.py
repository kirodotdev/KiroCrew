"""The agent's pod API call and provision run.

``pod_api`` hands an agent one read of a pod it started, through the gateway's
``ctx.pods`` seam (``pods_seam``): the gateway mints the token, spends it and scrubs it,
so no credential reaches this app. What is pinned is the shape around that read: GET
and HEAD only, the checkout the seam is handed, the code and status each refusal
answers, one call per read, and the cut reply. The real seam is driven where its own
refusal is the point, and a double stands in for it elsewhere. The provision run is
pinned to answer only for its own worktree.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable
from unittest.mock import AsyncMock

import pytest
from aiohttp import web

from kiro_crew.apps import pods_sdk
from kiro_crew.apps.builtins.dev_fleet import (
    _host,
    agent_pod_api,
    agent_tools,
    pods_seam,
    repository,
)
from kiro_crew.apps.pods_sdk import AppPodFailed, AppPodRefused, PodApiAnswer
from kiro_crew.pod import runtime as rt


def _payload(response: web.Response) -> dict[str, Any]:
    return json.loads(response.body.decode())


async def _no_refusal() -> None:
    return None


class _Seam:
    """A ``ctx.pods`` double that records each read and answers it, or raises."""

    Refused = AppPodRefused
    Failed = AppPodFailed

    def __init__(self) -> None:
        self.calls: list[tuple[Any, ...]] = []
        self.answer = PodApiAnswer(200, '{"ok": true}')
        self.error: Exception | None = None

    async def api(
        self, name: str, method: str, path: str, body: Any = None, *, expected_checkout: str
    ) -> PodApiAnswer:
        self.calls.append((name, method, path, body, expected_checkout))
        if self.error is not None:
            raise self.error
        return self.answer


@pytest.fixture
def checkout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> str:
    """Worktree ``w`` at *tmp_path*, reached with no repository discovery; its real path."""
    monkeypatch.setattr(
        repository, "_find_worktree", AsyncMock(return_value=({"path": str(tmp_path)}, None))
    )

    async def _run_op(op: Any) -> dict[str, Any]:
        return await op()

    monkeypatch.setattr(agent_pod_api, "_run_op", _run_op)
    monkeypatch.setattr(agent_pod_api, "enabled_refusal", _no_refusal)
    return os.path.realpath(tmp_path)


@pytest.fixture
def seam(checkout: str, monkeypatch: pytest.MonkeyPatch) -> _Seam:
    double = _Seam()
    monkeypatch.setattr(pods_seam, "seam", lambda: double)
    return double


def _reached(seen: list[str], what: str) -> Callable[..., Any]:
    """A stand-in for a step the seam must not reach; it records that it was."""

    def _record(*_a: Any, **_k: Any) -> Any:
        seen.append(what)
        raise AssertionError(f"the seam reached {what}")

    return _record


@pytest.mark.asyncio
async def test_pod_api_refuses_a_write_verb(checkout: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """The real seam sends only GET and HEAD: a write is refused before any pod is read."""
    from kiro_crew.pod.config import PodConfig

    reached: list[str] = []
    monkeypatch.setattr(PodConfig, "load", _reached(reached, "the pod config"))
    monkeypatch.setattr(rt, "pod_name_mutex", _reached(reached, "the pod lock"))
    assert pods_seam.seam() is not None, "the manifest declares permissions.pods"

    body = {"worktree": "w", "method": "PATCH", "path": "/api/config/kirocrew", "data": "{}"}
    refused = await agent_pod_api.pod_api_response({**body, "allow_write": True})
    assert refused.status == 403
    assert _payload(refused)["code"] == "pod_api_write_not_allowed"
    assert "--allow-write" in _payload(refused)["error"]
    assert reached == []


@pytest.mark.asyncio
async def test_pod_api_reads_go_through_and_the_reply_is_cut(seam: _Seam, checkout: str) -> None:
    seam.answer = PodApiAnswer(200, "x" * (agent_tools._POD_API_BODY_CHARS + 10))
    answer = await agent_tools.pod_api({"worktree": "w", "method": "GET", "path": "/api/kas-login"})
    text = answer["text"]
    assert seam.calls == [("w", "GET", "/api/kas-login", None, checkout)]
    assert text.startswith("Pod `w` answered GET /api/kas-login: HTTP 200\n")
    assert f"[body cut at {agent_tools._POD_API_BODY_CHARS} of" in text
    assert len(text) < agent_tools._POD_API_BODY_CHARS + 200


@pytest.mark.asyncio
async def test_pod_api_redacts_a_credential_before_cutting_the_body(seam: _Seam) -> None:
    cap = agent_tools._POD_API_BODY_CHARS
    credential = "postgres://user:s3cretpassword@db.example:5432/x"
    prefix = "x" * (cap - len("postgres://user:s3cretpassword") - 1) + " "
    body = prefix + credential + "\n" + "x" * 100
    assert body[cap] == "@"
    seam.answer = PodApiAnswer(200, body)

    answer = await agent_tools.pod_api({"worktree": "w", "method": "GET", "path": "/api/x"})

    text = answer["text"]
    assert "s3cretpassword" not in text
    redacted = agent_tools.redact(body)
    assert len(redacted) > cap
    assert text == (
        "Pod `w` answered GET /api/x: HTTP 200\n"
        f"{redacted[:cap]}\n[body cut at {cap} of {len(redacted)} characters]"
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("body", "code"),
    [
        ({"method": 5, "path": "/api/x"}, "invalid_method"),
        (
            {"method": "G" * (agent_pod_api._MAX_POD_API_METHOD + 1), "path": "/api/x"},
            "invalid_method",
        ),
        ({"method": "GET", "path": ""}, "invalid_path"),
        ({"method": "GET", "path": "x" * (agent_pod_api._MAX_POD_API_PATH + 1)}, "invalid_path"),
    ],
)
async def test_pod_api_refuses_a_malformed_call(
    seam: _Seam, body: dict[str, Any], code: str
) -> None:
    resp = await agent_pod_api.pod_api_response({"worktree": "w", **body})
    assert resp.status == 400
    assert _payload(resp)["code"] == code
    assert seam.calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("code", "detail", "status"),
    [
        ("not_declared", "", 403),
        ("not_approved", "", 403),
        ("not_enabled", "", 403),
        ("invalid_argument", "a read carries no body", 400),
        ("write_not_allowed", "", 403),
        ("credential_route", "", 403),
        ("checkout_mismatch", "pinned to another checkout", 409),
        ("ownership_unproven", "", 409),
        ("pod_failed", "connection refused", 409),
    ],
)
async def test_each_seam_refusal_answers_its_own_code_and_status(
    seam: _Seam, code: str, detail: str, status: int
) -> None:
    """A refusal is ``pod_api_<code>`` and a read that did not complete ``pod_api_failed``,
    each with the words ``pods_seam`` gives it."""
    seam.error = AppPodFailed(detail) if code == "pod_failed" else AppPodRefused(code, detail)
    resp = await agent_pod_api.pod_api_response(
        {"worktree": "w", "method": "GET", "path": "/api/x"}
    )
    assert resp.status == status
    wire = "pod_api_failed" if code == "pod_failed" else f"pod_api_{code}"
    assert _payload(resp) == {
        "ok": False,
        "code": wire,
        "error": pods_seam.failure(seam.error)["error"],
    }


@pytest.mark.asyncio
async def test_pod_api_on_a_gateway_below_level_79_is_a_fixed_refusal(
    checkout: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A gateway that predates ``ctx.pods`` is named in fixed words, and nothing is read."""
    older = SimpleNamespace(name=_host.APP_NAME, sdk_level=78, pods=object())
    monkeypatch.setattr(_host, "_ctx", older)
    resp = await agent_pod_api.pod_api_response(
        {"worktree": "w", "method": "GET", "path": "/api/health"}
    )
    assert resp.status == 409
    assert _payload(resp) == {
        "ok": False,
        "code": "pod_api_pods_unavailable",
        "error": "Pod reads need a newer Kiro Crew.",
    }


@pytest.mark.asyncio
async def test_pod_api_makes_one_call_and_never_retries(seam: _Seam) -> None:
    seam.error = AppPodFailed("the pod did not answer")
    resp = await agent_pod_api.pod_api_response(
        {"worktree": "w", "method": "GET", "path": "/api/health"}
    )
    assert resp.status == 409
    assert _payload(resp)["code"] == "pod_api_failed"
    assert len(seam.calls) == 1


@pytest.mark.asyncio
async def test_pod_api_forwards_no_body(seam: _Seam, checkout: str) -> None:
    """A ``data`` or ``allow_write`` an older caller still sends is not handed on."""
    body = {"worktree": "w", "method": "GET", "path": "/api/health", "data": "{}"}
    resp = await agent_pod_api.pod_api_response({**body, "allow_write": True})
    assert resp.status == 200
    assert seam.calls == [("w", "GET", "/api/health", None, checkout)]


class _no_lock:
    """``pod_name_mutex`` without the host lock file, for a test home."""

    def __init__(self, cfg: Any, name: str) -> None:
        pass

    def __enter__(self) -> None:
        return None

    def __exit__(self, *exc: Any) -> None:
        return None


@pytest.mark.asyncio
async def test_pod_api_refuses_an_owner_only_read(
    checkout: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The real seam refuses ``GET /api/config/kirocrew`` before it takes the pod's lock."""
    from kiro_crew.pod.config import PodConfig

    reached: list[str] = []
    monkeypatch.setattr(pods_sdk, "grant_refusal", lambda _app: "")
    monkeypatch.setattr(PodConfig, "load", _reached(reached, "the pod config"))
    monkeypatch.setattr(rt, "pod_name_mutex", _reached(reached, "the pod lock"))

    resp = await agent_pod_api.pod_api_response(
        {"worktree": "w", "method": "GET", "path": "/api/config/kirocrew"}
    )
    assert resp.status == 403
    assert _payload(resp)["code"] == "pod_api_credential_route"
    assert reached == []


@pytest.mark.asyncio
async def test_pod_api_refuses_a_pod_pinned_to_another_checkout(
    checkout: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The real seam compares the pin with the worktree's real path under the pod's lock,
    and sends nothing to a pod pinned elsewhere."""
    from kiro_crew.pod import read_json
    from kiro_crew.pod.config import PodConfig

    compared: list[tuple[str, str]] = []
    verdicts = iter(["pinned to another checkout", None])
    sent: list[str] = []

    def _pin_refusal(_cfg: Any, name: str, expected: str) -> str | None:
        compared.append((name, expected))
        return next(verdicts)

    monkeypatch.setattr(pods_sdk, "grant_refusal", lambda _app: "")
    monkeypatch.setattr(PodConfig, "load", lambda *_a, **_k: object())
    monkeypatch.setattr(rt, "pod_name_mutex", _no_lock)
    monkeypatch.setattr(read_json, "pin_refusal", _pin_refusal)
    monkeypatch.setattr(rt, "pod_api", lambda *a, **_kw: sent.append(a[2]) or (200, "{}"))

    body = {"worktree": "w", "method": "GET", "path": "/api/x"}
    refused = await agent_pod_api.pod_api_response(body)
    assert refused.status == 409
    assert _payload(refused)["code"] == "pod_api_checkout_mismatch"
    assert sent == []

    answered = await agent_pod_api.pod_api_response(body)
    assert answered.status == 200
    assert _payload(answered) == {
        "ok": True,
        "status": 200,
        "method": "GET",
        "path": "/api/x",
        "body": "{}",
    }
    assert sent == ["GET"]
    assert compared == [("w", checkout), ("w", checkout)]


# The provision run


@pytest.mark.asyncio
async def test_provision_status_answers_only_for_its_own_worktree(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from kiro_crew.apps.builtins.dev_fleet import fleet_state, runtime

    monkeypatch.setattr(fleet_state, "_PROVISION_INFLIGHT", {"w": "run1"})
    monkeypatch.setattr(
        runtime,
        "_RUNS",
        {"run1": {"status": "done", "exit_code": 0, "output": [f"l{i}" for i in range(60)]}},
    )
    resp = await agent_pod_api.pod_provision_status_response({"worktree": "w", "run_id": "run1"})
    body = _payload(resp)
    assert resp.status == 200 and body["status"] == "done" and body["exit_code"] == 0
    assert body["output"] == [f"l{i}" for i in range(20, 60)]

    other = await agent_pod_api.pod_provision_status_response(
        {"worktree": "other", "run_id": "run1"}
    )
    assert other.status == 404 and _payload(other)["code"] == "unknown_run"


# The host's KAS engines


def test_a_pod_is_pointed_at_the_host_engines_it_can_reuse(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Saves the pod a download; an existing root and a missing one are left alone."""
    from kiro_crew.acp import kas_bundle
    from kiro_crew.constants import BUNDLED_KAS_DIR_ENV

    root = tmp_path / "engines" / "kas"
    monkeypatch.setattr(kas_bundle, "kas_engines_root", lambda home=None: root)

    env: dict[str, str] = {}
    rt._share_host_kas_engines(env)
    assert env == {}

    root.mkdir(parents=True)
    rt._share_host_kas_engines(env)
    assert env == {BUNDLED_KAS_DIR_ENV: str(root)}

    staged = {BUNDLED_KAS_DIR_ENV: "/app/kas"}
    rt._share_host_kas_engines(staged)
    assert staged == {BUNDLED_KAS_DIR_ENV: "/app/kas"}
