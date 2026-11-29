"""The URL gate's second pass (``browser_harness.host_vet``): a host NAME must not resolve inward.

``url_gate`` admits a DNS name by spelling alone; the gateway resolves it, with a
scripted resolver here, and refuses it when any answer is not a public address.
Pinned: each inward answer shape, a mixed answer, a public answer, an unresolved
name (refused; ``http_get`` hands it only to a proxy urllib would use), the operator's loopback origins (never looked up), and every op path that
reads the gate: navigate's landing, a redirect, tabs list, ``js`` on a named target,
``http_get`` (refused, or pinned to the approved addresses), and the route's check
before a request.
"""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest

from kiro_crew.browser_harness import host_vet, ops, url_gate

PUBLIC = "93.184.215.14"

#: host -> the addresses the scripted resolver answers with.
ANSWERS: dict[str, list[str]] = {
    "loop.example": ["127.0.0.1"],
    "loop6.example": ["::1"],
    "meta.example": ["169.254.169.254"],
    "lan.example": ["10.0.0.5"],
    "mapped.example": ["::ffff:127.0.0.1"],
    "cgnat.example": ["100.64.0.9"],
    "mixed.example": [PUBLIC, "10.0.0.5"],
    "public.example": [PUBLIC, "2606:2800:21f:cb07:6820:80da:af6b:8b2c"],
}


@pytest.fixture
def lookups(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    asked: list[str] = []

    async def resolve(host: str) -> Sequence[str]:
        asked.append(host)
        if host not in ANSWERS:
            raise OSError("NXDOMAIN")
        return ANSWERS[host]

    monkeypatch.setattr(host_vet, "resolve", resolve)
    monkeypatch.setattr(host_vet, "_cache", {})
    return asked


def run(coro: Any) -> Any:
    return asyncio.run(coro)


@pytest.mark.parametrize(
    "host",
    [
        "loop.example",
        "loop6.example",
        "meta.example",
        "lan.example",
        "mapped.example",
        "cgnat.example",
        "mixed.example",
    ],
)
def test_a_name_with_any_inward_answer_is_refused(lookups: list[str], host: str) -> None:
    check = run(host_vet.check_url(f"http://{host}:8080/x"))
    assert check is not None and check.inward is True
    assert lookups == [host]


def test_a_name_with_only_public_answers_passes_with_them(lookups: list[str]) -> None:
    check = run(host_vet.check_url("https://Public.Example./a?b"))
    assert check == host_vet.HostCheck(False, tuple(ANSWERS["public.example"]))
    assert lookups == ["public.example"], "folded as the browser reads the host"


def test_an_unresolved_name_is_refused_and_not_cached(lookups: list[str]) -> None:
    """Its addresses were never checked, and the browser may still reach it."""
    assert run(host_vet.check_url("https://nowhere.example/")) == host_vet.HostCheck(True, ())
    run(host_vet.check_url("https://nowhere.example/"))
    assert lookups == ["nowhere.example", "nowhere.example"]


@pytest.mark.parametrize(
    ("bypass", "carried"), [("", True), ("nowhere.example", False), ("*", False)]
)
def test_urllib_proxy_settings_and_bypass_list_decide_proxy_carries(
    monkeypatch: pytest.MonkeyPatch, bypass: str, carried: bool
) -> None:
    for name in ("no_proxy", "NO_PROXY", "all_proxy", "ALL_PROXY", "http_proxy", "HTTP_PROXY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("https_proxy", "http://127.0.0.1:3128")
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:3128")
    if bypass:
        monkeypatch.setenv("no_proxy", bypass)
        monkeypatch.setenv("NO_PROXY", bypass)
    assert host_vet.proxy_carries("https://nowhere.example/a") is carried
    assert host_vet.proxy_carries("http://nowhere.example/a") is False, "no http proxy named"


def test_a_lookup_that_times_out_counts_as_unresolved(monkeypatch: pytest.MonkeyPatch) -> None:
    async def timed_out(_host: str) -> Sequence[str]:
        raise asyncio.TimeoutError  # what the lookup's wait_for raises past its budget

    monkeypatch.setattr(host_vet, "resolve", timed_out)
    monkeypatch.setattr(host_vet, "_cache", {})
    assert run(host_vet.check_url("https://slow.example/")) == host_vet.HostCheck(True, ())


def test_an_answer_is_reused_within_its_ttl_then_asked_again(lookups: list[str]) -> None:
    clock = [100.0]
    run(host_vet._lookup("public.example", now=lambda: clock[0]))
    clock[0] += host_vet.CACHE_TTL_S - 1
    run(host_vet._lookup("public.example", now=lambda: clock[0]))
    assert lookups == ["public.example"]
    clock[0] += 2
    run(host_vet._lookup("public.example", now=lambda: clock[0]))
    assert lookups == ["public.example", "public.example"]


@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1:5173/",  # an IP literal: url_gate judged it by address
        "http://[::1]:5173/",
        "http://localhost:5173/",  # the listed-origin spellings are never names to resolve
        "http://93.184.215.14/",
        "http://2130706433/",  # an alternate IPv4 encoding
        "file:///etc/hosts",  # a refused URL has no name to resolve
    ],
)
def test_no_lookup_for_a_url_with_no_public_name(lookups: list[str], url: str) -> None:
    assert url_gate.public_dns_name(url) is None
    assert run(host_vet.check_url(url)) is None
    assert lookups == []


