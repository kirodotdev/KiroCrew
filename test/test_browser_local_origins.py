"""``dashboard.browser_local_origins``: the operator's local exception.

The ``browser`` tool refuses every non-public ``navigate`` target. This
setting lets the operator name exact loopback ``host:port`` origins (a Vite dev
server) the agent's browser may open anyway, and the Preview tab shows, or an
exact dev name (``myapp.test:80``) that answers loopback. These tests pin both halves:

* the coercer keeps only ``localhost`` / ``127.0.0.1`` / ``[::1]`` or a host name,
  with an explicit port, so no entry can widen the gate past one port;
* a listed name opens without the DNS check refusing its loopback answer, an
  unlisted one is still refused, and the gateway's port stays refused;
* the tool admits a listed origin, still refuses everything else (unlisted
  ports, alternate encodings, ``*.localhost``, userinfo tricks, private
  addresses), and refuses the gateway's own port even when it is listed.
"""

from __future__ import annotations

from typing import Any

import pytest

from kiro_crew.config.sections import coerce_browser_local_origins
from kiro_crew.mcp_tools import browser as mod

GATEWAY_PORT = 5476


@pytest.fixture(autouse=True)
def _tool_on(_floor_monkeypatch: pytest.MonkeyPatch) -> None:
    mp = _floor_monkeypatch
    mp.setattr(mod.mcp_core, "_session_key_header_error", lambda sk: None)
    mp.setattr(mod.mcp_core, "_vet_browse_governance", lambda s: None)
    mp.setattr(mod.mcp_core, "_resolve_session_key", lambda: "dashboard:chat-7-1")
    mp.setattr(mod.mcp_core, "_api_port", lambda: GATEWAY_PORT)


# --- coercer ---------------------------------------------------------------


def test_coercer_keeps_only_loopback_or_a_dev_name_with_explicit_port() -> None:
    raw = [
        "localhost:5173",
        " LOCALHOST:3000 ",  # trimmed + lowercased
        "127.0.0.1:08080",  # port rebuilt canonically
        "[::1]:4200",
        "localhost:5173",  # duplicate
        "localhost",  # no port -> would open every port
        "localhost:",  # empty port
        "localhost:0",
        "localhost:65536",
        "localhost:" + "9" * 5000,  # past int()'s digit limit: dropped, not raised
        "localhost:000080",  # six digits: over the length cap
        "localhost:+80",
        "localhost:８０",  # fullwidth digits
        "::1:4200",  # unbracketed IPv6
        "http://localhost:5173",  # scheme
        "localhost:5173/app",  # path
        "user@localhost:5173",  # userinfo
        "app.localhost:5173",  # *.localhost subdomain
        "0x7f000001:5173",  # alternate IPv4 encoding
        "127.0.0.2:5173",  # other loopback address: not one of the three spellings
        "192.168.1.10:5173",  # LAN (RFC 1918): kept
        "10.0.0.1:80",  # a home router: kept
        "172.16.5.4:443",  # kept
        "10.0.0.1",  # an address needs a port too
        "169.254.169.254:80",  # link-local: the cloud metadata service
        "100.64.0.1:80",  # CGNAT is not RFC 1918
        "172.32.0.1:80",  # just past 172.16.0.0/12
        "192.169.0.1:80",  # just past 192.168.0.0/16
        "11.0.0.1:80",  # a public address is never a local origin
        "010.0.0.1:80",  # leading zero: the browser reads it as octal
        "10.0.0.256:80",
        "0x0a000001:80",  # hex encoding of 10.0.0.1
        "167772161:80",  # decimal encoding of 10.0.0.1
        "*:5173",
        "*.test:80",  # wildcard name
        "myapp.test",  # a name needs a port too
        "2130706433:80",  # a decimal IPv4 is no name
        "myapp-.test:80",  # a label may not end with a hyphen
        "my_app.test:80",
        "a" * 250 + ".test:80",  # longer than DNS allows
        5173,
        None,
        "MyApp.Test:80",  # an owner-typed dev name, folded
        "app.lvh.me:3000",
        "kubernetes.docker.internal:6443",
    ]
    assert coerce_browser_local_origins(raw) == [
        "localhost:5173",
        "localhost:3000",
        "127.0.0.1:8080",
        "[::1]:4200",
        "192.168.1.10:5173",
        "10.0.0.1:80",
        "172.16.5.4:443",
        "myapp.test:80",
        "app.lvh.me:3000",
        "kubernetes.docker.internal:6443",
    ]


