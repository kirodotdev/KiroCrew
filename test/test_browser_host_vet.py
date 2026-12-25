"""The URL gate's second pass (``browser_harness.host_vet``): a host NAME must not resolve inward.

``url_gate`` admits a DNS name by spelling alone; the gateway resolves it, with a
scripted resolver here, and refuses it when any answer is loopback, unspecified or
IPv4 link-local (also inside an IPv4-mapped or NAT64 address). Private, CGNAT, ULA,
IPv6 link-local (an mDNS ``.local`` answer), benchmark (fake-ip proxy) and NAT64
answers are admitted, and a literal private IP is still refused by ``url_gate``.
The lookup runs on its own pool, one in flight per host.
Pinned: each inward answer shape, each admitted answer shape, a mixed answer, a public answer, an unresolved
name (admitted, then judged by the address its document came from), the operator's loopback origins (never looked up), and every op path that
reads the gate: navigate's landing, a redirect, tabs list, ``js`` on a named target,
``http_get`` (refused, or pinned to the approved addresses), and the route's check
before a request.
"""

from __future__ import annotations

import asyncio
import socket
import threading
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest

from kiro_crew.browser_harness import host_vet, ops, url_gate

PUBLIC = "93.184.215.14"
#: ``CdpRelay.document_remote`` answers for one host: the document came from loopback,
#: from a public address, or from a proxy on its own port.
_REMOTE_LOOP = ("127.0.0.1", 80)
_REMOTE_PUBLIC = (PUBLIC, 80)
_REMOTE_PROXY = ("10.0.0.2", 3128)

#: host -> the addresses the scripted resolver answers with.
ANSWERS: dict[str, list[str]] = {
    "loop.example": ["127.0.0.1"],
    "loop6.example": ["::1"],
    "meta.example": ["169.254.169.254"],
    "mapped.example": ["::ffff:127.0.0.1"],
    "nat64loop.example": ["64:ff9b::7f00:1"],
    "nat64meta.example": ["64:ff9b::a9fe:a9fe"],
    "zero.example": ["0.0.0.0"],
    "zero6.example": ["::"],
    "ll4.example": ["169.254.10.1"],
    "imds6.example": ["fd00:ec2::254"],  # cloud metadata outside link-local
    "ecsmeta.example": ["100.100.100.200"],
    "gcemeta6.example": ["fd20:ce::254"],
    "mixed.example": [PUBLIC, "10.0.0.5", "127.0.0.1"],
    # Answers real networks give for ordinary names: admitted.
    "fakeip.example": ["198.18.0.7"],  # Clash / Surge / sing-box fake-ip TUN mode
    "dns64.example": ["64:ff9b::5db8:d822"],  # IPv6-only network with DNS64
    "nat64lan.example": ["64:ff9b::a00:5"],  # NAT64 of a private IPv4
    "lan.example": ["10.20.30.40"],  # split-horizon intranet
    "tailnet.example": ["100.101.102.103"],  # Tailscale MagicDNS
    "vpn.example": ["172.31.5.6"],  # VPN or private endpoint
    "lan192.example": ["192.168.1.10"],
    "ula.example": ["fd7a:115c:a1e0::1"],
    "public.example": [PUBLIC, "2606:2800:21f:cb07:6820:80da:af6b:8b2c"],
    # mDNS on macOS (Bonjour) and Windows: a ``.local`` name answers IPv6 link-local.
    "homeassistant.local": ["192.168.1.20", "fe80::1c2b:3cff:fe4d:5e6f%en0"],
    "raspberrypi.local": ["fe80::ba27:ebff:fe12:3456%en0"],
    "nas.local": ["192.168.1.30"],  # Linux nss-mdns4: IPv4 only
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
        "mapped.example",
        "nat64loop.example",
        "nat64meta.example",
        "zero.example",
        "zero6.example",
        "ll4.example",
        "imds6.example",
        "ecsmeta.example",
        "gcemeta6.example",
        "mixed.example",
    ],
)
def test_a_name_with_any_inward_answer_is_refused(lookups: list[str], host: str) -> None:
    check = run(host_vet.check_url(f"http://{host}:8080/x"))
    assert check is not None and check.inward is True
    assert lookups == [host]