# --- the ops that read the gate -------------------------------------------------


class _Browser:
    """A minimal helper: a page that commits on *href*, and a record of every call."""

    def __init__(self, href: str) -> None:
        self.href = href
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.helpers: dict[str, Any] = {}
        self.token = ""
        self.polls = 0

    async def call(self, helper: str, **kwargs: Any) -> Any:
        self.calls.append((helper, kwargs))
        if helper == "current_tab":
            return {"url": self.href}
        if helper in ("closed_secret_count", "frame_owner_count"):
            return 0
        if helper in ("js", "js_isolated"):
            expression = kwargs["expression"]
            if ".stamp(" in expression:
                self.token = expression.rsplit('"', 2)[-2]
                return True
            if ".state(" in expression:
                self.polls += 1
                new = self.polls >= 2
                return {
                    "readyState": "complete",
                    "stale": "" if new else self.token,
                    "href": self.href if new else "https://old.example/",
                    "title": "T",
                }
            return []
        answer = self.helpers.get(helper)
        return answer(**kwargs) if callable(answer) else answer

    def ctx(self, tmp_path: Path, allowed_local: frozenset[str] = frozenset()) -> ops.OpContext:
        async def sleep(_s: float) -> None:
            return None

        return ops.OpContext(
            helper=self.call,
            agent_targets=lambda: ["T-agent"],
            screenshot_dir=tmp_path,
            sleep=sleep,
            url_allowed=lambda url: url_gate.url_allowed(url, allowed_local, 5476),
            check_host=host_vet.check_url,
        )


@pytest.mark.parametrize(
    "landed", ["http://meta.example/latest", "http://mixed.example/", "http://nowhere.example/"]
)
def test_a_navigation_that_lands_on_an_inward_name_is_refused_and_left(
    lookups: list[str], tmp_path: Path, landed: str
) -> None:
    """Covers a redirect too: the landing is judged, not the URL asked for."""
    browser = _Browser(landed)
    browser.helpers["goto"] = {"frameId": "F"}
    out = run(ops.run_op("navigate", {"url": "https://public.example/r"}, browser.ctx(tmp_path)))
    assert out["ok"] is False and out["code"] == "redirect_refused"
    assert browser.calls[-1] == ("goto", {"url": "about:blank"})


def test_a_navigation_to_a_public_name_runs_as_before(lookups: list[str], tmp_path: Path) -> None:
    browser = _Browser("https://public.example/home")
    browser.helpers["goto"] = {"frameId": "F"}
    out = run(ops.run_op("navigate", {"url": "https://public.example/r"}, browser.ctx(tmp_path)))
    assert out["ok"] is True and out["url"] == "https://public.example/home"
    assert ("goto", {"url": "about:blank"}) not in browser.calls


