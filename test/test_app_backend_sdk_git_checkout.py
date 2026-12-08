"""The backend SDK's checkout filter refusal (seam level 22).

What is pinned: the SDK's verdict is the gateway worktree route's own, on every case
the route distinguishes (no filter, a local or worktree-scoped filter driver, a filter
key that is not a driver, an unreadable scope, an absent worktree scope), because it is
that function, looked up at call time; its git goes only through the route's sandboxed
runner; it takes no binary; and a host that cannot sandbox the probe raises the SDK's
``SandboxUnavailableError``.
"""

from __future__ import annotations

import inspect
import subprocess
from typing import Any

import pytest

from kiro_crew import sandbox
from kiro_crew.apps import backend_sdk as sdk
from kiro_crew.apps.backend_sdk import git_checkout as sdk_git_checkout
from kiro_crew.dashboard.handlers import worktree

_REPO = "/repos/proj"


def test_the_name_is_exported_at_seam_level_twenty_two() -> None:
    assert "checkout_filter_reason" in sdk.__all__ and "checkout_filter_reason" in dir(sdk)
    assert sdk._LAZY_EXPORTS["checkout_filter_reason"] == "git_checkout"
    assert sdk._EXPORT_LEVELS["checkout_filter_reason"] == 22 <= sdk.SDK_LEVEL
    routed = {name for name, module in sdk._LAZY_EXPORTS.items() if module == "git_checkout"}
    assert routed == set(sdk_git_checkout.__all__)


def test_it_takes_no_git_binary() -> None:
    assert list(inspect.signature(sdk.checkout_filter_reason).parameters) == ["repo"]


def _done(returncode: int, stdout: str = "") -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(["git"], returncode, stdout, "")


#: One row per case the route's check tells apart: the worktree extension, then the
#: ``--local`` and ``--worktree`` listings (``None`` is a failed probe), whether a failed
#: ``--worktree`` probe hit an absent file, and the verdict.
_CASES = [
    ("clean", False, "core.bare\nuser.name\n", "", False, ""),
    ("local smudge", False, "core.bare\nfilter.lfs.smudge\n", "", False, "filter.lfs.smudge"),
    ("local process", False, "Filter.Evil.Process\n", "", False, "Filter.Evil.Process"),
    ("not a driver", False, "filter.evil.required\n", "", False, ""),
    ("worktree clean", True, "core.bare\n", "user.email\n", False, ""),
    ("worktree clean filter", True, "core.bare\n", "filter.x.clean\n", False, "filter.x.clean"),
    ("worktree absent", True, "core.bare\n", None, True, ""),
    ("worktree unreadable", True, "core.bare\n", None, False, worktree._FILTER_PROBE_FAILED),
    ("local unreadable", False, None, "", False, worktree._FILTER_PROBE_FAILED),
]


def _fake_git(monkeypatch, ext_on: bool, local: str | None, scoped: str | None, absent: bool):
    seen: list[list[str]] = []

    def run_git(args: list[str], cwd: str, **kwargs: Any) -> subprocess.CompletedProcess[str]:
        seen.append(list(args))
        assert cwd == _REPO
        if args[-1] == "extensions.worktreeConfig":
            return _done(0, "true\n") if ext_on else _done(1)
        if args[:2] == ["config", "--local"]:
            return _done(128) if local is None else _done(0, local)
        if args[:2] == ["config", "--worktree"]:
            return _done(128) if scoped is None else _done(0, scoped)
        raise AssertionError(f"unexpected git call {args}")

    monkeypatch.setattr(worktree, "_run_git", run_git)
    monkeypatch.setattr(worktree, "_worktree_probe_failure_is_empty_scope", lambda root: absent)
    return seen


@pytest.mark.parametrize(("case", "ext_on", "local", "scoped", "absent", "verdict"), _CASES)
def test_the_sdk_verdict_is_the_worktree_routes_verdict(
    monkeypatch, case, ext_on, local, scoped, absent, verdict
) -> None:
    seen = _fake_git(monkeypatch, ext_on, local, scoped, absent)
    host = worktree._checkout_filter(_REPO)
    host_calls = list(seen)
    seen.clear()
    assert sdk.checkout_filter_reason(_REPO) == host == verdict, case
    # The same git calls, all through the route's sandboxed runner.
    assert seen == host_calls


def test_it_is_the_route_check_read_at_call_time(monkeypatch) -> None:
    asked: list[str] = []
    monkeypatch.setattr(worktree, "_checkout_filter", lambda root: asked.append(root) or "")
    assert sdk.checkout_filter_reason(_REPO) == ""
    assert asked == [_REPO]


def test_a_host_that_cannot_sandbox_the_probe_raises_the_sdk_class(monkeypatch) -> None:
    def unsandboxed(root: str) -> str:
        try:
            raise sandbox.SandboxUnavailableError("no backend", "no_backend", "probe said no")
        except sandbox.SandboxUnavailableError as exc:
            raise worktree.SandboxUnavailable(str(exc)) from exc

    monkeypatch.setattr(worktree, "_checkout_filter", unsandboxed)
    with pytest.raises(sdk.SandboxUnavailableError) as raised:
        sdk.checkout_filter_reason(_REPO)
    assert (raised.value.kind, raised.value.detail) == ("no_backend", "probe said no")

    def launcher_refused(root: str) -> str:
        raise worktree.SandboxUnavailable("sandbox: unshare failed")

    monkeypatch.setattr(worktree, "_checkout_filter", launcher_refused)
    with pytest.raises(sdk.SandboxUnavailableError) as raised:
        sdk.checkout_filter_reason(_REPO)
    assert raised.value.kind == "no_backend"
