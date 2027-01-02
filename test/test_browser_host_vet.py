"""The URL gate's second pass (``browser_harness.host_vet``): a host NAME must not resolve inward.

``url_gate`` admits a DNS name by spelling alone; the gateway resolves it, with a
scripted resolver here, and refuses it when any answer is loopback, unspecified or
IPv4 link-local (also inside an IPv4-mapped or NAT64 address). Private, CGNAT, ULA,
IPv6 link-local (an mDNS ``.local`` answer), benchmark (fake-ip proxy) and NAT64
answers are admitted, and a literal private IP is still refused by ``url_gate``.
The lookup runs on its own pool, one in flight per host.
Pinned: each inward answer shape, each admitted answer shape, a mixed answer, a public answer, an unresolved
name (admitted), the address each page's document came from, the operator's loopback origins (never looked up), and every op path that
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

from kiro_crew.browser_harness import frames, host_vet, ops, url_gate

PUBLIC = "93.184.215.14"
#: What Chrome can name as a document's remote address: the document came from loopback,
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
    "eksmeta6.example": ["fd00:ec2::23"],  # AWS EKS Pod Identity over IPv6
    "azurewire.example": ["168.63.129.16"],  # Azure wire server
    "ocimeta.example": ["192.0.0.192"],  # OCI metadata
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
        "eksmeta6.example",
        "azurewire.example",
        "ocimeta.example",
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
        #: The real relay's record of tab ``T1`` answers instead of ``remote``, when given.
        self.relay: Any = None

    async def _came_inward(self, url: str) -> bool:
        self.remote_hosts.append(str(url_gate.public_dns_name(url)))
        if self.relay is not None:
            return bool(await self.relay.came_from_inward("T1"))
        return host_vet.remote_is_inward(url, self.remote)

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
            landing_inward=lambda url, _target="", _frame="", _loader="": host_vet.landing_inward(
                url, lambda: self._came_inward(url)
            ),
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


@pytest.mark.parametrize(
    ("url", "remote"),
    [
        ("http://public.example/", ("127.0.0.1", 80)),
        ("http://public.example:8080/", ("127.0.0.1", 8080)),
        ("https://public.example/", ("[::1]", 443)),
        ("http://public.example/", ("0.0.0.0", 80)),
        ("http://public.example/", ("169.254.169.254", 80)),
        ("http://public.example/", ("169.254.170.2", 80)),
        ("http://public.example/", ("100.100.100.200", 80)),
        ("http://public.example/", ("[fd00:ec2::254]", 80)),
        ("http://public.example/", ("[::ffff:127.0.0.1]", 80)),
    ],
)
@pytest.mark.parametrize("op", ["navigate", "read"])
def test_a_resolved_name_is_judged_by_where_its_document_came_from(
    lookups: list[str], tmp_path: Path, url: str, remote: tuple[str, int], op: str
) -> None:
    browser = _Browser(url)
    browser.helpers["goto"] = {"frameId": "F"}
    browser.remote = remote
    out = run(ops.run_op(op, {"url": url} if op == "navigate" else {}, browser.ctx(tmp_path)))
    assert out["ok"] is False and out["code"] == "redirect_refused", out
    assert browser.calls[-1] == ("goto", {"url": "about:blank"})
    assert set(lookups) == {"public.example"}


@pytest.mark.parametrize(
    "remote",
    [
        None,  # no document seen
        ("", 0),  # a service worker
        (PUBLIC, 443),
        ("[2606:2800:21f:cb07:6820:80da:af6b:8b2c]", 443),
        ("10.0.0.2", 443),  # a company proxy on 443
        ("10.0.0.2", 3128),
        ("127.0.0.1", 3128),  # a proxy on this computer
        ("198.18.0.7", 443),  # a fake-ip TUN proxy
        ("[64:ff9b::5db8:d822]", 443),  # DNS64
        ("[fe80::1c2b:3cff:fe4d:5e6f]", 443),
    ],
)
def test_a_public_page_opens_directly_or_through_a_proxy(
    lookups: list[str], tmp_path: Path, remote: Any
) -> None:
    browser = _Browser("https://public.example/")
    browser.helpers["goto"] = {"frameId": "F"}
    browser.remote = remote
    out = run(ops.run_op("navigate", {"url": "https://public.example/"}, browser.ctx(tmp_path)))
    assert out["ok"] is True, out
    assert ("goto", {"url": "about:blank"}) not in browser.calls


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
    browser.remote = ("127.0.0.1", 5173)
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


@pytest.mark.parametrize(
    "address",
    [
        "fd00:ec2::23",  # AWS EKS Pod Identity over IPv6
        "168.63.129.16",  # Azure wire server
        "::ffff:168.63.129.16",
        "64:ff9b::a83f:8110",
        "192.0.0.192",  # OCI metadata
        "::ffff:192.0.0.192",
        "64:ff9b::c000:c0",
    ],
)
def test_more_cloud_metadata_answers_are_inward_on_both_sides(address: str) -> None:
    from kiro_crew.browser_harness import helper_worker

    assert host_vet._answer_is_inward(address) is True, address
    assert helper_worker._answer_is_inward(address) is True, address


@pytest.mark.parametrize(
    "url",
    [
        "http://168.63.129.16/",  # Azure wire server: is_global, so only the list refuses it
        "http://168.63.129.16./",
        "http://2822734096/",
        "http://0xa83f8110/",
        "http://0250.077.0201.020/",
        "http://168.63.33040/",
        "http://168.4161808/",
        "http://[::ffff:168.63.129.16]/",
        "http://[64:ff9b::168.63.129.16]/",
        "http://[2002:a83f:8110::]/",  # 6to4 of it
        "http://192.0.0.192/",
        "http://[fd00:ec2::23]/",
    ],
)
def test_a_metadata_address_written_as_a_literal_is_refused_by_the_gate(url: str) -> None:
    assert url_gate.target_is_public(url) is False, url
    assert url_gate.url_allowed(url, frozenset(), 8080) is False, url


def test_public_literals_next_to_the_metadata_addresses_stay_allowed() -> None:
    for url in ("http://168.63.129.17/", "http://168.63.129.15/", f"http://{PUBLIC}/"):
        assert url_gate.url_allowed(url, frozenset(), 8080) is True, url
    assert host_vet._METADATA is url_gate._METADATA


def test_private_cgnat_ula_and_public_answers_next_to_them_stay_admitted() -> None:
    from kiro_crew.browser_harness import helper_worker

    assert helper_worker._METADATA == host_vet._METADATA
    for address in ("10.0.0.5", "100.64.0.1", "fd12::1", "fd00:ec2::24", "168.63.129.17"):
        assert host_vet._answer_is_inward(address) is False, address
    for address in ("192.0.0.191", "192.0.0.193", PUBLIC, "8.8.8.8"):
        assert host_vet._answer_is_inward(address) is False, address


def _doc(
    ip: str,
    port: int = 80,
    loader: str = "L1",
    *,
    url: str = "http://public.example/",
    kind: str = "Document",
    extra: bool = False,
    cached: bool = False,
) -> dict[str, Any]:
    """A response in tab ``T1``, its page's or a frame's."""
    response = {"url": url, "remoteIPAddress": ip, "remotePort": port, "fromDiskCache": cached}
    params = {"type": kind, "response": response, "requestId": loader, "loaderId": loader}
    more = {"hasExtraInfo": extra}
    return {"method": "Network.responseReceived", "params": {**params, **more}}


def _route(space: str, status: int = 200, request: str = "L1", **headers: str) -> dict[str, Any]:
    """What Chrome adds about a response: the address space of its own connection."""
    params = {"requestId": request, "statusCode": status, "resourceIPAddressSpace": space}
    return {
        "method": "Network.responseReceivedExtraInfo",
        "params": {**params, "headers": headers},
    }


def _tree(*frames: tuple[str, str, str]) -> dict[str, Any]:
    """Chrome's frame tree: the tab's page, then its frames, as ``(id, loader id, origin)``."""
    page, *rest = [
        {"frame": {"id": i, "loaderId": n, "securityOrigin": o, "url": o}} for i, n, o in frames
    ]
    return {"frameTree": {**page, "childFrames": rest}}


_SITE = "http://public.example/"
_LOOP = ("127.0.0.1", 80)
_HOP = {"Location": _SITE}
_PAGE = ("T1", "L1", _SITE)
_KEPT = _doc(*_LOOP, cached=True)


def _relay(*events: dict[str, Any], shows: dict[str, Any] | None = None) -> Any:
    from kiro_crew.browser_harness import relay as relay_mod

    relay = relay_mod.CdpRelay()
    relay.trees = {"S": shows or _tree(_PAGE)}  # type: ignore[attr-defined]

    async def send(_method: str, _params: Any = None, sid: Any = None, **_kw: Any) -> Any:
        tree = relay.trees[sid]  # type: ignore[attr-defined]
        if isinstance(tree, Exception):
            raise tree
        return tree

    relay.send = send  # type: ignore[method-assign]
    relay._adopted["T1"] = "S"
    deliver = relay._tab_events("T1")
    for event in events:
        run(deliver(event))
    return relay


@pytest.mark.parametrize(
    ("events", "shows", "opens"),
    [
        ([_doc(*_LOOP)], _tree(_PAGE), False),
        ([_doc(*_LOOP, url="http://PUBLIC.example.:80/")], _tree(_PAGE), False),
        ([_doc(*_LOOP, kind="Script")], _tree(_PAGE), True),
        ([_doc(PUBLIC)], _tree(_PAGE), True),
        ([_doc("")], _tree(_PAGE), True),  # a service worker's, which names no address
        ([_route("Loopback"), _doc(*_LOOP, extra=True)], _tree(_PAGE), False),
        ([_doc(*_LOOP, extra=True), _route("Loopback")], _tree(_PAGE), False),
        ([_route("Loopback"), _doc("127.0.0.1", 7890, extra=True)], _tree(_PAGE), False),
        ([_doc("127.0.0.1", 7890, extra=True), _route("Loopback")], _tree(_PAGE), False),
        ([_doc("127.0.0.1", 7890, extra=True), _route("Unknown")], _tree(_PAGE), True),
        (
            [
                _route("Unknown", request="L0"),
                _doc("127.0.0.1", 7890, "L0"),
                _doc("127.0.0.1", 7890, cached=True),
            ],
            _tree(_PAGE),
            True,
        ),
        (
            [
                _route("Loopback", request="L0"),
                _doc("127.0.0.1", 7890, "L0"),
                _doc("127.0.0.1", 7890, cached=True),
            ],
            _tree(_PAGE),
            False,
        ),
        # What counts is the document the tab shows: not a download, a load that was stopped or
        # a later page, and the one that is gone back to without a load.
        ([_doc(PUBLIC), _doc(*_LOOP, "L2")], _tree(_PAGE), True),
        ([_doc(*_LOOP), _doc(PUBLIC, 80, "L2")], _tree(_PAGE), False),
        ([_doc(*_LOOP), _doc(PUBLIC, 80, "L2")], _tree(("T1", "L2", _SITE)), True),
        # The walker reads a frame of the page's own origin in place; not another one's.
        ([_doc(*_LOOP, "L2")], _tree(_PAGE, ("F", "L2", _SITE)), False),
        ([_doc(*_LOOP, "L2")], _tree(_PAGE, ("F", "L2", "http://lan.example/")), True),
        ([_doc(*_LOOP, "L2")], _tree(_PAGE, ("F", "L2", "://")), True),  # a sandboxed one
        ([_doc(*_LOOP, "L2")], _tree(("T1", "L1", "://"), ("F", "L2", "://")), True),
        # A proxy on this computer, on the URL's own port: in either order of the events.
        ([_route("Unknown"), _doc(*_LOOP, extra=True)], _tree(_PAGE), True),
        ([_doc(*_LOOP, extra=True), _route("Unknown")], _tree(_PAGE), True),
        ([_route("Unknown", request="other"), _doc(*_LOOP)], _tree(_PAGE), False),
        ([_route("Unknown", 302), _doc(*_LOOP)], _tree(_PAGE), True),  # names no other page
        # The same page from Chrome's cache: it does not say again that a proxy fetched it.
        ([_route("Unknown", request="L0"), _doc(*_LOOP, "L0"), _KEPT], _tree(_PAGE), True),
        (
            [_doc(*_LOOP, "L0", extra=True), _route("Unknown", request="L0"), _KEPT],
            _tree(_PAGE),
            True,
        ),
        ([_route("Loopback", request="L0"), _doc(*_LOOP, "L0"), _KEPT], _tree(_PAGE), False),
        ([_KEPT], _tree(_PAGE), False),
        # Only a hop came through the proxy, not the page.
        ([_route("Unknown", 302, **_HOP), _doc(*_LOOP)], _tree(_PAGE), False),
        (
            [_route("Unknown", 302, **_HOP), _doc(*_LOOP, extra=True), _route("Loopback")],
            _tree(_PAGE),
            False,
        ),
    ],
)
def test_the_relays_record_decides_whether_the_page_is_read(
    lookups: list[str],
    tmp_path: Path,
    events: list[dict[str, Any]],
    shows: dict[str, Any],
    opens: bool,
) -> None:
    browser = _Browser(_SITE)
    browser.relay = _relay(*events, shows=shows)
    refused = run(ops._refuse_current_url(browser.ctx(tmp_path)))
    assert (refused or {}).get("code") == (None if opens else "redirect_refused")


def _asked(relay: Any, frame: str = "", tab: str = "T1") -> bool:
    return bool(run(relay.came_from_inward(tab, frame)))


def test_each_frame_is_judged_by_the_document_it_shows() -> None:
    relay = _relay(_doc(*_LOOP, "L2"), shows=_tree(_PAGE, ("F1", "L2", _SITE), ("F2", "L3", _SITE)))
    assert _asked(relay, "F1") and not _asked(relay, "F2")
    assert _asked(relay, "gone"), "the browser does not say what it shows"
    assert not _asked(relay, "F1", tab="T2"), "a tab with no such document asks nothing"
    nest = {"frame": {"id": "F3", "loaderId": "L2", "securityOrigin": _SITE}}
    outer = {
        "frame": {"id": "F2", "loaderId": "L3", "securityOrigin": _SITE},
        "childFrames": [nest],
    }
    for child, seen in (
        (nest, True),
        ({"frame": {**nest["frame"], "securityOrigin": "http://b.example"}}, False),
    ):
        outer["childFrames"] = [child]
        relay.trees["S"] = {"frameTree": {**_tree(_PAGE)["frameTree"], "childFrames": [outer]}}
        assert _asked(relay, "F2") is seen, "the walker reads a frame of its own site in it"
    relay.trees["S"] = _tree(_PAGE, ("F1", "L9", _SITE))  # the frame went on
    assert not _asked(relay, "F1") and not _asked(relay)
    relay.trees["S"] = TimeoutError()
    assert _asked(relay)
    deliver = relay._tab_events("T1")
    relay.forget_target("T1")
    for event in (_doc(*_LOOP), _route("Loopback")):  # still on their way when it closed
        run(deliver(event))
    assert relay.inward_documents == {} and relay._proxied == {} and not _asked(relay)


def test_past_its_bound_a_page_is_read_only_where_it_was_seen_to_come_from_elsewhere(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from kiro_crew.browser_harness import relay as relay_mod

    monkeypatch.setattr(relay_mod, "DOCUMENTS_MAX", 3)
    monkeypatch.setattr(relay_mod, "ROUTES_MAX", 64)
    relay = _relay()
    deliver = relay._tab_events("T1")
    for n in range(90):
        run(deliver(_doc(*_LOOP, f"P{n}", extra=True)))
        run(deliver(_route("Unknown", request=f"P{n}")))
    assert relay.inward_documents == {} and len(relay._proxied["T1"]) == 64
    run(deliver(_doc(*_LOOP)))  # the page on show, then many that never come to be
    for n in range(90):
        run(deliver(_doc(*_LOOP, f"N{n}")))
    assert list(relay.inward_documents["T1"]) == ["N87", "N88", "N89"]
    assert _asked(relay), "it is still refused"
    run(deliver(_doc(PUBLIC, 80, "L2", url="http://next.example/")))
    blank = {"frame": {"id": "B", "loaderId": "?", "url": "about:blank", "securityOrigin": _SITE}}
    relay.trees["S"] = _tree(("T1", "L2", _SITE))
    relay.trees["S"]["frameTree"]["childFrames"] = [blank]
    assert not _asked(relay), "the next page opens"
    for n in range(3):
        run(deliver(_doc(*_LOOP, f"Q{n}", extra=True)))
    for n in range(3):
        run(deliver(_route("Unknown", request=f"Q{n}")))
    assert relay.inward_documents == {"T1": {}} and len(relay._other_documents["T1"]) == 3
    relay.trees["S"] = _tree(_PAGE)
    assert _asked(relay), "nothing is forgotten when the last one turns out to be a proxy's"
    relay.forget_target("T1")
    assert (relay.inward_documents, relay._other_documents, relay._documents_lost) == (
        {},
        {},
        set(),
    )


def test_the_relay_listens_on_a_frame_with_its_own_session() -> None:
    from kiro_crew.browser_harness import relay as relay_mod

    sent: list[tuple[str, Any]] = []
    heard: list[Any] = []

    async def scenario() -> None:
        relay = relay_mod.CdpRelay()

        async def send(method: str, _params: Any = None, sid: Any = None, **_kw: Any) -> Any:
            sent.append((method, sid))
            if method == "Page.getFrameTree":
                return _tree(("F", "L2", _SITE)) if sid == "S-frame" else _tree(_PAGE)
            return {"sessionId": "S-tab"}

        async def hook(*told: Any) -> None:
            heard.append(told)

        relay.send = send  # type: ignore[method-assign]
        relay.on_tab_event = hook
        await relay._adopt("T1")
        deliver = relay._tab_events("T1")
        frame = {"sessionId": "S-frame", "targetInfo": {"targetId": "F", "type": "iframe"}}
        on_tab = {"sessionId": "S-tab", "params": frame}
        relay._own_sessions["S-frame"] = deliver
        await deliver({"method": "Target.attachedToTarget", **on_tab})
        await asyncio.gather(*relay._callbacks)
        await deliver({**_doc(*_LOOP, "L2"), "sessionId": "S-frame"})
        await deliver({"method": "Network.requestWillBeSent", "sessionId": "S-frame"})
        assert heard == [], "the tab's own hook hears of its own session only"
        await deliver({"method": "Network.requestWillBeSent", "sessionId": "S-tab"})
        assert await relay.came_from_inward("T1", "F") == frames.Source.INWARD
        assert await relay.came_from_inward("T1") == frames.Source.OPEN
        del relay._own_sessions["S-frame"]
        await deliver({"method": "Target.detachedFromTarget", **on_tab})
        assert relay._frame_sessions == {"T1": {}}

    run(scenario())
    for sid in ("S-tab", "S-frame"):
        assert [m for m, s in sent if s == sid and m.startswith(("Network.", "Target."))] == [
            "Network.enable",
            "Target.setAutoAttach",
        ]
    assert len(heard) == 1


def test_a_document_waits_for_its_route_and_is_refused_when_none_comes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from kiro_crew.browser_harness import relay as relay_mod

    async def asked(*, then: dict[str, Any] | None, port: int = 80) -> bool:
        relay = relay_mod.CdpRelay()

        async def send(*_a: Any, **_kw: Any) -> Any:
            return _tree(_PAGE)

        relay.send = send  # type: ignore[method-assign]
        relay._adopted["T1"] = "S"
        deliver = relay._tab_events("T1")
        await deliver(_doc("127.0.0.1", port, extra=True))
        answer = asyncio.ensure_future(relay.came_from_inward("T1"))
        if then is not None:
            await asyncio.sleep(0)
            assert not answer.done()
            await deliver(then)
        return bool(await answer)

    assert run(asked(then=_route("Unknown"))) is False
    assert run(asked(then=_route("Loopback"))) is True

    async def moves_on() -> bool:
        relay = relay_mod.CdpRelay()
        shows = [_tree(_PAGE), _tree(("T1", "L2", _SITE))]

        async def send(*_a: Any, **_kw: Any) -> Any:
            return shows.pop(0)

        relay.send = send  # type: ignore[method-assign]
        relay._adopted["T1"] = "S"
        await relay._tab_events("T1")(_doc(*_LOOP, extra=True))
        return bool(await relay.came_from_inward("T1"))

    assert run(moves_on()) is False, "another page is on show by then"

    async def meanwhile(*events: dict[str, Any], answers: bool) -> bool:
        relay = relay_mod.CdpRelay()
        relay._adopted["T1"] = "S"
        deliver = relay._tab_events("T1")

        async def send(*_a: Any, **_kw: Any) -> Any:
            for event in events:
                await deliver(event)
            if not answers:
                await asyncio.Event().wait()
            return _tree(("T1", "L2", _SITE))

        relay.send = send  # type: ignore[method-assign]
        await deliver(_doc(*_LOOP, extra=True))
        return bool(await relay.came_from_inward("T1"))

    assert run(meanwhile(_route("Unknown"), _doc(*_LOOP, "L2"), answers=True)) is True
    monkeypatch.setattr(relay_mod, "ROUTE_WAIT_SECS", 0)
    assert run(asked(then=None, port=7890)) is False
    assert run(asked(then=None)) is True
    assert run(meanwhile(_route("Unknown"), answers=False)) is False, "it was a proxy's"
    assert run(meanwhile(answers=False)) is True


def test_a_frame_a_tab_row_and_a_named_target_are_judged_by_their_document_too(
    lookups: list[str], tmp_path: Path
) -> None:
    from dataclasses import replace
    from types import SimpleNamespace

    from kiro_crew.browser_harness import raw_ops, tabs_op, upload

    url = "http://public.example/"
    asked: list[tuple[str, str]] = []

    async def landing_inward(
        _url: str, target: str = "", frame: str = "", loader: str = ""
    ) -> bool:
        asked.append((target, frame))
        return (target, frame) in (("", "F"), ("T-two", ""), ("T-two", "F"))

    browser = _Browser("https://public.example/")
    infos = [
        {"targetId": "T-one", "type": "page", "url": url},
        {"targetId": "T-two", "type": "page", "url": url},
        {"targetId": "F", "type": "iframe", "url": url, "parentId": "T-two"},
        {"targetId": "G", "type": "iframe", "url": url, "parentId": "T-one"},
    ]
    browser.helpers["cdp"] = {"targetInfos": infos}
    browser.helpers["list_tabs"] = infos[:2]
    ctx = replace(
        browser.ctx(tmp_path),
        landing_inward=landing_inward,
        agent_targets=lambda: ["T-one", "T-two"],
        frames=lambda: SimpleNamespace(frame_of={1: "F", 2: "G"}.get),
    )
    assert run(ops._frame_url_allowed(ctx, url, "F")) is False
    assert run(ops._frame_url_allowed(ctx, url, "G")) is True
    assert run(upload._refuse_frame(ctx, url, "F"))["code"] == "frame_refused"
    assert run(upload._refuse_frame(ctx, url, "G")) is None
    assert [t["target_id"] for t in run(tabs_op.run(ctx, {}))["tabs"]] == ["T-one"]
    asked.clear()
    for target in ("T-one", "G"):
        assert run(raw_ops._refuse_named_target(ctx, target)) is None, target
    for target in ("T-two", "F"):
        refused = run(raw_ops._refuse_named_target(ctx, target))
        assert refused is not None and refused["code"] == "url_blocked", target
    assert asked == [("T-one", ""), ("T-one", "G"), ("T-two", ""), ("T-two", "F")]
    found = run(raw_ops.iframe_target(ctx, {"url_substr": "public"}))
    assert found["target_id"] == "G", "one that js would refuse is passed over"
    infos[3]["url"] = "about:srcdoc"  # nothing here says whose address it has
    assert run(raw_ops._refuse_named_target(ctx, "G"))["code"] == "url_blocked"
    assert run(raw_ops.iframe_target(ctx, {"url_substr": "srcdoc"}))["target_id"] is None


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


@pytest.mark.parametrize(
    "transition,typed,refresh",
    [
        ("link", False, True),
        ("link", True, False),
        ("form_submit", False, False),
        (None, False, False),
    ],
)
@pytest.mark.asyncio
async def test_popup_adoption_observes_the_shown_document(
    transition: str | None, typed: bool, refresh: bool
) -> None:
    from kiro_crew.browser_harness.relay import CdpRelay

    relay = CdpRelay()
    relay._agent_targets.append("opener")
    entered, release = asyncio.Event(), asyncio.Event()
    methods = []
    tree = _tree(_PAGE)

    async def attach(*_args: Any) -> str:
        return "S"

    async def send(method: str, *_args: Any, **_kw: Any) -> Any:
        methods.append(method)
        if method == "Page.getFrameTree":
            return tree
        if method == "Page.getNavigationHistory":
            return {"entries": [{"transitionType": transition}], "currentIndex": 0}
        if method == "Page.reload":
            tree["frameTree"]["frame"]["loaderId"] = "new"
            await relay._tab_events("T1")(_doc(PUBLIC, loader="new"))
        return {}

    async def adopted(*_args: str) -> None:
        assert await asyncio.create_task(relay.came_from_inward("T1"))
        entered.set()
        await release.wait()

    async def unsent(_target: str) -> bool:
        return typed

    relay.attach = attach  # type: ignore[method-assign]
    relay.send = send  # type: ignore[method-assign]
    relay.holds_unsent = unsent  # type: ignore[method-assign]
    relay.on_tab_adopted = adopted
    await relay._observe_popup({"type": "page", "targetId": "T1", "openerId": "opener"})
    await entered.wait()
    answer = asyncio.create_task(relay.came_from_inward("T1"))
    await asyncio.sleep(0)
    try:
        assert not answer.done()
    finally:
        release.set()
    assert bool(await answer) is not refresh
    assert methods.count("Page.reload") == int(refresh)
    assert await relay.shown_document("T1") == ("new" if refresh else "L1")


@pytest.mark.parametrize("blank", ["about:blank", "about:srcdoc"])
def test_blank_documents_share_the_parent_and_blank_pages_judge_nested_documents(
    blank: str,
) -> None:
    tree = _tree(_PAGE, ("F", "L2", blank))
    tree["frameTree"]["childFrames"][0]["frame"]["parentId"] = "T1"
    assert _asked(_relay(_doc(*_LOOP), shows=tree), "F")
    assert not _asked(_relay(_doc(PUBLIC), shows=tree), "F")
    tree = _tree(("T1", "L0", blank), ("F", "L2", _SITE))
    assert _asked(_relay(_doc(*_LOOP, "L2"), shows=tree))
    assert not _asked(_relay(shows=tree))

    async def listed(url: str) -> bool:
        return url == _SITE

    relay = _relay(_doc(*_LOOP, "L2"), shows=tree)
    assert not run(relay.came_from_inward("T1", listed=listed)), "a listed dev page in it"


def test_frame_id_matches_the_document_in_its_own_process() -> None:
    relay = _relay(_doc(*_LOOP, "L2"))
    relay._frame_sessions["T1"] = {"F": "SF"}
    relay.trees["SF"] = _tree(("F", "L2", "https://other.example/"))
    relay.trees["SF"]["frameTree"]["frame"]["url"] += "#section"
    assert run(relay.came_from_inward("T1", "F", "L2"))
    assert not run(relay.came_from_inward("T1", "T1", "L1"))


def test_changed_documents_supply_neither_a_tab_row_nor_a_navigation_title(
    tmp_path: Path, lookups: list[str]
) -> None:
    from kiro_crew.browser_harness import tabs_op

    browser = _Browser(_SITE)
    ctx = browser.ctx(tmp_path)
    documents = iter(str(i) for i in range(20))

    async def document(_target: str = "") -> str:
        return next(documents)

    ctx.shown_document = document
    browser.helpers["list_tabs"] = [{"targetId": "T-agent", "url": _SITE, "title": "old"}]

    async def reporting() -> list[dict[str, Any]]:
        return [{"targetId": "child", "url": _SITE, "title": "old"}]

    ctx.reporting_tabs = reporting
    assert run(tabs_op.run(ctx, {})) == {"ok": True, "tabs": []}
    assert run(ops.navigate_to(ctx, _SITE, label="Open"))["code"] == "nav_timeout"


def _blank_relay(origin: str | None, known: bool) -> Any:
    tree = _tree(("T1", "L1", "about:blank"), ("F", "L2", _SITE))
    relay = _relay(*([_doc(*_LOOP, "L2")] if known else []), shows=tree)
    relay._documents_lost.add("T1")
    relay.inward_documents.setdefault("T1", {})
    read = relay.send

    async def send(method: str, params: dict[str, Any], sid: str) -> Any:
        if method == "Page.createIsolatedWorld":
            assert params["frameId"] == "T1"
            return {"executionContextId": 7}
        if method == "Runtime.evaluate":
            assert params["contextId"] == 7 and params["expression"] == "self.origin"
            return {"result": {"value": origin}}
        return await read(method, params, sid)

    relay.send = send
    return relay


@pytest.mark.parametrize(
    "origin,known,want",
    [
        (_SITE, True, 1),
        (_SITE, False, 2),
        ("https://else.example", True, 0),
        ("null", True, 0),
        (None, True, 2),
    ],
)
def test_blank_page_selects_frames_by_effective_origin(
    origin: str | None, known: bool, want: int
) -> None:
    relay = _blank_relay(origin, known)
    assert run(relay.came_from_inward("T1")) == want


def test_nested_frame_selects_its_own_loader() -> None:
    relay = _relay(_doc(*_LOOP, "L2"))
    relay._frame_sessions["T1"] = {"outer": "SF"}
    relay.trees["SF"] = _tree(("outer", "L0", _SITE), ("F", "L2", _SITE), ("G", "L3", _SITE))
    assert run(relay.came_from_inward("T1", "G", "L3")) == 0
    assert run(relay.came_from_inward("T1", "F", "L2")) == 1
    assert run(relay.came_from_inward("T1", "G", "old")) == 2
    assert (
        run(_relay(shows={}).came_from_inward("T1", "G", "old")) == 2
    ), "a named loader is compared"


@pytest.mark.parametrize("known", [True, False])
def test_blank_tab_list_includes_only_the_ordinary_tab(tmp_path: Path, known: bool) -> None:
    from kiro_crew.browser_harness import tabs_op

    browser = _Browser("about:blank")
    relay = _blank_relay(_SITE, known)
    ctx = browser.ctx(tmp_path)
    ctx.agent_targets = lambda: ["ordinary", "T1"]
    ctx.shown_document = relay.shown_document

    async def source(_url: str, target: str, frame: str, loader: str = "") -> int:
        return int(await relay.came_from_inward(target, frame, loader))

    ctx.landing_inward = source
    browser.helpers["list_tabs"] = [
        {"targetId": tab, "url": "about:blank"} for tab in ctx.agent_targets()
    ]
    assert [row["target_id"] for row in run(tabs_op.run(ctx, {}))["tabs"]] == ["ordinary"]


@pytest.mark.parametrize("source,visible", [(0, True), (1, False), (2, False)])
def test_blank_tab_visibility_follows_document_verdict(
    tmp_path: Path, source: int, visible: bool
) -> None:
    from unittest.mock import AsyncMock

    from kiro_crew.browser_harness import tabs_op

    ctx = _Browser("about:blank").ctx(tmp_path)
    ctx.landing_inward = AsyncMock(return_value=source)
    assert run(tabs_op._shown(ctx, {"targetId": "T1", "url": "about:blank"})) is visible
    ctx.landing_inward.assert_awaited_once()


@pytest.mark.parametrize("known", [False, True])
def test_blank_page_refusal_moves_only_a_confirmed_inward_document(
    tmp_path: Path, known: bool
) -> None:
    from unittest.mock import AsyncMock

    browser = _Browser("about:blank")
    ctx = browser.ctx(tmp_path)
    relay = _blank_relay(_SITE, known)

    async def source(_url: str, _target: str, frame: str, loader: str = "") -> int:
        return int(await relay.came_from_inward("T1", frame, loader))

    ctx.landing_inward = AsyncMock(side_effect=source)
    ctx.shown_document = AsyncMock(side_effect=AssertionError("one verdict per refusal"))
    assert run(ops._refuse_current_url(ctx))["code"] == "redirect_refused"
    assert ("goto" in [name for name, _ in browser.calls]) is known
    ctx.landing_inward.assert_awaited_once()


def test_a_route_that_comes_while_the_list_is_read_counts() -> None:
    relay = _relay(_doc(*_LOOP, extra=True), shows=_tree(_PAGE))

    async def listed(_url: str) -> bool:
        relay._note_route("T1", _route("Unknown")["params"])
        return False

    assert run(relay.came_from_inward("T1", listed=listed)) == 0


@pytest.mark.parametrize("frame", ["", "F"])
def test_a_refused_frame_leaves_the_page_around_it(tmp_path: Path, frame: str) -> None:
    browser = _Browser(_SITE)
    ctx = browser.ctx(tmp_path)

    async def inward(*_where: str) -> int:
        return frames.Source.INWARD

    ctx.landing_inward = inward
    refused = run(ops._refuse_committed_url(ctx, _SITE, frame))
    assert refused is not None and refused["code"] == "redirect_refused"
    assert ("goto" in [name for name, _ in browser.calls]) is (not frame)


def test_blank_page_waits_for_a_proxy_route_before_asking_its_origin() -> None:
    relay = _relay(
        _doc(*_LOOP, "L2", extra=True), shows=_tree(("T1", "L1", "about:blank"), ("F", "L2", _SITE))
    )
    read, came = relay.send, relay._came_from

    async def send(method: str, params: Any, sid: str) -> Any:
        assert method == "Page.getFrameTree", "a proxied document needs no origin lookup"
        return await read(method, params, sid)

    def route(target: str, at: Any) -> Any:
        known = came(target, at)
        if known is False:
            asyncio.get_running_loop().call_soon(
                relay._note_route, target, _route("Unknown", request="L2")["params"]
            )
        return known

    relay.send, relay._came_from = send, route
    assert run(relay.came_from_inward("T1")) == 0


@pytest.mark.parametrize(
    "shape", ["its own", "written by the page", "a PDF", "in a process", "empty"]
)
@pytest.mark.parametrize("moved", ["", "/private", "?step=2"])
def test_input_goes_to_a_document_only_at_the_address_that_was_judged(
    lookups: list[str], monkeypatch: pytest.MonkeyPatch, shape: str, moved: str
) -> None:
    """A page can give itself another address, with no load, while the first one is judged.
    Another query is the same page to a grant."""
    from types import SimpleNamespace

    from kiro_crew.browser_harness import frame_check, helper_worker
    from kiro_crew.dashboard.handlers import browser_ops

    monkeypatch.setattr(browser_ops, "_local_origins_and_port", lambda: (frozenset(), 1))
    judged = "https://public.example/open"
    shown = "https://public.example/private" if moved == "/private" else judged + moved
    blank, pdf = "about:srcdoc", helper_worker._NO_ADDRESS[1] + "index.html"
    inner = {"written by the page": blank, "a PDF": pdf, "empty": ""}.get(shape, shown)
    top = {"id": "T1", "loaderId": "L1", "url": shown, "securityOrigin": "https://public.example"}
    child = {"id": "F", "loaderId": "L2", "url": inner, "parentId": "T1", "securityOrigin": "://"}
    relay = _relay(shows={"frameTree": {"frame": top, "childFrames": [{"frame": child}]}})
    if shape in ("in a process", "a PDF", "empty"):
        relay._frame_sessions["T1"] = {"F": "SF"}
        relay.trees["S"] = {"frameTree": {"frame": top}}
        relay.trees["SF"] = {"frameTree": {"frame": child}}

    async def call(name: str, **_kw: Any) -> Any:
        return [[judged, "F", "L2"]] if name == "landing_url" else {"targetId": "T1"}

    browser = SimpleNamespace(relay=relay, call=call)
    ctx = browser_ops.build_context("k", browser, sites=("https://public.example/open*",))
    aimed = run(frame_check.aim(ctx, (5, 6)))
    if moved == "/private":
        assert aimed["code"] == "site_not_allowed"
    else:
        assert aimed == [(5, 6)]


@pytest.mark.parametrize("where", ["in the page", "in a process"])
def test_a_frame_the_page_wrote_waits_for_no_other_frame(lookups: list[str], where: str) -> None:
    """The page around it gives its address; a frame of another site need not answer."""
    top = {"id": "T1", "loaderId": "L1", "url": "https://public.example/"}
    child = {"id": "F", "loaderId": "L2", "url": "about:srcdoc", "parentId": "T1"}
    kids = [{"frame": child}] if where == "in the page" else []
    relay = _relay(shows={"frameTree": {"frame": top, "childFrames": kids}})
    relay.trees["BUSY"] = asyncio.TimeoutError()
    relay._frame_sessions["T1"] = {"AD": "BUSY"}
    if not kids:
        relay.trees["SF"] = {"frameTree": {"frame": child}}
        relay._frame_sessions["T1"] = {"F": "SF", "AD": "BUSY"}
    source = run(relay.came_from_inward("T1", "F", "L2", url=top["url"]))
    assert source == frames.Source.OPEN


def test_a_popup_stays_open_however_many_documents_its_frames_load(
    lookups: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.browser_harness import relay as relay_mod

    monkeypatch.setattr(relay_mod, "DOCUMENTS_MAX", 3)
    relay = _relay()
    relay.inward_documents["T1"] = {}
    relay._documents_lost.add("T1")  # a popup: what it showed before is not known
    deliver = relay._tab_events("T1")

    def loads(frame: str, loader: str) -> None:
        event = _doc(PUBLIC, loader=loader)
        event["params"]["frameId"] = frame
        run(deliver(event))

    loads("T1", "L1")
    for n in range(9):
        loads(f"AD{n}", f"N{n}")
    assert not _asked(relay) and len(relay._other_documents["T1"]) == 3
    relay.trees["S"] = _tree(("T1", "L0", _SITE))
    assert _asked(relay), "a page that was not seen is still unknown"


@pytest.mark.parametrize("answers", [True, False])
def test_a_slow_page_is_waited_for_and_one_that_never_answers_is_refused(
    lookups: list[str], monkeypatch: pytest.MonkeyPatch, answers: bool
) -> None:
    """The time a route may take does not bound how long a busy page takes to name its frames."""
    from kiro_crew.browser_harness import relay as relay_mod

    monkeypatch.setattr(relay_mod, "ROUTE_WAIT_SECS", 0)
    if not answers:
        monkeypatch.setattr(relay_mod, "SEND_TIMEOUT_SECS", 0.1)  # flake-ok: nothing ever answers
    frame = {"id": "T1", "loaderId": "L1", "url": "https://public.example/"}
    relay = _relay(shows={"frameTree": {"frame": frame}})
    read = relay.send

    async def busy(method: str, params: Any = None, session_id: str | None = None) -> Any:
        await (asyncio.sleep(0.3) if answers else asyncio.Event().wait())
        return await read(method, params, session_id)

    relay.send = busy  # type: ignore[method-assign]
    source = run(relay.came_from_inward("T1", "T1", "L1", url=frame["url"]))
    assert source == (frames.Source.OPEN if answers else frames.Source.UNKNOWN)


@pytest.mark.parametrize("kind", ["a PDF", "empty"])
@pytest.mark.parametrize("inward", [False, True])
def test_a_document_with_no_address_is_judged_by_the_source_of_the_one_around_it(
    kind: str, inward: bool
) -> None:
    """The browser's own viewer is a frame inside the PDF it shows."""
    from kiro_crew.browser_harness import helper_worker

    url = helper_worker._NO_ADDRESS[1] + "index.html" if kind == "a PDF" else ""
    relay = _relay(_doc(*(_LOOP if inward else (PUBLIC, 80)), "L2"))
    pdf = {"id": "F", "loaderId": "L2", "url": _SITE, "parentId": "T1", "securityOrigin": "://"}
    viewer = {"id": "V", "loaderId": "L3", "url": url, "parentId": "F", "securityOrigin": "://"}
    relay.trees["S"] = _tree(_PAGE)
    relay.trees["SF"] = {"frameTree": {"frame": pdf}}
    relay.trees["SV"] = {"frameTree": {"frame": viewer}}
    relay._frame_sessions["T1"] = {"F": "SF", "V": "SV"}
    assert bool(run(relay.came_from_inward("T1", "V", "L3", None, _SITE))) is inward


def test_the_relay_and_the_worker_read_an_address_alike() -> None:
    from kiro_crew.browser_harness import helper_worker, relay

    assert relay._NO_ADDRESS == helper_worker._NO_ADDRESS