@pytest.mark.parametrize("raw", [None, "localhost:5173", {"localhost:5173": True}, 5173])
def test_coercer_fails_closed_on_non_list(raw: object) -> None:
    assert coerce_browser_local_origins(raw) == []


def test_loader_applies_the_coercer() -> None:
    from kiro_crew.config.loader import _build_dashboard_config

    dash = _build_dashboard_config(
        set(), {"browser_local_origins": ["localhost:5173", "10.0.0.5:80", "169.254.169.254:80"]}
    )
    assert dash.browser_local_origins == ["localhost:5173", "10.0.0.5:80"]
    assert _build_dashboard_config(set(), {}).browser_local_origins == []


# --- matcher ---------------------------------------------------------------

ALLOWED = frozenset({"localhost:5173", "127.0.0.1:8080", "[::1]:4200", f"localhost:{GATEWAY_PORT}"})


@pytest.mark.parametrize(
    "url",
    [
        "http://localhost:5173/",
        "http://localhost:5173/src/App.tsx?x=1#top",
        "HTTP://LOCALHOST:5173/",
        "https://localhost:5173/",
        "http://127.0.0.1:8080/",
        "http://[::1]:4200/",
    ],
)
def test_matcher_admits_listed_origins(url: str) -> None:
    assert mod._navigate_target_is_allowed_local(url, ALLOWED) is True


@pytest.mark.parametrize(
    "url",
    [
        "http://localhost:5174/",  # unlisted port
        "http://localhost/",  # default port 80, not listed
        "http://127.0.0.1:5173/",  # listed only as localhost: spellings are distinct
        "http://0x7f000001:8080/",  # alternate encoding of a listed address
        "http://2130706433:8080/",
        "http://app.localhost:5173/",  # *.localhost
        "http://localhost.:5173/",  # trailing-dot spelling
        "http://localhost:5173@169.254.169.254/",  # userinfo: host is IMDS
        "http://user@localhost:5173/",  # userinfo of any kind
        "http://localhost:5173\\@169.254.169.254/",  # parser differential
        "http://localhost:5173\t/",
        "ftp://localhost:5173/",
        "file:///etc/passwd",
        "http://localhost:99999/",  # invalid port
        "http://10.0.0.5:5173/",
        f"http://localhost:{GATEWAY_PORT}/api/spawn",  # gateway, even though listed
    ],
)
def test_matcher_refuses_everything_else(url: str) -> None:
    assert mod._navigate_target_is_allowed_local(url, ALLOWED) is False


def test_matcher_refuses_when_gateway_port_is_unknowable(monkeypatch: pytest.MonkeyPatch) -> None:
    def _boom() -> int:
        raise RuntimeError("no gateway")

    monkeypatch.setattr(mod.mcp_core, "_api_port", _boom)
    assert mod._navigate_target_is_allowed_local("http://localhost:5173/", ALLOWED) is False


def test_matcher_with_empty_allowlist_refuses_loopback() -> None:
    assert mod._navigate_target_is_allowed_local("http://localhost:5173/", frozenset()) is False


# --- tool end to end -------------------------------------------------------


def _recording_post(calls: list[str]):
    def _fake(session_key: str, op: str, args: dict, session_header: str, timeout_s: float):
        calls.append(args.get("url"))
        return 200, {"ok": True, "result": {"ok": True, "url": args.get("url"), "title": "Dev"}}

    return _fake