def test_a_listed_loopback_origin_still_opens_and_is_never_looked_up(
    lookups: list[str], tmp_path: Path
) -> None:
    browser = _Browser("http://localhost:5173/app")
    browser.helpers["goto"] = {"frameId": "F"}
    ctx = browser.ctx(tmp_path, frozenset({"localhost:5173"}))
    out = run(ops.run_op("navigate", {"url": "http://localhost:5173/app"}, ctx))
    assert out["ok"] is True
    assert lookups == []


def test_a_read_on_a_tab_that_moved_to_an_inward_name_is_refused(
    lookups: list[str], tmp_path: Path
) -> None:
    browser = _Browser("http://loop.example:8080/")
    out = run(ops.run_op("read", {}, browser.ctx(tmp_path)))
    assert out["ok"] is False and out["code"] == "redirect_refused"


def test_tabs_list_hides_a_tab_on_an_inward_name(lookups: list[str], tmp_path: Path) -> None:
    browser = _Browser("https://public.example/")
    browser.helpers["list_tabs"] = [
        {"targetId": "T-agent", "url": "http://lan.example/", "title": "router"},
        {"targetId": "T-agent", "url": "https://public.example/", "title": "ok"},
    ]
    out = run(ops.run_op("tabs", {"action": "list"}, browser.ctx(tmp_path)))
    assert [t["title"] for t in out["tabs"]] == ["ok"]


def test_js_on_a_named_target_on_an_inward_name_is_refused(
    lookups: list[str], tmp_path: Path
) -> None:
    from kiro_crew.browser_harness import raw_ops

    browser = _Browser("https://public.example/")
    browser.helpers["cdp"] = lambda method, params=None: {
        "targetInfos": [{"targetId": "T-agent", "type": "page", "url": "http://loop6.example/"}]
    }
    out = run(raw_ops._refuse_named_target(browser.ctx(tmp_path), "T-agent"))
    assert out is not None and out["code"] == "url_blocked"


def test_http_get_refuses_an_inward_name_before_fetching(
    lookups: list[str], tmp_path: Path
) -> None:
    from kiro_crew.browser_harness import raw_ops

    browser = _Browser("https://public.example/")
    out = run(raw_ops.http_get(browser.ctx(tmp_path), {"url": "http://mapped.example/"}))
    assert out["code"] == "url_blocked"
    assert "http_get" not in [h for h, _ in browser.calls]


def test_http_get_pins_a_public_name_to_the_approved_addresses(
    lookups: list[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.browser_harness import raw_ops

    monkeypatch.setattr(raw_ops, "_audit", lambda *_a: None)
    browser = _Browser("https://public.example/")
    browser.helpers["http_get"] = "ok"
    monkeypatch.setattr(host_vet, "proxy_carries", lambda _url: False)
    run(raw_ops.http_get(browser.ctx(tmp_path), {"url": "https://public.example/a"}))
    refused = run(raw_ops.http_get(browser.ctx(tmp_path), {"url": "https://nowhere.example/a"}))
    run(raw_ops.http_get(browser.ctx(tmp_path), {"url": "https://93.184.215.14/a"}))
    monkeypatch.setattr(host_vet, "proxy_carries", lambda _url: True)
    run(raw_ops.http_get(browser.ctx(tmp_path), {"url": "https://nowhere.example/a"}))
    inward = run(raw_ops.http_get(browser.ctx(tmp_path), {"url": "https://lan.example/a"}))
    assert inward["code"] == "url_blocked", "a proxy never carries a name that resolved inward"
    assert refused["code"] == "url_blocked"
    sent = [kw.get("addresses") for h, kw in browser.calls if h == "http_get"]
    assert sent == [ANSWERS["public.example"], None, []], "a proxy gets no direct socket"