@pytest.mark.parametrize(
    "host",
    [
        "fakeip.example",
        "dns64.example",
        "nat64lan.example",
        "lan.example",
        "tailnet.example",
        "vpn.example",
        "lan192.example",
        "ula.example",
        "homeassistant.local",
        "raspberrypi.local",
        "nas.local",
    ],
)
def test_a_name_with_a_private_benchmark_or_nat64_answer_is_admitted(
    lookups: list[str], host: str, tmp_path: Path
) -> None:
    """Fake-ip proxies, DNS64, intranet, VPN, tailnet and mDNS ``.local`` names keep browsing."""
    check = run(host_vet.check_url(f"https://{host}/x"))
    assert check == host_vet.HostCheck(False, tuple(ANSWERS[host]))
    browser = _Browser(f"https://{host}/x")
    browser.helpers["goto"] = {"frameId": "F"}
    browser.remote = (ANSWERS[host][0], 443)  # the landing check agrees with the answer
    out = run(ops.run_op("navigate", {"url": f"https://{host}/x"}, browser.ctx(tmp_path)))
    assert out["ok"] is True, out


@pytest.mark.parametrize(
    "url", ["http://10.0.0.5/", "http://10.0.0.5../", "http://[fd00::1]/", "http://198.18.0.7/"]
)
def test_a_literal_private_ip_url_is_still_refused(url: str) -> None:
    """Only DNS answers get the narrower rule; the literal gate is unchanged."""
    assert url_gate.url_allowed(url, frozenset(), 5476) is False


def test_a_name_with_only_public_answers_passes_with_them(lookups: list[str]) -> None:
    check = run(host_vet.check_url("https://Public.Example./a?b"))
    assert check == host_vet.HostCheck(False, tuple(ANSWERS["public.example"]))
    assert lookups == ["public.example"], "folded as the browser reads the host"


def test_an_unresolved_name_is_admitted_and_the_failure_is_cached(lookups: list[str]) -> None:
    """As before the lookup existed; one op checks a page several times, so a failure
    is reused within the TTL rather than costing a timeout at each check."""
    assert run(host_vet.check_url("https://nowhere.example/")) == host_vet.HostCheck(False, ())
    run(host_vet.check_url("https://nowhere.example/"))
    assert lookups == ["nowhere.example"]


def test_a_host_too_long_for_dns_is_not_asked_or_kept(lookups: list[str]) -> None:
    host = ("a" * 60 + ".") * 5 + "example"
    assert run(host_vet.check_url(f"https://{host}/")) == host_vet.HostCheck(False, ())
    assert lookups == [] and host_vet._cache == {}


def test_a_lookup_that_times_out_counts_as_unresolved(monkeypatch: pytest.MonkeyPatch) -> None:
    async def timed_out(_host: str) -> Sequence[str]:
        raise asyncio.TimeoutError  # what the lookup's wait_for raises past its budget

    monkeypatch.setattr(host_vet, "resolve", timed_out)
    monkeypatch.setattr(host_vet, "_cache", {})
    assert run(host_vet.check_url("https://slow.example/")) == host_vet.HostCheck(False, ())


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
        self.remote: tuple[str, int] | None = None
        self.remote_hosts: list[str] = []

    async def _remote_of(self, host: str, _port: int) -> tuple[str, int] | None:
        self.remote_hosts.append(host)
        return self.remote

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
            landing_inward=lambda url: host_vet.landing_inward(url, self._remote_of),
        )


@pytest.mark.parametrize("landed", ["http://meta.example/latest", "http://mixed.example/"])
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


@pytest.mark.parametrize(
    ("remote", "refused"),
    [(None, False), (_REMOTE_PUBLIC, False), (_REMOTE_PROXY, False), (_REMOTE_LOOP, True)],
)
def test_an_unresolved_name_opens_unless_its_document_came_from_inward(
    lookups: list[str], tmp_path: Path, remote: Any, refused: bool
) -> None:
    browser = _Browser("http://nowhere.example/")
    browser.helpers["goto"] = {"frameId": "F"}
    browser.remote = remote
    out = run(ops.run_op("navigate", {"url": "http://nowhere.example/"}, browser.ctx(tmp_path)))
    assert out["ok"] is (not refused), out
    assert (("goto", {"url": "about:blank"}) in browser.calls) is refused


#: Where Chrome's own lookup of a rebinding name sends it, after the gateway's lookup
#: answered a public address: this computer, the metadata services, the unspecified
#: address, on the URL's own port.
_REBOUND = [
    ("http://public.example/", ("127.0.0.1", 80)),
    ("http://public.example:8080/", ("127.0.0.1", 8080)),
    ("https://public.example/", ("[::1]", 443)),
    ("http://public.example/", ("0.0.0.0", 80)),
    ("http://public.example/latest/meta-data/", ("169.254.169.254", 80)),
    ("http://public.example/v2/credentials", ("169.254.170.2", 80)),
    ("http://public.example/", ("100.100.100.200", 80)),
    ("http://public.example/", ("[fd00:ec2::254]", 80)),
    ("http://public.example/", ("[::ffff:127.0.0.1]", 80)),
]