def test_tool_navigates_a_listed_dev_server(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []
    monkeypatch.setattr(mod, "_post_command", _recording_post(calls))
    monkeypatch.setattr(mod, "_allowed_local_origins", lambda: frozenset({"localhost:5173"}))

    out = mod.browser("browser", {"op": "navigate", "args": {"url": "http://localhost:5173/"}})

    assert calls == ["http://localhost:5173/"]
    assert out.startswith("Browser navigate:")


def _must_not_post(*_a: Any, **_k: Any):
    raise AssertionError("must not POST a refused navigate target")


def _refused(monkeypatch: pytest.MonkeyPatch, url: str, allowed: frozenset[str]) -> str:
    monkeypatch.setattr(mod, "_post_command", _must_not_post)
    monkeypatch.setattr(mod, "_allowed_local_origins", lambda: allowed)
    return mod.browser("browser", {"op": "navigate", "args": {"url": url}})


@pytest.mark.parametrize(
    "url",
    [
        "http://localhost:5174/",
        "http://169.254.169.254/",
        "http://0x7f000001:5173/",
        f"http://app.localhost:{GATEWAY_PORT}/",  # not a listable spelling: generic text
    ],
)
def test_tool_still_refuses_unlisted(monkeypatch: pytest.MonkeyPatch, url: str) -> None:
    out = _refused(monkeypatch, url, frozenset({"localhost:5173", f"localhost:{GATEWAY_PORT}"}))

    assert out == mod._URL_GATE_TEXT
    assert out.startswith("Error: the browser tool only opens public http(s) URLs")
    assert "dashboard.browser_local_origins" in out
    # The refusal names the Settings control AND the exact command, so the agent
    # can hand the user either route to add an origin without guessing.
    assert "Settings -> Browser -> Local preview origins" in out
    assert "`kirocrew config set dashboard.browser_local_origins '[\"localhost:5173\"]'`" in out


@pytest.mark.parametrize(
    "url",
    [
        f"http://localhost:{GATEWAY_PORT}/",
        f"http://localhost:{GATEWAY_PORT}/api/spawn",
        f"HTTP://LOCALHOST:{GATEWAY_PORT}/",
        f"https://localhost:{GATEWAY_PORT}/",
        f"http://127.0.0.1:{GATEWAY_PORT}/",
        f"http://[::1]:{GATEWAY_PORT}/",
    ],
)
@pytest.mark.parametrize(
    "allowed",
    [
        frozenset({"localhost:5173", f"localhost:{GATEWAY_PORT}"}),  # listed
        frozenset({"localhost:5173"}),  # not listed
        frozenset(),
    ],
    ids=["listed", "not-listed", "empty"],
)
def test_gateway_port_refusal_does_not_ask_to_list_it(
    monkeypatch: pytest.MonkeyPatch, url: str, allowed: frozenset[str]
) -> None:
    out = _refused(monkeypatch, url, allowed)

    assert out == mod._GATEWAY_PORT_GATE_TEXT.format(port=GATEWAY_PORT)
    assert f"port {GATEWAY_PORT} is this dashboard's own address" in out
    assert "even when it is listed" in out
    assert "browser_local_origins" not in out
    assert "ask them to add" not in out


@pytest.mark.parametrize(
    "url",
    ["http://localhost:5173/", "http://127.0.0.1:8080/", "http://[::1]:4200/", "http://localhost/"],
)
def test_unknown_gateway_port_refusal_says_no_local_origin_opens(
    monkeypatch: pytest.MonkeyPatch, url: str
) -> None:
    def _boom() -> int:
        raise RuntimeError("no gateway")

    monkeypatch.setattr(mod.mcp_core, "_api_port", _boom)
    out = _refused(monkeypatch, url, ALLOWED)

    assert out == mod._PORT_UNKNOWN_GATE_TEXT
    assert "cannot open any local origin right now" in out
    assert "browser_local_origins" not in out
    assert "ask them to add" not in out


@pytest.mark.parametrize(
    "url",
    [
        f"http://user@localhost:{GATEWAY_PORT}/",  # userinfo names no origin
        f"http://localhost:{GATEWAY_PORT}\\@169.254.169.254/",
        f"ftp://localhost:{GATEWAY_PORT}/",
        f"http://localhost.:{GATEWAY_PORT}/",
        "http://localhost:99999/",
    ],
)
def test_local_refusal_reason_ignores_urls_no_entry_can_name(url: str) -> None:
    from kiro_crew.browser_harness import url_gate

    assert url_gate.local_refusal_reason(url, GATEWAY_PORT) is None
    assert url_gate.local_refusal_reason(url, None) is None


def test_unknown_gateway_port_keeps_generic_text_for_non_loopback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(mod.mcp_core, "_api_port", lambda: (_ for _ in ()).throw(OSError()))
    assert _refused(monkeypatch, "http://10.0.0.5:5173/", ALLOWED) == mod._URL_GATE_TEXT


def test_allowed_local_origins_reads_config_and_fails_closed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from types import SimpleNamespace

    cfg = SimpleNamespace(dashboard=SimpleNamespace(browser_local_origins=["localhost:5173"]))
    monkeypatch.setattr(mod.KiroCrewConfig, "load", classmethod(lambda cls: cfg))
    assert mod._allowed_local_origins() == frozenset({"localhost:5173"})

    def _broken(cls: type) -> Any:
        raise OSError("unreadable")

    monkeypatch.setattr(mod.KiroCrewConfig, "load", classmethod(_broken))
    assert mod._allowed_local_origins() == frozenset()


# --- a listed dev name, through the gateway's route -----------------------------

_DEV_ANSWERS = {
    "myapp.test": ["127.0.0.1"],  # Laravel Valet / dnsmasq
    "app.lvh.me": ["127.0.0.1"],
    "kubernetes.docker.internal": ["127.0.0.1"],
    "127.0.0.1.nip.io": ["127.0.0.1"],
    "other.test": ["127.0.0.1"],
}


class _Sup:
    def __init__(self) -> None:
        from unittest.mock import MagicMock

        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.relay = MagicMock()
        self.relay.agent_targets.return_value = ["T1"]
        self.relay.context_of.return_value = ""
        self.relay.document_remote.return_value = ("127.0.0.1", 80)
        self.tab = {"targetId": "T1", "url": "about:blank", "title": "t"}
        self.token = ""

    def status(self) -> dict[str, Any]:
        return {"browser": {"kind": "kiro_chromium", "headless": True}, "connection": "connected"}

    async def call(self, helper: str, **kwargs: Any) -> Any:
        self.calls.append((helper, kwargs))
        if helper == "goto":
            self.tab["url"] = kwargs.get("url", "")
            return {"frameId": "F"}
        if helper in ("js", "js_isolated"):
            expression = kwargs.get("expression", "")
            if ".stamp(" in expression:  # the navigate's commit marker
                self.token = expression.rsplit('"', 2)[-2]
                return True
            if ".state(" in expression:  # the page committed, fresh
                return {"readyState": "complete", "stale": "", "href": self.tab["url"]}
            return {"url": self.tab["url"], "title": "Dev", "nodes": []}
        if helper == "current_tab":
            return self.tab
        if helper in ("closed_secret_count", "frame_owner_count"):
            return 0
        return {}


@pytest.fixture
def route(monkeypatch: pytest.MonkeyPatch) -> Any:
    """``browser_ops.api_browser_op`` with a scripted resolver, list and browser."""
    import json

    from aiohttp import web
    from aiohttp.test_utils import make_mocked_request

    from kiro_crew.browser_harness import host_vet
    from kiro_crew.browser_harness import live_hub as hub_mod
    from kiro_crew.dashboard.handlers import browser_ops

    asked: list[str] = []

    async def _resolve(host: str) -> list[str]:
        asked.append(host)
        return _DEV_ANSWERS.get(host, ["93.184.215.14"])

    monkeypatch.setattr(host_vet, "resolve", _resolve)
    monkeypatch.setattr(host_vet, "_cache", {})
    listed = frozenset(
        {"myapp.test:80", "app.lvh.me:3000", "kubernetes.docker.internal:6443"}
        | {f"myapp.test:{GATEWAY_PORT}"}
    )
    monkeypatch.setattr(browser_ops, "_local_origins_and_port", lambda: (listed, GATEWAY_PORT))
    sup = _Sup()

    async def _supervisor(_hub: Any, _key: str) -> Any:
        return sup

    async def _start(self: Any, key: str, _relay: Any, _target: str, **kw: Any) -> None:
        sess = self._session(key)
        sess.url, sess.title = kw.get("url", ""), kw.get("title", "")

    monkeypatch.setattr(browser_ops, "_supervisor", _supervisor)
    monkeypatch.setattr(hub_mod.LiveHub, "start_stream", _start)

    async def _op(op: str, args: dict[str, Any]) -> dict[str, Any]:
        # The browser tool sends its body key as the X-Session-Key header too.
        req = make_mocked_request(
            "POST", "/api/browser/op", app=web.Application(), headers={"X-Session-Key": "k"}
        )
        req["internal_auth"] = True
        req._read_bytes = json.dumps({"op": op, "session_key": "k", "args": args}).encode()
        return json.loads((await browser_ops.api_browser_op(req)).body)

    return _op, sup, asked


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "url",
    [
        "http://myapp.test/",
        "http://MyApp.Test:80/dashboard",
        "http://app.lvh.me:3000/",
        "https://kubernetes.docker.internal:6443/version",
    ],
)
async def test_a_listed_dev_name_that_answers_loopback_opens(route: Any, url: str) -> None:
    op, sup, asked = route
    body = await op("navigate", {"url": url})
    assert body.get("ok") is True, body
    gotos = [kw.get("url") for helper, kw in sup.calls if helper == "goto"]
    assert gotos and "about:blank" not in gotos, "the landing was blanked"
    assert asked == [], "a listed name is never looked up"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "url",
    [
        "http://other.test/",  # unlisted name answering loopback
        "http://127.0.0.1.nip.io:8080/",  # unlisted, nip.io
        "http://myapp.test:8080/",  # listed name, unlisted port
        f"http://myapp.test:{GATEWAY_PORT}/api/spawn",  # the gateway's port, though listed
        "http://myapp.test.:80/",  # trailing-dot spelling is not the listed entry
    ],
)
async def test_an_unlisted_dev_name_or_the_gateway_port_stays_refused(route: Any, url: str) -> None:
    op, sup, _asked = route
    body = await op("navigate", {"url": url})
    assert body.get("ok") is False and body.get("code") == "url_blocked", body
    assert sup.calls == [], "refused before the browser is touched"


