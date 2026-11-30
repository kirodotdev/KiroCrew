"""The backend SDK's sandbox tier reads, content verdicts and host policy answers.

Seam level 22. What is pinned: each name is the gateway's own decision, looked up at
call time so nothing is a copy, and published at level 22; the pre-publish verdict is a
bool and never the findings; the publish answer is refuse-only and never a falsy
refusal; and the GitLab view is the operator's list, read-only.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from kiro_crew import publish_governance, sandbox, validation
from kiro_crew.apps import backend_sdk as sdk
from kiro_crew.apps.backend_sdk import host_policy as sdk_host_policy
from kiro_crew.dashboard.source_providers import hosts
from kiro_crew.deploy import scan
from kiro_crew.testing.synthetic_credentials import github_classic

_ROUTES = {
    "configured_sandbox_mode": "spawn",
    "effective_sandbox_mode": "spawn",
    "contains_credential_finding": "content",
    "sanitize_json_values": "content",
    "gitlab_hosts": "host_policy",
    "publish_denied_reason": "host_policy",
}


def test_every_name_is_exported_at_seam_level_twenty_two() -> None:
    for name, module in _ROUTES.items():
        assert name in sdk.__all__ and name in dir(sdk), name
        assert sdk._LAZY_EXPORTS[name] == module, name
        assert sdk._EXPORT_LEVELS[name] == 22 <= sdk.SDK_LEVEL, name
        assert callable(getattr(sdk, name)), name
    routed = {name for name, module in sdk._LAZY_EXPORTS.items() if module == "host_policy"}
    assert routed == set(sdk_host_policy.__all__)


# ── the sandbox tier ────────────────────────────────────────────────────────


def test_configured_sandbox_mode_is_the_gateway_read(monkeypatch) -> None:
    monkeypatch.setattr(sandbox, "configured_sandbox_mode", lambda: "strict")
    assert sdk.configured_sandbox_mode() == "strict"


def test_effective_sandbox_mode_is_the_gateway_clamp(monkeypatch) -> None:
    asked: list[str] = []

    def clamp(mode: str) -> str:
        asked.append(mode)
        return "strict"

    monkeypatch.setattr(sandbox, "effective_sandbox_mode", clamp)
    assert sdk.effective_sandbox_mode("standard") == "strict"
    assert asked == ["standard"]


def test_effective_sandbox_mode_raises_what_the_gateway_raises(monkeypatch) -> None:
    from kiro_crew.platform.context import PlatformCompositionError

    def unreadable(mode: str) -> str:
        raise PlatformCompositionError("policy could not be composed")

    monkeypatch.setattr(sandbox, "effective_sandbox_mode", unreadable)
    with pytest.raises(PlatformCompositionError):
        sdk.effective_sandbox_mode("standard")


# ── content verdicts ────────────────────────────────────────────────────────


def test_the_pre_publish_verdict_is_the_gateway_scan() -> None:
    carrying = f"config:\n  token: {github_classic()}\n"
    assert sdk.contains_credential_finding(carrying) is True
    assert sdk.contains_credential_finding("a plain page about the weather\n") is False
    assert sdk.contains_credential_finding("") is False
    expected = any(scan.is_credential_finding(f) for f in scan.scan_content(carrying))
    assert sdk.contains_credential_finding(carrying) is expected


def test_an_overridable_finding_alone_is_not_a_credential(monkeypatch) -> None:
    info = scan.Finding(kind="aws-arn", snippet="arn:...", line=1, severity="info")
    monkeypatch.setattr(scan, "scan_content", lambda text: [info])
    assert sdk.contains_credential_finding("anything") is False
    hard = scan.Finding(kind="credential", snippet="masked", line=2)
    monkeypatch.setattr(scan, "scan_content", lambda text: [info, hard])
    assert sdk.contains_credential_finding("anything") is True


def test_sanitize_json_values_removes_a_hidden_character_from_keys_and_values() -> None:
    hidden = "\u200b"
    decoded = {f"to{hidden}ken": [f"a{hidden}b", 1, None, True], "n": 2.5}
    cleaned = sdk.sanitize_json_values(decoded)
    assert cleaned == validation.sanitize_json_values(decoded)
    assert cleaned == {"token": ["ab", 1, None, True], "n": 2.5}
    assert decoded == {f"to{hidden}ken": [f"a{hidden}b", 1, None, True], "n": 2.5}


def test_sanitize_json_values_delegates_at_call_time(monkeypatch) -> None:
    monkeypatch.setattr(validation, "sanitize_json_values", lambda value: ("owner", value))
    assert sdk.sanitize_json_values({"a": 1}) == ("owner", {"a": 1})


# ── host policy ─────────────────────────────────────────────────────────────


def _request(session_key: str = "dashboard:ui") -> SimpleNamespace:
    return SimpleNamespace(headers={"X-Session-Key": session_key})


def test_publish_denied_reason_is_the_gateway_decision(monkeypatch) -> None:
    seen: list[tuple] = []

    def decide(request, provider_name, *, lists_checked_by_caller=False):
        seen.append((request, provider_name, lists_checked_by_caller))
        return "publishing denied: destination not allowed"

    monkeypatch.setattr(publish_governance, "publish_denied_reason", decide)
    request = _request()
    assert sdk.publish_denied_reason(request, "demo-share") == (
        "publishing denied: destination not allowed"
    )
    assert seen == [(request, "demo-share", False)]
    monkeypatch.setattr(publish_governance, "publish_denied_reason", lambda r, p: None)
    assert sdk.publish_denied_reason(request, "demo-share") is None


def test_publish_denied_reason_never_answers_a_refusal_as_falsy(monkeypatch) -> None:
    monkeypatch.setattr(publish_governance, "publish_denied_reason", lambda r, p: "")
    reason = sdk.publish_denied_reason(_request(), "demo-share")
    assert isinstance(reason, str) and reason


def test_publish_denied_reason_offers_no_skip_of_the_list_check() -> None:
    import inspect

    params = inspect.signature(sdk.publish_denied_reason).parameters
    assert list(params) == ["request", "provider_name"]


def test_gitlab_hosts_is_the_operator_list(monkeypatch) -> None:
    listed = frozenset({"git.example.test", "code.example.test:8443"})
    monkeypatch.setattr(hosts, "gitlab_hosts_blocking", lambda: listed)
    answer = sdk.gitlab_hosts()
    assert answer == listed
    assert isinstance(answer, frozenset)
    monkeypatch.setattr(hosts, "gitlab_hosts_blocking", lambda: frozenset())
    assert sdk.gitlab_hosts() == frozenset()
