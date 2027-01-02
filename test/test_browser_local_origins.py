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
    assert "Settings -> Browser -> More -> Local addresses" in out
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
        from unittest.mock import AsyncMock, MagicMock

        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.relay = MagicMock()
        self.relay.agent_targets.return_value = ["T1"]
        self.relay.context_of.return_value = ""
        self.relay.inward_documents = {"T1": {"doc": None}}
        self.relay.shown_document = AsyncMock(return_value="doc")
        self.relay.came_from_inward = AsyncMock(return_value=True)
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
        if not url_gate.may_be_named(url, GATEWAY_PORT):  # else the gateway, asked above, answers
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


# --- a local address the owner names in the chat --------------------------------


@pytest.mark.parametrize(
    ("words", "named"),
    [
        ("open localhost:5173", {"localhost:5173"}),
        ("open http://LOCALHOST:5173/login?next=/x, then log in", {"localhost:5173"}),
        ("look at `127.0.0.1:8080`.", {"127.0.0.1:8080"}),
        ("打开localhost:3000看看", {"localhost:3000"}),
        ("打开 localhost：5173 看看", {"localhost:5173"}),  # a Chinese keyboard's colon
        ("open localhost:80", {"localhost:80"}),
        ("is it localhost:5173?", {"localhost:5173"}),
        # A pattern is no address, and so no mark is taken off one, not even emphasis.
        ("review localhost:517* and localhost:517… and *.localhost:5173", set()),
        ("open **localhost:5173** or _localhost:5173_", set()),
        ("open localhost:51{73,74} or {sub}localhost:5173", set()),
        ("open http://[::1]:5173/", {"[::1]:5173"}),
        ("open [::1]:5173", {"[::1]:5173"}),
        ("open localhost:5173/login?next=https://example.com", {"localhost:5173"}),
        ("open localhost:5173/?q=" + "x" * 2500, {"localhost:5173"}),
        ("打开localhost:5173然后看package.json", {"localhost:5173"}),
        ("(localhost:5173), please", {"localhost:5173"}),
        ("[localhost:5173], or [[::1]:80] now", {"localhost:5173", "[::1]:80"}),
        ("[dev]localhost:5173, [dev].localhost:5173 or [localhost:5173].example", set()),
        ("my router is https://192.168.1.1", {"192.168.1.1:443"}),
        ("打开 http://192.168.1.1。", {"192.168.1.1:80"}),
        # Host and port are read whole, and a part of either is none: browsers read these marks
        # as more of a host, and a port ends where the text ends, however far off it stands.
        ("打开 http://192.168.1.1，登录", set()),
        ("open dev。localhost:5173, dev．localhost:5173 or dev，localhost:5173", set()),
        ("open dev-localhost:5173 or élocalhost:5173 or ａlocalhost:5173", set()),
        ("open dev.例localhost:5173, dev-例localhost:5173 or 例.localhost:5173", set()),
        (
            "open localhost:8,080 or localhost:517３ or localhost:5173🚀 or http://localhost: 80",
            set(),
        ),
        ("打开localhost:5173，然后看看", {"localhost:5173"}),
        ("open http://localhost:5173/📄.html", {"localhost:5173"}),
        ("open http://localhost:5173/users/{id}?to=me@home", {"localhost:5173"}),
        ("localhost" + " " * 36 + "51730", {"localhost:51730"}),
        ("localhost" + " " * 36 + "517301", set()),
        ("打开localhost:5173和localhost:3000", {"localhost:5173", "localhost:3000"}),
        # As speech is written down: a host, and a port on the same line.
        ("open localhost 5173.", {"localhost:5173"}),
        ("open localhost 5173, then log in", {"localhost:5173"}),
        ("打开 localhost 5173，看看", {"localhost:5173"}),
        ("打开 localhost 5173的首页", {"localhost:5173"}),
        ("open localhost port 5173", {"localhost:5173"}),
        ("open localhost port 80!", {"localhost:80"}),
        # After a URL, a port word names a port; a number alone leaves the default.
        ("open http://localhost port 5173", {"localhost:5173"}),
        ("open http://localhost 5173, then log in", {"localhost:80"}),
        ("Load http://localhost 1000 times", {"localhost:80"}),
        ("open http://[::1] port 5173", {"[::1]:5173"}),
        ("打开 http://localhost 端口 5173", {"localhost:5173"}),
        ("check http://localhost port 517* and http://127.0.0.1 port 99999", set()),
        (
            "open http://localhost, port 5173 or http://127.0.0.1/, port 5173",
            {"localhost:5173", "127.0.0.1:5173"},
        ),
        ("打开「http://localhost/」端口5173", {"localhost:5173"}),
        ("打开 http://localhost/端口5173", {"localhost:80"}),
        ("open http://localhost/ port 5173", {"localhost:5173"}),
        ("open `http://localhost` port 5173", {"localhost:5173"}),
        ("open http://localhost/app port 5173", {"localhost:80"}),
        ("open http://localhost/端口5173", {"localhost:80"}),
        ("http://localhost 포트폴리오 페이지를 열어줘", {"localhost:80"}),
        ("http://localhost 포트 5173 열어줘", {"localhost:5173"}),
        ("打开 http://localhost 端口是5173", set()),
        ("打开 http://localhost 端口八千", set()),
        ("http://localhost ポートレートモードで開いて", {"localhost:80"}),
        ("http://localhost ポートは5173です", set()),
        ("http://localhost 포트는 5173이야", set()),
        ("Open [http://localhost]. Port 5173 is already taken.", {"localhost:80"}),
        ("Open http://localhost. Port 5173 is already taken.", {"localhost:80"}),
        ("打开 http://localhost/。端口 5173 已占用", {"localhost:80"}),
        (
            "open http://localhost portal, or http://127.0.0.1. 5173 is taken",
            {"localhost:80", "127.0.0.1:80"},
        ),
        # Two or three digits need the word: a status and a load are no port.
        ("open localhost 80 or localhost 404", set()),
        ("localhost 80% CPU and localhost port 80% and localhost port 80％", set()),
        # The number has to end there.
        ("check localhost port 517* and localhost 5173* and localhost port 517…", set()),
        ("localhost 5173+1, localhost 5173=x, localhost 5173$ and localhost 5173~", set()),
        ("localhost 1000,000 users and localhost 5173/x", set()),
        ("打开 localhost 端口 5173", {"localhost:5173"}),
        ("打开localhost端口5173", {"localhost:5173"}),
        ("Open localhost\n1. Read the log", set()),
        ("Open localhost\n5173 is taken", set()),
        ("open localhost 1", set()),
        ("open localhost 123456", set()),
        ("open localhost 404th time", set()),
        ("ping localhost 10.0.0.7", set()),
        ("Open localhost. 404 is what I see", set()),
        ("open localhost (port 3000)", set()),
        ("打开localhost看到404", set()),
        # A host with no port names none: which one it means is a guess.
        ("open localhost", set()),
        ("open 192.168.1.1", set()),
        ("open localhost/app and [::1]/app", set()),
        # Whatever the person wrote or pasted counts, also in a quote or a block of code.
        ("~~~sh\ncurl localhost:1\n~~~\n> localhost:2", {"localhost:1", "localhost:2"}),
        ("- run this:\n\n      curl localhost:1", {"localhost:1"}),
        # Other hosts, whose names go on in other letters.
        ("open https://localhost.例.jp/", set()),
        ("open https://localhost例.jp", set()),
        ("open https://例localhost:5173 or http://a.jp例localhost:5173", set()),
        ("open http://localhost:80看@example.com/ or http://localhost:5173\\@example.com", set()),
        ("open https://localhost.例", set()),
        ("open https://localhost。example/", set()),
        ("open http://localhost:{port}/ later", set()),
        ("open http://localhost:80,x@example.com/", set()),
        # The metadata service in every form, and what only spells a local address.
        ("open 169.254.169.254 and http://169.254.169.254:80/", set()),
        ("open metadata.google.internal:80 and 100.100.100.200:80", set()),
        ("open 168.63.129.16:80 or [fd00:ec2::254]:80", set()),
        ("open 0x7f000001:80, 2130706433:80, 127.1:80 and 010.0.0.1:80", set()),
        ("open me@localhost:5173 and http://user@localhost:5173/", set()),
        ("open localhost:80,x@example.com,http://a/", set()),
        ("open http://localhost:5173/@vite/client", {"localhost:5173"}),
        # A name is judged by what it answers with, never by being named.
        ("open myapp.test:80 and app.localhost:5173", set()),
        # An address inside another one is that page's, and a broken one is none.
        ("open https://example.com/?go=http://localhost:5173/", set()),
        ("open https://example.com/a,localhost:5173/x", set()),
        ("open https://example.com/(localhost:5173)", set()),
        ("open example.com/页面localhost:5173", set()),
        ("open localhost:99999 and http://[localhost:80", set()),
        ("", set()),
    ],
)
def test_the_exact_origins_that_words_name(words: str, named: set[str]) -> None:
    from kiro_crew.browser_harness import url_gate

    assert set(url_gate.named_origins(words)) == named