def test_a_listed_name_on_an_origin_the_gateway_trusts_as_itself_is_refused() -> None:
    from kiro_crew.browser_harness import url_gate

    listed = frozenset({"crew.example.com:443", "ip6-localhost:8080", "ip6-loopback:8080"})
    own = ("https://crew.example.com", "http://ip6-localhost:8080", "http://ip6-loopback:8080")
    for url in (
        "https://crew.example.com/",
        "http://ip6-localhost:8080/",
        "http://ip6-loopback:8080/",
    ):
        assert url_gate.url_allowed(url, listed, GATEWAY_PORT, own) is False, url
        assert url_gate.url_allowed(url, listed, GATEWAY_PORT) is True, url


def test_a_name_entry_is_capped_at_the_length_the_settings_editor_accepts() -> None:
    """A longer entry kept by the loader would make every later Settings edit fail."""
    from kiro_crew.config.sections import BROWSER_LOCAL_ORIGIN_MAX_LEN
    from kiro_crew.dashboard.handlers.core import _EDITABLE_CONFIG

    spec = _EDITABLE_CONFIG["dashboard.browser_local_origins"]
    assert spec["max_item_len"] == BROWSER_LOCAL_ORIGIN_MAX_LEN
    fits = "a" * (BROWSER_LOCAL_ORIGIN_MAX_LEN - len(".test:80")) + ".test:80"
    assert coerce_browser_local_origins([fits, "b" + fits]) == [fits]


