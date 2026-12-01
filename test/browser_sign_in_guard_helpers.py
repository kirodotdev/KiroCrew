"""Fakes and builders shared by the ``test_browser_sign_in_guard*.py`` suites.

A CDP stand-in with a cookie jar, a provider that records what it was asked, a guard
built over both, and the ``Fetch.requestPaused`` events the guard reads.
"""

from __future__ import annotations

from typing import Any
from urllib.parse import urlsplit

from kiro_crew.browser_harness.sign_in_guard import SignInGuard
from kiro_crew.testing.synthetic_credentials import synth

SECRET = synth(32, seed=43)
IDP = "signin.example.net"
SIGN_IN_URL = f"https://{IDP}/start?return=https%3A%2F%2Fapp.example.com%2Fx"
PAGE = "https://app.example.com/x"
TAB = "T1"
SID = "S1"


class Relay:
    """A CDP stand-in: records every send, keeps a jar per context."""

    def __init__(self, *, keep_cookies: bool = True, tab_url: str = PAGE) -> None:
        self.sent: list[tuple[str, dict[str, Any], str | None]] = []
        self.jar: dict[str, list[dict[str, Any]]] = {}
        self.keep_cookies = keep_cookies
        self.tab_url = tab_url
        self.on_tab_adopted: Any = None
        self.on_tab_event: Any = None
        self.adopted = {TAB: SID}

    def session_context_ids(self) -> list[str]:
        return ["C2"]

    def context_of(self, target_id: str) -> str:
        return "C1"

    def opener_of(self, target_id: str) -> str:
        return TAB if target_id == "P1" else ""

    def adopted_sessions(self) -> dict[str, str]:
        return dict(self.adopted)

    def methods(self, name: str) -> list[dict[str, Any]]:
        return [p for m, p, _ in self.sent if m == name]

    async def send(
        self, method: str, params: dict[str, Any] | None = None, session_id: str | None = None
    ) -> dict[str, Any]:
        params = params or {}
        self.sent.append((method, params, session_id))
        context = params.get("browserContextId", "")
        if method == "Target.getTargetInfo":
            return {"targetInfo": {"browserContextId": "C1", "url": self.tab_url}}
        if method == "Storage.getCookies":
            return {"cookies": [dict(c) for c in self.jar.get(context, [])]}
        if method == "Storage.setCookies" and self.keep_cookies:
            jar = self.jar.setdefault(context, [])
            for cookie in params["cookies"]:
                domain = cookie.get("domain") or urlsplit(cookie["url"]).hostname
                jar[:] = [c for c in jar if (c["name"], c["domain"]) != (cookie["name"], domain)]
                if cookie.get("expires") != 1:
                    path = cookie.get("path") or "/"
                    jar.append(
                        {
                            "name": cookie["name"],
                            "domain": domain,
                            "path": path,
                            "value": cookie.get("value"),
                        }
                    )
        return {}


class Provider:
    """A provider with both optional methods; records what it was asked."""

    def __init__(self, answer: Any = None, *, hosts: Any = (IDP,)) -> None:
        self.answer = answer if answer is not None else {"ok": True, "cookies": [_cookie()]}
        self.hosts = hosts
        self.asked: list[tuple[Any, str, str, tuple[Any, ...]]] = []

    def name(self) -> str:
        return "Test sign-in"

    def domains(self) -> tuple[str, ...]:
        return ("example.com",)

    def sign_in_hosts(self) -> Any:
        return self.hosts

    def sign_in_for_origin(
        self, target: Any, origin: str, sign_in_url: str, *, site_cookies: Any
    ) -> Any:
        self.asked.append((target, origin, sign_in_url, site_cookies))
        if isinstance(self.answer, BaseException):
            raise self.answer
        return self.answer


def _cookie(**extra: Any) -> dict[str, Any]:
    return {"name": "site_token", "value": SECRET, "httpOnly": True, **extra}


def _guard(relay: Relay, provider: Provider, *, held: bool = False) -> SignInGuard:
    guard = SignInGuard(relay, provider, (IDP,), ("example.com",), ("example.com",))
    guard.held = lambda _t: held
    for tab in (TAB, "T2"):
        guard.note_caller(tab, "dashboard:chat-1")
    return guard


def _redirect(location: str = SIGN_IN_URL, *, frame: str = TAB) -> dict[str, Any]:
    return {
        "method": "Fetch.requestPaused",
        "params": {
            "requestId": "R1",
            "frameId": frame,
            "resourceType": "Document",
            "request": {"url": PAGE},
            "responseStatusCode": 302,
            "responseHeaders": [
                {"name": "Location", "value": location},
                {"name": "Set-Cookie", "value": f"state={SECRET}; Path=/; Secure"},
            ],
        },
    }


def _request(url: str, kind: str, *, frame: str = TAB) -> dict[str, Any]:
    return {
        "method": "Fetch.requestPaused",
        "params": {
            "requestId": "R2",
            "frameId": frame,
            "resourceType": kind,
            "request": {"url": url},
        },
    }