@pytest.mark.parametrize(("url", "remote"), _REBOUND)
def test_a_rebinding_name_that_resolved_public_is_refused_on_landing(
    lookups: list[str], tmp_path: Path, url: str, remote: tuple[str, int]
) -> None:
    """The gateway's lookup answered public; Chrome's own answered inward and loaded it."""
    browser = _Browser(url)
    browser.helpers["goto"] = {"frameId": "F"}
    browser.remote = remote
    out = run(ops.run_op("navigate", {"url": url}, browser.ctx(tmp_path)))
    assert out["ok"] is False and out["code"] == "redirect_refused", out
    assert browser.calls[-1] == ("goto", {"url": "about:blank"})
    assert browser.remote_hosts == ["public.example"]
    assert lookups == ["public.example"], "the gateway's own lookup answered public"


def test_a_read_of_a_rebound_page_is_refused(lookups: list[str], tmp_path: Path) -> None:
    """A tab that got there another way (``tabs new``, a link) is judged before a read."""
    browser = _Browser("http://public.example/")
    browser.remote = ("127.0.0.1", 80)
    out = run(ops.run_op("read", {}, browser.ctx(tmp_path)))
    assert out["ok"] is False and out["code"] == "redirect_refused", out


@pytest.mark.parametrize(
    "remote",
    [
        None,  # no document seen (bfcache, a tab Network was not on yet)
        ("", 0),  # from the cache or a service worker
        (PUBLIC, 443),  # the address the gateway's lookup answered
        ("2606:2800:21f:cb07:6820:80da:af6b:8b2c", 443),  # another public answer
        ("10.0.0.2", 443),  # a corporate or PAC proxy on 443
        ("10.0.0.2", 3128),  # a proxy on its own port
        ("127.0.0.1", 3128),  # a local proxy (cntlm, px) on its own port
        ("127.0.0.1", 8888),  # a local debugging proxy on its own port
        ("198.18.0.7", 443),  # a fake-ip TUN proxy
        ("[64:ff9b::5db8:d822]", 443),  # DNS64
        ("[fe80::1c2b:3cff:fe4d:5e6f]", 443),  # IPv6 link-local
    ],
)
def test_a_resolved_public_name_opens_from_a_public_proxy_or_private_remote(
    lookups: list[str], tmp_path: Path, remote: Any
) -> None:
    """Normal sites, and sites through a proxy, keep opening after the rebinding check."""
    browser = _Browser("https://public.example/")
    browser.helpers["goto"] = {"frameId": "F"}
    browser.remote = remote
    out = run(ops.run_op("navigate", {"url": "https://public.example/"}, browser.ctx(tmp_path)))
    assert out["ok"] is True, out
    assert ("goto", {"url": "about:blank"}) not in browser.calls