# --- a listed private-network address (a router's admin page) -------------------

_LAN_LISTED = frozenset({"10.0.0.1:80", "192.168.1.20:5000", f"10.0.0.205:{GATEWAY_PORT}"})


@pytest.mark.parametrize(
    "url",
    [
        "http://10.0.0.1/",
        "http://10.0.0.1:80/at_a_glance.jst",  # where the router's login redirects
        "HTTP://10.0.0.1/at_a_glance.jst",
        "http://192.168.1.20:5000/",
    ],
)
def test_a_listed_private_address_opens_and_its_redirect_landing_is_admitted(
    monkeypatch: pytest.MonkeyPatch, url: str
) -> None:
    from kiro_crew.browser_harness import url_gate
    from kiro_crew.dashboard.handlers import browser_ops

    assert url_gate.url_allowed(url, _LAN_LISTED, GATEWAY_PORT) is True
    monkeypatch.setattr(browser_ops, "_local_origins_and_port", lambda: (_LAN_LISTED, GATEWAY_PORT))
    assert browser_ops.committed_url_allowed(url) is True

    calls: list[str] = []
    monkeypatch.setattr(mod, "_post_command", _recording_post(calls))
    monkeypatch.setattr(mod, "_allowed_local_origins", lambda: _LAN_LISTED)
    out = mod.browser("browser", {"op": "navigate", "args": {"url": url}})
    assert calls == [url] and out.startswith("Browser navigate:")