def _chat(key: str, *named: str, app: str = "", session: str = "") -> Any:
    from types import SimpleNamespace

    kept = tuple((session or f"dashboard:{key}", origin) for origin in named)
    return SimpleNamespace(key=key, linked_session_key=session, _app=app, _named_origins=kept)


@pytest.fixture
def named_route(route: Any, monkeypatch: pytest.MonkeyPatch) -> Any:
    """:func:`route` in a chat whose owner named ``localhost:5173`` and the gateway's port."""
    from types import SimpleNamespace

    from aiohttp import web
    from aiohttp.test_utils import make_mocked_request

    from kiro_crew.dashboard.handlers import browser_ops

    _op, sup, _asked = route
    named = ("localhost:5173", f"localhost:{GATEWAY_PORT}")
    slots = {
        "k": _chat("k", *named),
        "app": _chat("app", *named, app="some-app"),
        "other": _chat("other"),
    }
    state = SimpleNamespace(_slots=slots)
    monkeypatch.setattr(browser_ops, "slot_sites", _no_sites)
    # An app that may act: a read-only one is refused before its address is looked at.
    monkeypatch.setattr(browser_ops.browser_sites, "app_browser_mode", lambda _app: "act")
    monkeypatch.setattr("kiro_crew.dashboard.handlers.messaging._caller_agents", lambda *_a: ())

    async def _open(chat: str, url: str) -> dict[str, Any]:
        key = f"dashboard:{chat}" if chat in slots else chat
        app = web.Application()
        app["state"] = state
        caller = make_mocked_request("POST", "/api/browser/op", app=app)
        body, _status = await browser_ops.run_browser_op(
            key, "navigate", {"url": url}, state=state, caller=caller
        )
        return body

    return _open, sup