def test_a_redirect_between_public_names_opens(
    lookups: list[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(ANSWERS, "www.public.example", ["93.184.215.15"])
    browser = _Browser("https://www.public.example/home")
    browser.helpers["goto"] = {"frameId": "F"}
    browser.remote = ("93.184.215.15", 443)
    out = run(ops.run_op("navigate", {"url": "https://public.example/"}, browser.ctx(tmp_path)))
    assert out["ok"] is True and out["url"] == "https://www.public.example/home", out
    assert set(browser.remote_hosts) == {"www.public.example"}, "judged where it landed"


def test_the_remote_address_is_read_for_the_landed_host(lookups: list[str], tmp_path: Path) -> None:
    browser = _Browser("http://Nowhere.Example./x")
    browser.helpers["goto"] = {"frameId": "F"}
    browser.remote = _REMOTE_LOOP
    out = run(ops.run_op("navigate", {"url": "https://public.example/r"}, browser.ctx(tmp_path)))
    assert out["code"] == "redirect_refused"
    assert browser.remote_hosts == ["nowhere.example"]


#: Spellings a browser reads as host names (or refuses the URL) that the gate would
#: otherwise judge as a literal: Python's ``int(part, 0)`` folds the first four to an
#: address (three public, then loopback), and the last is a public one with two
#: trailing dots.
_NAME_SPELLINGS = [
    "1_572_395_022",
    "0b1011101101110001101011100001110",
    "+1572395022",
    "1_27.0.0.1",
    "93.184.215.14..",
]


@pytest.mark.parametrize("host", _NAME_SPELLINGS)
def test_a_host_a_browser_reads_as_a_name_is_judged_by_its_answers(
    lookups: list[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch, host: str
) -> None:
    monkeypatch.setitem(ANSWERS, host, ["127.0.0.1"])
    browser = _Browser("https://public.example/")
    browser.helpers["goto"] = {"frameId": "F"}
    browser.helpers["list_tabs"] = [{"targetId": "T-agent", "url": f"http://{host}/", "title": "t"}]
    ctx = browser.ctx(tmp_path)
    out = run(ops.run_op("navigate", {"url": f"http://{host}/"}, ctx))
    assert out.get("code") == "url_blocked" and "goto" not in [h for h, _ in browser.calls], out
    assert run(ops.run_op("tabs", {"action": "list"}, ctx))["tabs"] == []
    assert host in lookups


@pytest.mark.parametrize("host", _NAME_SPELLINGS)
def test_a_host_a_browser_reads_as_a_name_that_does_not_resolve_is_judged_on_landing(
    lookups: list[str], tmp_path: Path, host: str
) -> None:
    browser = _Browser(f"http://{host}/")
    browser.helpers["goto"] = {"frameId": "F"}
    browser.remote = _REMOTE_LOOP
    out = run(ops.run_op("navigate", {"url": f"http://{host}/"}, browser.ctx(tmp_path)))
    assert out.get("code") == "redirect_refused", out
    assert browser.remote_hosts == [host]


def test_the_gateways_own_origin_is_matched_as_the_browser_reads_the_host() -> None:
    own = ("http://93.184.216.14",)
    assert url_gate.url_allowed("http://1572395022./", frozenset(), 5476, own) is False
    assert url_gate.url_allowed("http://1_572_395_022/", frozenset(), 5476, own) is True


@pytest.mark.parametrize(
    ("url", "remote", "inward"),
    [
        ("http://a.example/", ("127.0.0.1", 80), True),
        ("https://a.example/", ("[::1]", 443), True),
        ("http://a.example:8080/", ("169.254.1.1", 8080), True),
        ("http://a.example/", ("[64:ff9b::7f00:1]", 80), True),
        ("http://a.example/", ("[::ffff:127.0.0.1]", 80), True),
        ("http://a.example/", ("0.0.0.0", 80), True),
        ("http://a.local/", ("[fe80::1c2b:3cff:fe4d:5e6f]", 80), False),  # an mDNS device
        ("http://a.example/", ("10.0.0.5", 80), False),  # an intranet server
        ("https://a.example/", ("198.18.0.7", 443), False),  # a fake-ip proxy's answer
        ("https://a.example/", ("[64:ff9b::5db8:d822]", 443), False),  # DNS64
        ("http://a.example/", ("10.0.0.5", 3128), False),  # a proxy on its own port
        ("http://a.example/", ("", 0), False),  # from the cache or a service worker
        ("http://a.example/", (PUBLIC, 80), False),
        ("http://a.example/", None, False),
    ],
)
def test_remote_is_inward_judges_only_a_direct_answer_on_the_urls_port(
    url: str, remote: Any, inward: bool
) -> None:
    assert host_vet.remote_is_inward(url, remote) is inward


def test_a_listed_loopback_origin_still_opens_and_is_never_looked_up(
    lookups: list[str], tmp_path: Path
) -> None:
    browser = _Browser("http://localhost:5173/app")
    browser.helpers["goto"] = {"frameId": "F"}
    browser.remote = ("127.0.0.1", 5173)  # the dev server the user opened on purpose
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
        {"targetId": "T-agent", "url": "http://meta.example/", "title": "metadata"},
        {"targetId": "T-agent", "url": "http://lan.example/", "title": "router"},
        {"targetId": "T-agent", "url": "https://public.example/", "title": "ok"},
    ]
    out = run(ops.run_op("tabs", {"action": "list"}, browser.ctx(tmp_path)))
    assert [t["title"] for t in out["tabs"]] == ["router", "ok"]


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
    ctx = browser.ctx(tmp_path, frozenset({"localhost:5173", "127.0.0.1:5173", "10.0.0.1:80"}))
    for url in (
        "https://public.example/a",
        "https://nowhere.example/a",
        "https://93.184.215.14/a",
        "http://127.0.0.1:5173/a",
        "http://10.0.0.1/a",
        "http://localhost:5173/a",
    ):
        assert run(raw_ops.http_get(ctx, {"url": url}))["ok"] is True, url
    sent = [kw.get("addresses") for h, kw in browser.calls if h == "http_get"]
    # Unresolved: an empty list, so the worker checks its own lookup. A literal, listed
    # or not, is pinned to the address the gate judged it as. A listed loopback name has
    # no address to judge: as before.
    assert sent == [ANSWERS["public.example"], [], [PUBLIC], ["127.0.0.1"], ["10.0.0.1"], None]


def test_the_worker_judges_an_answer_as_the_gateway_does() -> None:
    """``helper_worker`` cannot import this module, so it keeps a copy of the rule."""
    from kiro_crew.browser_harness import helper_worker

    shapes = [a for answers in ANSWERS.values() for a in answers]
    shapes += ["169.254.0.1", "::ffff:169.254.10.1", "64:ff9b::a9fe:a01", "FEBF::1", "fe80::1%"]
    shapes += ["fe80::zz", "[::1]", "not-an-address", "8.8.8.8", "100.64.0.1"]
    for address in shapes:
        expected = host_vet._answer_is_inward(address)
        assert helper_worker._answer_is_inward(address) is expected, address


def test_the_relay_keeps_each_tabs_document_remote_address_per_host() -> None:
    from kiro_crew.browser_harness import relay as relay_mod

    relay = relay_mod.CdpRelay()
    deliver = relay._tab_events("T1")

    def event(url: str, kind: str, ip: str, port: Any = 80, frame: str = "T1") -> dict[str, Any]:
        response = {"url": url, "remoteIPAddress": ip, "remotePort": port}
        params = {"frameId": frame, "type": kind, "response": response}
        return {"method": "Network.responseReceived", "params": params}

    run(deliver(event("http://A.example./", "Document", "127.0.0.1")))
    run(deliver(event("http://frame.example/", "Document", PUBLIC, frame="F")))  # a frame's
    run(deliver(event("http://a.example/x.js", "Script", PUBLIC)))  # not a document
    assert relay.document_remote("T1", "a.example", 80) == ("127.0.0.1", 80)
    assert relay.document_remote("T1", "frame.example", 80) == (PUBLIC, 80)
    assert relay.document_remote("T2", "a.example", 80) is None, "another tab's is its own"
    run(deliver(event("http://a.example/", "Document", PUBLIC, port=True)))  # a new main page
    assert relay.document_remote("T1", "a.example", 80) == (PUBLIC, 0)
    for n in range(relay_mod.DOC_REMOTE_HOSTS_MAX):
        run(deliver(event(f"http://h{n}.example/", "Document", PUBLIC)))
    assert relay.document_remote("T1", "frame.example", 80) is None, "the oldest goes first"
    relay.forget_target("T1")
    assert relay.document_remote("T1", "h1.example", 80) is None


def _doc(url: str, ip: str, port: int = 80, frame: str = "T1") -> dict[str, Any]:
    """A ``Network.responseReceived`` for a document in tab ``T1`` (main frame by default)."""
    response = {"url": url, "remoteIPAddress": ip, "remotePort": port}
    params = {"frameId": frame, "type": "Document", "response": response}
    return {"method": "Network.responseReceived", "params": params}


@pytest.mark.parametrize(
    "later",
    [
        _doc("http://public.example/frame", "", 0, frame="F"),  # a child frame from the cache
        _doc("http://public.example/frame", PUBLIC, frame="F"),  # a child frame, public
        _doc("http://public.example/", "", 0),  # the main page again, from the cache or a worker
    ],
)
def test_a_later_record_cannot_clear_an_inward_main_document(
    lookups: list[str], tmp_path: Path, later: dict[str, Any]
) -> None:
    """The main page came from loopback; a later record for its host must not admit it."""
    from kiro_crew.browser_harness import relay as relay_mod

    relay = relay_mod.CdpRelay()
    deliver = relay._tab_events("T1")
    run(deliver(_doc("http://public.example/", "127.0.0.1")))
    run(deliver(later))
    assert relay.document_remote("T1", "public.example", 80) == ("127.0.0.1", 80)
    browser = _Browser("http://public.example/")

    async def remote_of(host: str, port: int) -> Any:
        return relay.document_remote("T1", host, port)

    browser._remote_of = remote_of  # type: ignore[method-assign]
    out = run(ops.run_op("read", {}, browser.ctx(tmp_path)))
    assert out["ok"] is False and out["code"] == "redirect_refused", out


def test_a_new_main_document_from_a_public_address_clears_an_inward_record(
    lookups: list[str], tmp_path: Path
) -> None:
    """A host whose DNS honestly changes (a VPN turned off) opens on its next page."""
    from kiro_crew.browser_harness import relay as relay_mod

    relay = relay_mod.CdpRelay()
    deliver = relay._tab_events("T1")
    run(deliver(_doc("http://public.example/", "127.0.0.1")))
    run(deliver(_doc("http://public.example/", PUBLIC)))
    assert relay.document_remote("T1", "public.example", 80) == (PUBLIC, 80)
    browser = _Browser("http://public.example/")
    browser.helpers["goto"] = {"frameId": "T1"}

    async def remote_of(host: str, port: int) -> Any:
        return relay.document_remote("T1", host, port)

    browser._remote_of = remote_of  # type: ignore[method-assign]
    out = run(ops.run_op("navigate", {"url": "http://public.example/"}, browser.ctx(tmp_path)))
    assert out["ok"] is True, out


def test_a_public_page_with_cached_subframes_still_opens(
    lookups: list[str], tmp_path: Path
) -> None:
    from kiro_crew.browser_harness import relay as relay_mod

    relay = relay_mod.CdpRelay()
    deliver = relay._tab_events("T1")
    run(deliver(_doc("https://public.example/", PUBLIC, 443)))
    run(deliver(_doc("https://public.example/embed", "", 0, frame="F")))  # cached subframe
    run(deliver(_doc("https://public.example/", "", 0)))  # the main page from the cache
    browser = _Browser("https://public.example/")
    browser.helpers["goto"] = {"frameId": "T1"}

    async def remote_of(host: str, port: int) -> Any:
        return relay.document_remote("T1", host, port)

    browser._remote_of = remote_of  # type: ignore[method-assign]
    out = run(ops.run_op("navigate", {"url": "https://public.example/"}, browser.ctx(tmp_path)))
    assert out["ok"] is True, out


def _relay_browser(relay: Any, href: str) -> _Browser:
    browser = _Browser(href)

    async def remote_of(host: str, port: int) -> Any:
        return relay.document_remote("T1", host, port)

    browser._remote_of = remote_of  # type: ignore[method-assign]
    return browser


def test_a_frame_on_another_port_of_the_host_is_judged_by_its_own_record(
    lookups: list[str], tmp_path: Path
) -> None:
    """Two inward child frames of one host on different ports: each keeps its own record."""
    from kiro_crew.browser_harness import relay as relay_mod

    relay = relay_mod.CdpRelay()
    deliver = relay._tab_events("T1")
    run(deliver(_doc("http://public.example:8001/", "127.0.0.1", 8001, frame="F1")))
    run(deliver(_doc("http://public.example:8002/", "127.0.0.1", 8002, frame="F2")))
    assert relay.document_remote("T1", "public.example", 8002) == ("127.0.0.1", 8002)
    browser = _relay_browser(relay, "http://public.example:8002/")
    out = run(ops.run_op("read", {}, browser.ctx(tmp_path)))
    assert out["ok"] is False and out["code"] == "redirect_refused", out


def test_many_other_frames_never_push_out_an_inward_main_document(
    lookups: list[str], tmp_path: Path
) -> None:
    """A page that loads more child frames than the cap still has its inward record."""
    from kiro_crew.browser_harness import relay as relay_mod

    relay = relay_mod.CdpRelay()
    deliver = relay._tab_events("T1")
    run(deliver(_doc("http://public.example/", "127.0.0.1")))
    for n in range(relay_mod.DOC_REMOTE_HOSTS_MAX + 5):
        run(deliver(_doc(f"https://f{n}.example/", PUBLIC, 443, frame="F")))
    assert relay.document_remote("T1", "public.example", 80) == ("127.0.0.1", 80)
    assert relay.document_remote("T1", "f0.example", 443) is None, "a public record still goes"
    browser = _relay_browser(relay, "http://public.example/")
    out = run(ops.run_op("read", {}, browser.ctx(tmp_path)))
    assert out["ok"] is False and out["code"] == "redirect_refused", out


def test_a_listed_localhost_dev_server_in_the_relay_still_opens(
    lookups: list[str], tmp_path: Path
) -> None:
    """The user's own dev server answers from loopback and is never judged by its record."""
    from kiro_crew.browser_harness import relay as relay_mod

    relay = relay_mod.CdpRelay()
    deliver = relay._tab_events("T1")
    run(deliver(_doc("http://localhost:5173/", "127.0.0.1", 5173)))
    browser = _relay_browser(relay, "http://localhost:5173/app")
    browser.helpers["goto"] = {"frameId": "T1"}
    ctx = browser.ctx(tmp_path, frozenset({"localhost:5173"}))
    out = run(ops.run_op("navigate", {"url": "http://localhost:5173/app"}, ctx))
    assert out["ok"] is True, out
    assert lookups == []


def test_a_proxy_only_dns_host_in_the_relay_still_opens(lookups: list[str], tmp_path: Path) -> None:
    """A name that never resolves here, fetched through a proxy on its own port."""
    from kiro_crew.browser_harness import relay as relay_mod

    relay = relay_mod.CdpRelay()
    deliver = relay._tab_events("T1")
    run(deliver(_doc("https://nowhere.example/", "127.0.0.1", 3128)))  # a local proxy
    browser = _relay_browser(relay, "https://nowhere.example/")
    browser.helpers["goto"] = {"frameId": "T1"}
    out = run(ops.run_op("navigate", {"url": "https://nowhere.example/"}, browser.ctx(tmp_path)))
    assert out["ok"] is True, out


def test_ipv6_link_local_is_not_inward_but_ipv4_link_local_still_is() -> None:
    """An mDNS ``fe80::`` answer reaches a LAN device; ``169.254/16`` stays refused.

    The IPv6 metadata addresses stay refused too (``imds6.example`` and
    ``gcemeta6.example`` above)."""
    for lan in ("fe80::1", "fe80::ba27:ebff:fe12:3456%en0", "FEBF::1"):
        assert host_vet._answer_is_inward(lan) is False, lan
    for inward in ("169.254.0.1", "::ffff:169.254.10.1", "64:ff9b::a9fe:a01", "::1", "::"):
        assert host_vet._answer_is_inward(inward) is True, inward
    assert host_vet._answer_is_inward("fe80::1%") is False, "a scope id is stripped"
    assert host_vet._answer_is_inward("fe80::zz") is True, "not an address: fails closed"


class _HangingResolver:
    """``socket.getaddrinfo`` that blocks until released, then fails like a dead server."""

    def __init__(self) -> None:
        self.release = threading.Event()
        self.asked: list[str] = []
        self._lock = threading.Lock()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._entered: asyncio.Event | None = None

    def arm(self) -> asyncio.Event:
        """An event of the running loop, set once a lookup is blocking in the resolver."""
        self._loop = asyncio.get_running_loop()
        self._entered = asyncio.Event()
        return self._entered

    def __call__(self, host: Any, *_args: Any, **_kwargs: Any) -> list[Any]:
        with self._lock:
            self.asked.append(str(host))
        if self._loop is not None and self._entered is not None:
            self._loop.call_soon_threadsafe(self._entered.set)
        if not self.release.wait(60):  # bounded: a broken test ends, never hangs the run
            raise AssertionError("the test never released the resolver")
        raise socket.gaierror(socket.EAI_AGAIN, "resolver timed out")


@pytest.fixture
def hanging(monkeypatch: pytest.MonkeyPatch) -> Any:
    resolver = _HangingResolver()
    monkeypatch.setattr(socket, "getaddrinfo", resolver)
    monkeypatch.setattr(host_vet, "resolve", host_vet._getaddrinfo)  # the real lookup path
    monkeypatch.setattr(host_vet, "_cache", {})
    # Built before the short deadline starts: a cold pool's first build runs off the
    # loop and could outlast the deadline before any lookup reaches the resolver.
    host_vet._resolver_executor()
    monkeypatch.setattr(host_vet, "RESOLVE_TIMEOUT_S", 0.05)  # flake-ok: the budget under test
    try:
        yield resolver
    finally:
        resolver.release.set()


async def _drain(running: list[Any]) -> None:
    """Wait, while the loop still runs, for released lookups to finish (their failure is moot)."""
    for fut in running:
        try:
            await asyncio.wait_for(asyncio.wrap_future(fut), 30)
        except (OSError, asyncio.CancelledError):
            pass


def test_a_hanging_resolver_does_not_stall_unrelated_default_pool_work(
    hanging: _HangingResolver,
) -> None:
    hosts = [f"h{n}.hang.example" for n in range(8)]

    async def scenario() -> tuple[list[Any], int]:
        # One thread in the loop's default pool, like a gateway whose pool is busy.
        asyncio.get_running_loop().set_default_executor(ThreadPoolExecutor(max_workers=1))
        entered = hanging.arm()
        checks = asyncio.gather(*(host_vet.check_url(f"https://{h}/") for h in hosts))
        # A lookup is blocking now; the default pool must still answer at once.
        await asyncio.wait_for(entered.wait(), 30)
        unrelated = await asyncio.wait_for(asyncio.to_thread(lambda: 7), 30)
        results = await checks
        running = list(vars(host_vet).get("_inflight", {}).values())
        hanging.release.set()
        await _drain(running)
        return list(results), unrelated

    results, unrelated = asyncio.run(scenario())
    assert unrelated == 7, "the default pool still serves other work"
    assert results == [host_vet.HostCheck(False, ())] * len(hosts), "unresolved: admitted"


def test_parallel_checks_of_one_host_share_one_lookup(hanging: _HangingResolver) -> None:
    async def scenario() -> list[Any]:
        entered = hanging.arm()
        checks = asyncio.gather(*(host_vet._lookup("one.hang.example") for _ in range(6)))
        await asyncio.wait_for(entered.wait(), 30)  # the one lookup is in the resolver
        results = await checks
        running = list(vars(host_vet).get("_inflight", {}).values())
        hanging.release.set()
        await _drain(running)
        return list(results)

    results = asyncio.run(scenario())
    assert hanging.asked == ["one.hang.example"]
    assert results == [()] * 6
    assert vars(host_vet).get("_inflight") == {}, "a finished lookup is forgotten"


def test_a_scoped_link_local_answer_keeps_its_interface(monkeypatch: pytest.MonkeyPatch) -> None:
    """``http_get`` dials these strings; an unscoped ``fe80::`` cannot reach the device."""
    infos = [
        (socket.AF_INET6, socket.SOCK_STREAM, 6, "", ("fe80::ba27:ebff:fe12:3456", 0, 0, 2)),
        (socket.AF_INET6, socket.SOCK_STREAM, 6, "", ("fd7a:115c:a1e0::1", 0, 0, 0)),
        (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("192.168.1.20", 0)),
    ]
    monkeypatch.setattr(socket, "getaddrinfo", lambda *_a, **_k: infos)
    monkeypatch.setattr(socket, "if_indextoname", lambda index: {2: "en0"}[index])
    monkeypatch.setattr(host_vet, "resolve", host_vet._getaddrinfo)
    monkeypatch.setattr(host_vet, "_cache", {})
    check = run(host_vet.check_url("http://raspberrypi.local/"))
    assert check == host_vet.HostCheck(
        False, ("fe80::ba27:ebff:fe12:3456%en0", "fd7a:115c:a1e0::1", "192.168.1.20")
    )

    def gone(_index: int) -> str:
        raise OSError("no such interface")

    monkeypatch.setattr(socket, "if_indextoname", gone)
    assert host_vet._address(("fe80::1", 0, 0, 7)) == "fe80::1%7"


def test_the_lookup_pool_is_built_off_the_event_loop(monkeypatch: pytest.MonkeyPatch) -> None:
    """Building a pool starts threads and waits for them; the loop must not wait."""
    built_on: list[int] = []
    real = host_vet._resolver_executor

    def recording() -> Any:
        if vars(host_vet)["_pool"] is None:
            built_on.append(threading.get_ident())
        return real()

    monkeypatch.setattr(host_vet, "_pool", None)
    monkeypatch.setattr(host_vet, "_resolver_executor", recording)
    monkeypatch.setattr(socket, "getaddrinfo", lambda *_a, **_k: [])
    monkeypatch.setattr(host_vet, "resolve", host_vet._getaddrinfo)
    monkeypatch.setattr(host_vet, "_cache", {})

    async def scenario() -> int:
        await host_vet.check_url("https://cold.example/")
        return threading.get_ident()

    loop_thread = run(scenario())
    assert built_on and loop_thread not in built_on


def test_lookups_in_flight_are_capped_and_the_overflow_counts_as_unresolved(
    hanging: _HangingResolver, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(host_vet, "INFLIGHT_MAX", 3)

    async def scenario() -> list[Any]:
        results = await asyncio.gather(*(host_vet._lookup(f"h{n}.hang.example") for n in range(5)))
        running = list(vars(host_vet).get("_inflight", {}).values())
        assert len(running) == 3, "only the cap is held"
        hanging.release.set()
        await _drain(running)
        return list(results)

    assert run(scenario()) == [()] * 5, "every name, held or refused, is unresolved"
    assert len(hanging.asked) <= 3, "an overflow host never reaches the resolver"


@pytest.mark.parametrize("leave", [True, False])
def test_each_test_starts_with_no_lookup_in_flight(leave: bool) -> None:
    """The suite floor resets ``_inflight``: a lookup one test leaves is not joined later."""
    assert host_vet._inflight == {}
    if leave:
        import concurrent.futures

        host_vet._inflight["left.example"] = concurrent.futures.Future()
