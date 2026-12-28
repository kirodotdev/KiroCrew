"""``ctx.is_local_internal_caller`` (seam level 31).

What is pinned: the answer is decided by the credential the token middleware verified
(the literal ``internal_auth`` claim), never by a loopback address or a header; a request
the SSM listener admitted is refused even with the claim; a verified claim still needs a
local transport; every refusal writes one denial row naming the calling app, the path and
the condition that failed; and a request that cannot be read is refused.
"""

from __future__ import annotations

import socket
from pathlib import Path
from typing import Any

import pytest

from kiro_crew import sel as sel_mod
from kiro_crew.apps import local_caller_sdk
from kiro_crew.apps.context import AppContext
from kiro_crew.dashboard import origin
from kiro_crew.shared_crew.contracts import SSM_GUEST_REQUEST_KEY, SSM_REQUEST_KEY
from kiro_crew.shared_crew.ssm_invites import SsmGuest

APP = "seam-probe"
PATH = f"/api/apps/{APP}/pod/up"


class _Transport:
    def __init__(self, sock: Any) -> None:
        self._sock = sock

    def get_extra_info(self, name: str, default: Any = None) -> Any:
        return self._sock if name == "socket" else default


class _Request(dict):
    """The parts of an aiohttp request the predicate reads, and nothing else."""

    def __init__(self, *, remote: str | None, unix: bool = False, **claims: Any) -> None:
        super().__init__(claims)
        self.path = PATH
        self.remote = remote
        self.headers: dict[str, str] = {}
        family = getattr(socket, "AF_UNIX", None) if unix else socket.AF_INET
        self.transport = _Transport(type("S", (), {"family": family})())


@pytest.fixture
def rows(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    """Every SEL row the predicate writes, in order."""
    written: list[dict[str, Any]] = []

    class _Sel:
        def log_api_access(self, **row: Any) -> None:
            written.append(row)

    monkeypatch.setattr(sel_mod, "sel", lambda: _Sel())
    return written


@pytest.fixture
def data_dir(tmp_path: Path) -> Path:
    return tmp_path / "data"


@pytest.fixture
def ask(data_dir: Path):
    """The predicate as an app's route calls it, on this app's own context."""
    return AppContext(name=APP, data_dir=data_dir).is_local_internal_caller


def test_a_loopback_caller_the_middleware_verified_is_local(rows, ask):
    assert ask(_Request(remote="127.0.0.1", internal_auth=True)) is True
    assert ask(_Request(remote="::1", internal_auth=True)) is True
    assert rows == []


@pytest.mark.skipif(origin._AF_UNIX is None, reason="no AF_UNIX on this platform")
def test_a_unix_socket_caller_the_middleware_verified_is_local(rows, ask):
    """The dashboard's own socket has no peer address: ``remote`` is empty there."""
    assert ask(_Request(remote="", unix=True, internal_auth=True)) is True
    assert rows == []


@pytest.mark.parametrize("claim", [None, False, "true", 1, "1"])
def test_only_the_middlewares_literal_claim_verifies_a_local_caller(rows, ask, claim):
    claims = {} if claim is None else {"internal_auth": claim}
    assert ask(_Request(remote="127.0.0.1", **claims)) is False
    assert rows == [
        {
            "caller": "anonymous",
            "operation": f"{APP}.local_internal_caller",
            "outcome": "denied",
            "source": "app_sdk",
            "resources": PATH,
            "error": local_caller_sdk.NOT_VERIFIED,
        }
    ]


def test_a_loopback_request_without_the_credential_is_refused(rows, ask):
    """Anything on the host can connect over loopback: the address alone proves nothing."""
    assert ask(_Request(remote="127.0.0.1")) is False
    assert rows == [
        {
            "caller": "anonymous",
            "operation": f"{APP}.local_internal_caller",
            "outcome": "denied",
            "source": "app_sdk",
            "resources": PATH,
            "error": local_caller_sdk.NOT_VERIFIED,
        }
    ]


@pytest.mark.parametrize(
    "marker",
    [{SSM_REQUEST_KEY: True}, {SSM_GUEST_REQUEST_KEY: SsmGuest("abc123", "Dana")}],
    ids=["admitted-mark", "guest-mark"],
)
def test_a_request_the_ssm_listener_admitted_is_refused_even_verified(rows, ask, marker):
    """An SSM port forward arrives from loopback; it is never a local Kiro Crew process."""
    assert ask(_Request(remote="127.0.0.1", internal_auth=True, **marker)) is False
    assert [r["error"] for r in rows] == [local_caller_sdk.SSM_FORWARDED]


def test_the_secret_header_alone_is_no_claim(rows, ask):
    """The header is the middleware's to check; a request it never verified is refused."""
    request = _Request(remote="127.0.0.1")
    request.headers["X-Internal-Secret"] = "anything"
    assert ask(request) is False
    assert [r["error"] for r in rows] == [local_caller_sdk.NOT_VERIFIED]


@pytest.mark.parametrize("remote", ["10.0.0.5", "192.168.1.20", "", None])
def test_a_verified_claim_from_a_non_local_transport_is_refused(rows, ask, remote):
    assert ask(_Request(remote=remote, internal_auth=True)) is False
    assert [(r["operation"], r["error"]) for r in rows] == [
        (f"{APP}.local_internal_caller", local_caller_sdk.NOT_LOCAL)
    ]


def test_a_request_that_cannot_be_read_is_refused(rows, ask):
    class _Broken(_Request):
        def get(self, key: str, default: Any = None) -> Any:
            raise RuntimeError("no claims")

    assert ask(_Broken(remote="127.0.0.1", internal_auth=True)) is False
    assert [r["error"] for r in rows] == [local_caller_sdk.UNREADABLE]


def test_a_refusal_stands_when_the_audit_cannot_be_written(monkeypatch, ask):
    def broken() -> Any:
        raise RuntimeError("sel down")

    monkeypatch.setattr(sel_mod, "sel", broken)
    assert ask(_Request(remote="10.0.0.5", internal_auth=True)) is False


def test_the_denial_names_the_calling_app(rows, data_dir: Path):
    ctx = AppContext(name="other-app", data_dir=data_dir)
    assert ctx.is_local_internal_caller(_Request(remote="10.0.0.5")) is False
    assert [r["operation"] for r in rows] == ["other-app.local_internal_caller"]