@pytest.mark.parametrize(
    "url",
    [
        "http://10.0.0.1:8080/",  # listed address, unlisted port
        "https://10.0.0.1/",  # https defaults to 443, not the listed 80
        "http://10.0.0.2/",  # a neighbour on the same LAN
        "http://010.0.0.1/",  # octal spelling: the browser reads 8.0.0.1
        "http://0x0a000001/",  # hex spelling of the listed address
        "http://167772161/",  # decimal spelling of the listed address
        "http://10.0.0.1.nip.io/",  # a name that answers the address is not the entry
        "http://user@10.0.0.1/",  # userinfo names no origin
        "http://169.254.169.254/latest/meta-data/",  # metadata stays refused
        f"http://10.0.0.205:{GATEWAY_PORT}/api/spawn",  # the gateway on its LAN address
    ],
)
def test_everything_but_the_listed_private_origin_stays_refused(
    monkeypatch: pytest.MonkeyPatch, url: str
) -> None:
    from kiro_crew.browser_harness import url_gate
    from kiro_crew.dashboard.handlers import browser_ops

    # Two of these are public targets in their own right, judged as such: a NAME
    # (DNS judges where it points) and an octal spelling the browser reads as 8.0.0.1.
    # Neither may ever match the listed 10.0.0.1:80.
    if url not in ("http://10.0.0.1.nip.io/", "http://010.0.0.1/"):
        assert url_gate.url_allowed(url, _LAN_LISTED, GATEWAY_PORT) is False
        monkeypatch.setattr(
            browser_ops, "_local_origins_and_port", lambda: (_LAN_LISTED, GATEWAY_PORT)
        )
        assert browser_ops.committed_url_allowed(url) is False
        assert _refused(monkeypatch, url, _LAN_LISTED).startswith("Error:")
    assert url_gate.target_is_allowed_local(url, _LAN_LISTED, GATEWAY_PORT) is False


def test_a_private_address_is_refused_when_nothing_is_listed() -> None:
    from kiro_crew.browser_harness import url_gate

    assert url_gate.url_allowed("http://10.0.0.1/", frozenset(), GATEWAY_PORT) is False
    assert url_gate.url_allowed("http://10.0.0.1/", _LAN_LISTED, None) is False


def test_a_listed_private_address_is_never_mapped_to_loopback() -> None:
    from kiro_crew.config.sections import browser_local_hostnames

    assert browser_local_hostnames(["10.0.0.1:80", "myapp.test:80", "localhost:5173"]) == {
        "myapp.test"
    }