async def _no_sites(*_a: Any, **_k: Any) -> tuple[str, ...]:
    return ()


@pytest.mark.parametrize(
    ("session", "sees"),
    [
        ("dashboard:cron_job", True),
        ("cron_job", True),  # the chat's bare name
        ("cron:job", False),  # a routine's own session, which a normalized name would fold here
        ("cron:j1", True),  # a routine's tab, whose turns run in the routine's session
        ("dashboard:cron-j1", False),
        ("slack:1", False),  # the chat was bound to it after the owner named the address
        ("subagent:job", False),
        ("", False),
    ],
)
def test_a_session_has_the_addresses_of_its_own_chat_alone(session: str, sees: bool) -> None:
    from types import SimpleNamespace

    from kiro_crew.dashboard.named_addresses import chat_origins

    chats = (
        _chat("cron_job", "localhost:5173"),
        _chat("cron-j1", "localhost:5173", session="cron:j1"),
        _chat("slack_1", "localhost:5173"),
    )
    chats[2].linked_session_key = "slack:1"
    state = SimpleNamespace(_slots={chat.key: chat for chat in chats})
    assert chat_origins(("own",), state, session) == ("own", *(["localhost:5173"] if sees else []))


@pytest.mark.asyncio
async def test_a_named_address_opens_in_the_chat_that_named_it(named_route: Any) -> None:
    open_in, sup = named_route
    body = await open_in("k", "http://localhost:5173/")
    assert body.get("ok") is True, body
    gotos = [kw.get("url") for helper, kw in sup.calls if helper == "goto"]
    assert gotos == ["http://localhost:5173/"], "opened, and no later look blanked it"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("chat", "url"),
    [
        ("other", "http://localhost:5173/"),
        ("subagent:child", "http://localhost:5173/"),
        ("app", "http://localhost:5173/"),
        ("k", "http://localhost:5174/"),
        ("k", "http://localhost:5174/users/{id}?to=me@home"),
        ("k", "http://127.0.0.1:5173/"),
        ("k", f"http://localhost:{GATEWAY_PORT}/"),
        ("k", "http://169.254.169.254/"),
    ],
)
async def test_nothing_else_opens_for_it(named_route: Any, chat: str, url: str) -> None:
    open_in, sup = named_route
    body = await open_in(chat, url)
    assert (body.get("ok"), body.get("code")) == (False, "url_blocked"), body
    said = body["error"]
    can_be_named = url not in (f"http://localhost:{GATEWAY_PORT}/", "http://169.254.169.254/")
    # An app's chat takes no naming, and a sub-agent's user is in another chat.
    # The answer has to start a turn of its own, or it would be asked for again.
    asks = "end your turn with the question: ask them to write it" in said
    assert asks is (can_be_named and chat in ("k", "other"))
    assert ("the chat you work for" in said) is (chat == "subagent:child")
    assert sup.calls == [], "refused before the browser is touched"


@pytest.mark.asyncio
async def test_a_named_address_that_leads_to_another_local_one_is_refused_there(
    named_route: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    open_in, sup = named_route
    call = sup.call

    async def redirected(helper: str, **kwargs: Any) -> Any:
        answer = await call(helper, **kwargs)
        if helper == "goto" and "5173" in kwargs.get("url", ""):
            sup.tab["url"] = "http://localhost:6000/admin"
        return answer

    monkeypatch.setattr(sup, "call", redirected)
    body = await open_in("k", "http://localhost:5173/")
    assert (body.get("ok"), body.get("code")) == (False, "redirect_refused"), body


@pytest.mark.parametrize("url", ["http://localhost:5174/", "http://10.0.0.1/"])
def test_the_shim_leaves_what_naming_could_open_to_the_gateway(
    monkeypatch: pytest.MonkeyPatch, url: str
) -> None:
    calls: list[str] = []
    monkeypatch.setattr(mod, "_post_command", _recording_post(calls))
    monkeypatch.setattr(mod, "_allowed_local_origins", lambda: frozenset())
    mod.browser("browser", {"op": "navigate", "args": {"url": url}})
    assert calls == [url]


@pytest.fixture
def send_chat(tmp_path: Any, monkeypatch: pytest.MonkeyPatch) -> Any:
    """Posts to the gateway's send route, one after the other: what the chat has named then, and
    each status. A callable among them is awaited with the slot."""
    from aiohttp import web
    from aiohttp.test_utils import TestClient, TestServer
    from chat_test_helpers import _make_app, _make_state

    async def run_chat(*_args: Any, **_kwargs: Any) -> None:
        return None

    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    monkeypatch.setattr("kiro_crew.dashboard.chat_handlers._run_chat", run_chat)

    async def send(
        *posts: Any, sender: dict[str, Any] | None = None, busy: bool = False
    ) -> tuple[Any, list[int]]:
        marks = sender or {}

        @web.middleware
        async def as_sender(request: web.Request, handler: Any) -> web.StreamResponse:
            for mark, value in marks.items():
                if mark not in ("owner", "pane"):
                    request[mark] = value
            return await handler(request)

        state = _make_state(tmp_path)
        slot = state.get_or_create_slot("chat-0")
        slot._app = marks.get("app", "")
        slot._turn_admission_reserved = busy  # a turn is on its way, so the message waits
        app = _make_app(state)
        app.middlewares.insert(0, as_sender)
        statuses = []
        async with TestClient(TestServer(app)) as client:
            for post in posts:
                if callable(post):
                    await post(slot)
                    continue
                key = post.get("key")
                answer = await client.post(
                    "/api/chat",
                    json={"message": "open it", "slot": "chat-0", **post},
                    headers={"Idempotency-Key": key} if key else {},
                )
                statuses.append(answer.status)
        assert {session for session, _ in slot._named_origins} <= {"dashboard:chat-0"}
        return tuple(origin for _, origin in slot._named_origins), statuses

    return send


@pytest.mark.asyncio
async def test_what_a_chat_may_open_is_audited_without_the_words(
    send_chat: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from types import SimpleNamespace

    from kiro_crew.dashboard import named_addresses

    rows: list[dict[str, Any]] = []
    log = SimpleNamespace(log_api_access=lambda **row: rows.append(row))
    monkeypatch.setattr(named_addresses, "sel", lambda: log)
    monkeypatch.setattr(named_addresses, "sel_is_warm", lambda: True)
    monkeypatch.setattr(named_addresses, "MOST", 1)
    said = ("open localhost:1/private", "open localhost:1", "hello", "open localhost:2")
    said += ("open localhost:3 and localhost:2",)  # one more than are kept: nothing changes
    named, _ = await send_chat(*({"typed": typed} for typed in said))
    assert named == ("localhost:2",)
    assert [(row["resources"], row["outcome"], row["metadata"]) for row in rows] == [
        ("chat-0", "allowed", {"added": ["localhost:1"], "dropped": []}),
        ("chat-0", "allowed", {"added": ["localhost:2"], "dropped": ["localhost:1"]}),
    ]


@pytest.mark.asyncio
async def test_a_chat_keeps_the_addresses_named_last(send_chat: Any) -> None:
    from kiro_crew.dashboard.named_addresses import MOST

    ports = list(range(1000 + MOST + 5, 1000, -1))
    again = f" and localhost:{ports[-2]}"  # the last mention counts
    named, _ = await send_chat({"typed": " ".join(f"localhost:{port}" for port in ports) + again})
    kept = [*ports[-MOST:-2], ports[-1], ports[-2]]
    assert named == tuple(f"localhost:{port}" for port in kept)


@pytest.mark.asyncio
@pytest.mark.parametrize("busy", [False, True])
@pytest.mark.parametrize(
    ("sender", "body", "counts"),
    [
        ({}, {}, True),
        ({}, {"launch_origin": "software"}, False),  # the person did not type it
        ({}, {"typed": None}, False),  # a card, an option, a comment: the page wrote some of it
        ({}, {"typed": ["open localhost:5173"]}, False),
        ({"app": "some-app", "user": "app:some-app"}, {}, False),
        ({"is_dashboard_user": False}, {}, False),  # a loopback caller, as a job's script is
        ({"owner": False}, {}, False),  # a teammate, or a guest's dashboard
        ({"pane": True}, {}, False),  # a pane on another machine relays the owner's send
    ],
)
async def test_only_the_owners_own_send_names_an_address(
    send_chat: Any,
    monkeypatch: pytest.MonkeyPatch,
    sender: dict[str, Any],
    body: dict[str, Any],
    counts: bool,
    busy: bool,
) -> None:
    if sender.get("owner") is False:
        monkeypatch.setattr(
            "kiro_crew.dashboard.handlers.source_providers.is_host_owner_dashboard_request",
            lambda _request: False,
        )
    if sender.get("pane"):
        monkeypatch.setattr(
            "kiro_crew.dashboard.named_addresses.relayed_by_pane", lambda _request: True
        )
    named, _ = await send_chat({"typed": "open localhost:5173"} | body, sender=sender, busy=busy)
    assert named == (("localhost:5173",) if counts else ())


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("second", "status", "named"),
    [
        ({}, 200, ("localhost:1", "localhost:2")),
        ({"answers": "gone-card"}, 409, ("localhost:1",)),  # that question is over
        ({"key": "the-first-one"}, 200, ("localhost:1",)),  # only repeats the first
    ],
)
async def test_a_send_names_an_address_only_once_it_is_accepted(
    send_chat: Any, second: dict[str, Any], status: int, named: tuple[str, ...]
) -> None:
    kept, statuses = await send_chat(
        {"typed": "open localhost:1", "key": "the-first-one"},
        {"typed": "open localhost:2"} | second,
    )
    assert statuses == [200, status]
    assert kept == named


@pytest.mark.asyncio
@pytest.mark.parametrize("how", ["steer", "responsive"])
@pytest.mark.parametrize(
    ("outcome", "names"), [("steered", False), ("unavailable", True), ("requeued", True)]
)
async def test_the_answer_to_the_agents_question_counts_once_its_turn_is_over(
    send_chat: Any, monkeypatch: pytest.MonkeyPatch, how: str, outcome: str, names: bool
) -> None:
    """Words into the running turn name nothing. The refusal has the agent end its turn with the
    question, so the answer starts a turn of its own, and that one names the address. So do words
    that the running turn did not take, which wait for a turn of their own."""
    import asyncio

    from kiro_crew.dashboard import chat_delivery, responsive_chat

    over = asyncio.Event()
    into_the_turn: list[Any] = []

    async def turn(*_args: Any, **_kwargs: Any) -> None:
        await over.wait()

    async def steered(*_args: Any, **_kwargs: Any) -> str:
        return outcome

    monkeypatch.setattr("kiro_crew.dashboard.chat_handlers._run_chat", turn)
    monkeypatch.setattr("kiro_crew.dashboard.chat_handlers.steer_into_running_turn", steered)
    monkeypatch.setattr(chat_delivery, "steer_into_running_turn", steered)
    if how == "responsive":
        monkeypatch.setattr(responsive_chat, "eligible", lambda *_: True)
        monkeypatch.setattr(responsive_chat, "_steer_ready", lambda *_: True)
        monkeypatch.setattr(responsive_chat, "_arm_grace", lambda *_: None)

    async def ends(slot: Any) -> None:
        into_the_turn.extend(origin for _, origin in slot._named_origins)
        over.set()
        await slot.task

    named, statuses = await send_chat(
        {"typed": "look at my page"},
        {"typed": "open localhost:5173", how: True},
        ends,
        {"typed": "open localhost:5173"},
    )
    assert statuses == [200, 200, 200]
    assert into_the_turn == (["localhost:5173"] if names else [])
    assert named == ("localhost:5173",)


@pytest.mark.asyncio
@pytest.mark.parametrize("again", [False, True])
async def test_a_repeat_that_a_restarted_gateway_finds_on_disk_names_nothing(
    send_chat: Any, monkeypatch: pytest.MonkeyPatch, again: bool
) -> None:
    """A Crewmate's chat answers it with 200 from the saved admission, and nothing new is sent."""
    from types import SimpleNamespace

    from aiohttp import web

    from kiro_crew.dashboard import responsive_chat
    from kiro_crew.shared_crew import admission_entry

    monkeypatch.setattr(responsive_chat, "eligible", lambda *_: True)
    if again:

        async def saved(*_args: Any, **_kwargs: Any) -> Any:
            return SimpleNamespace(rejected=False, replayed=True)

        monkeypatch.setattr(admission_entry, "admit_queued_send", saved)
        monkeypatch.setattr(
            admission_entry,
            "chat_replay_response",
            lambda _admission, slot_key: web.json_response({"ok": True, "slot": slot_key}),
        )
    named, statuses = await send_chat({"typed": "open localhost:5173", "responsive": True})
    assert statuses == [200]
    assert named == (() if again else ("localhost:5173",))
