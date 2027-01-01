"""The Kiro agent engine's ``fetch`` behind an HTTP proxy.

With a proxy the engine starts with a preload that sends a request for an outside host
through it and leaves everything else direct. Its settings stay out of what the engine
starts. Without a proxy the launch is the same as before.
"""

from __future__ import annotations

import asyncio
import base64
import functools
import json
import os
import ssl
import subprocess
from types import SimpleNamespace

import aiohttp
import pytest
from connect_proxy_helpers import ConnectProxy, Origin, write_certificate
from test_kas_key_preload import _NODE, _plan

from kiro_crew import http_proxy, link_unfurl, mcp_remote_route
from kiro_crew.acp import kas_engine_proxy, kas_key_preload
from kiro_crew.agent_sdk.kas_machine import MachineAuth
from kiro_crew.link_unfurl import UnfurlUnresolved, address_is_not_public

_PASSWORD = "synthetic-pass"

#: Answers the lookups of the engine and of Node's own sockets; an unknown name fails.
_NAMES = """
const dns = require('dns');
const names = JSON.parse(process.env.TEST_NAMES);
dns.lookup = (host, options, done) => {
  if (typeof options === 'function') { done = options; options = {}; }
  const known = /^[0-9.]+$/.test(host) ? [host] : names[host];
  process.nextTick(() => {
    if (!known) { done(Object.assign(new Error('unknown name'), { code: 'ENOTFOUND' })); return; }
    const found = known.map((address) => ({ address, family: address.includes(':') ? 6 : 4 }));
    if (options.all) done(null, found); else done(null, found[0].address, found[0].family);
  });
};
"""

#: No socket but the proxy's on loopback, so a direct request fails here and dials nothing.
_NO_DIAL = """
if (process.env.TEST_PROXY_PORT) {
  const { Socket } = require('net');
  const connect = Socket.prototype.connect;
  Socket.prototype.connect = function (...args) {
    const to = Array.isArray(args[0]) ? args[0][0] : args[0];
    if (to && String(to.port) === process.env.TEST_PROXY_PORT) return connect.apply(this, args);
    process.nextTick(() => this.destroy(new Error('direct')));
    return this;
  };
}
"""

_ENGINE = """
(async () => {
  const out = { env: Object.keys(process.env), answers: [] };
  for (const url of process.argv.slice(2)) {
    try { out.answers.push(await (await fetch(url)).text()); }
    catch (error) { out.answers.push('failed: ' + (error.cause ? error.cause.message : error)); }
  }
  console.log(JSON.stringify(out));
})();
"""

#: What the origin's certificate is valid for.
_HOSTS = [
    "127.0.0.1",
    "93.184.216.34",
    "2600:1f14::1",
    "xn--bcher-kva.example",
    "localhost",
    "private.example",
    "a.skipped.example",
    "public.example",
    "unknown.example",
]


@pytest.fixture(autouse=True)
def _host(_floor_monkeypatch, tmp_path):
    """No proxy settings from this host, and the preloads under the test's own folder."""
    _floor_monkeypatch.setattr(http_proxy, "_system_proxies", dict)
    _floor_monkeypatch.setattr(kas_engine_proxy, "preload_dir", lambda: tmp_path / "pre")
    _floor_monkeypatch.setattr(kas_key_preload, "preload_dir", lambda: tmp_path / "pre")


def _ctx(environ, agent_env=None, extra_env=None):
    return SimpleNamespace(environ=environ, agent_env=agent_env or {}, extra_env=extra_env)


@pytest.mark.parametrize(
    ("environ", "agent_env"),
    [
        ({}, {}),
        ({"NO_PROXY": "a.example"}, {}),
        ({"HTTPS_PROXY": "socks5://p.example:1080"}, {}),
        ({"HTTPS_PROXY": "http://p.example:1", "NODE_USE_ENV_PROXY": "1"}, {}),
        ({"HTTPS_PROXY": "http://p.example:1"}, {"HTTPS_PROXY": ""}),
    ],
)
def test_the_launch_is_unchanged_without_a_proxy_of_its_own(environ, agent_env, tmp_path):
    argv = ["node", "server.js"]
    assert kas_engine_proxy.apply(argv, _ctx(environ, agent_env)) == (argv, {})
    assert not (tmp_path / "pre").exists()


@pytest.mark.parametrize("where", ["environ", "agent_env", "extra_env"])
def test_a_proxy_from_any_part_of_the_launch_environment_counts(where):
    proxy = f"http://user:{_PASSWORD}@p.example:3128"
    ctx = _ctx(**{"environ": {}, where: {"https_proxy": proxy, "NO_PROXY": "a.example"}})
    argv, env = kas_engine_proxy.apply(["node", "server.js"], ctx)
    assert argv[1] == "--require" and argv[2].endswith(kas_engine_proxy.PRELOAD_NAME)
    settings = json.loads(env[kas_engine_proxy.CONFIG_ENV])
    assert (settings["host"], settings["port"], settings["tls"]) == ("p.example", 3128, False)
    assert base64.b64decode(settings["auth"].split()[1]).decode() == f"user:{_PASSWORD}"
    assert settings["label"] == "http://p.example:3128"
    assert _PASSWORD not in " ".join(argv)


@pytest.mark.parametrize("name", ["HTTPS_PROXY", "https_proxy", "ALL_PROXY", "all_proxy"])
@pytest.mark.parametrize("where", ["environ", "agent_env", "extra_env"])
def test_a_proxy_written_without_a_scheme_reaches_the_engine_as_http(name, where):
    """The engine's service client reads a bare value as an ``https`` proxy and hangs."""
    ctx = _ctx(**{"environ": {}, where: {name: "p.example:3128", "NO_PROXY": "a.example:1"}})
    argv, env = kas_engine_proxy.apply(["node", "server.js"], ctx)
    settings = json.loads(env.pop(kas_engine_proxy.CONFIG_ENV))
    assert env == {name: "http://p.example:3128"}, "NO_PROXY stays as it is"
    assert (settings["host"], settings["port"], settings["tls"]) == ("p.example", 3128, False)


def test_a_bare_proxy_with_a_password_is_never_logged(caplog):
    caplog.set_level("DEBUG")
    ctx = _ctx({"HTTP_PROXY": f"user:{_PASSWORD}@p.example:3128", "http_proxy": ""})
    argv, env = kas_engine_proxy.apply(["node"], ctx)
    assert env["HTTP_PROXY"] == f"http://user:{_PASSWORD}@p.example:3128"
    assert "http_proxy" not in env, "an empty value still turns the proxy off"
    assert _PASSWORD not in " ".join(argv) + caplog.text


@pytest.mark.parametrize("value", ["http://p:1", "https://p:1", "socks5://p:1", "p:port", ""])
def test_a_proxy_with_a_scheme_or_no_readable_host_is_handed_on_unchanged(value):
    ctx = _ctx({"HTTPS_PROXY": value})
    assert "HTTPS_PROXY" not in kas_engine_proxy.apply(["node"], ctx)[1]


def test_the_scheme_is_added_where_node_reads_the_proxy_itself():
    ctx = _ctx({"HTTPS_PROXY": "p.example:1", "NODE_USE_ENV_PROXY": "1"})
    assert kas_engine_proxy.apply(["node"], ctx) == (
        ["node"],
        {"HTTPS_PROXY": "http://p.example:1"},
    )


def test_a_bare_proxy_that_machine_mode_drops_does_not_come_back():
    machine = MachineAuth("", "", "", "", env_drop=("HTTPS_PROXY",))
    ctx = _ctx({"HTTPS_PROXY": "p.example:3128"})
    assert kas_engine_proxy.apply(["node"], ctx, machine) == (["node"], {})


def test_a_proxy_that_machine_mode_drops_does_not_reach_the_engine():
    ctx = _ctx({"HTTPS_PROXY": f"http://user:{_PASSWORD}@p.example:3128"})
    machine = MachineAuth("", "", "", "", env_drop=("HTTPS_PROXY",))
    assert kas_engine_proxy.apply(["node"], ctx, machine) == (["node"], {})


def test_an_engine_starts_directly_when_the_preload_cannot_be_written(monkeypatch, caplog):
    def refuse(*_args):
        raise OSError("read-only")

    monkeypatch.setattr(kas_engine_proxy, "write_preload", refuse)
    ctx = _ctx({"HTTPS_PROXY": f"http://user:{_PASSWORD}@p.example:3128"})
    assert kas_engine_proxy.apply(["node"], ctx) == (["node"], {})
    assert "without the HTTP proxy" in caplog.text
    assert _PASSWORD not in caplog.text


@pytest.mark.asyncio
async def test_the_harness_hands_the_settings_to_the_engine_alone(monkeypatch, tmp_path):
    monkeypatch.setattr(kas_engine_proxy, "apply", lambda argv, *_a: ([*argv, "+"], {"A": "1"}))
    plan = await _plan(monkeypatch, tmp_path, key_signs_in=False)
    assert plan.argv[-1] == "+"
    assert plan.child_env == {"A": "1"}


def _node(tmp_path, argv, env):
    keep = {k: v for k, v in os.environ.items() if k.upper() in ("PATH", "SYSTEMROOT", "TEMP")}
    done = subprocess.run(
        argv,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,  # flake-ok: a hang guard on a real Node run, not a wait
        cwd=str(tmp_path),
        env={**keep, **env},
    )
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


def _run(tmp_path, proxy_env, names, urls):
    argv, env = kas_engine_proxy.apply(
        [_NODE, str(tmp_path / "engine.cjs"), *urls], _ctx(proxy_env)
    )
    (tmp_path / "engine.cjs").write_text(_ENGINE, encoding="utf-8")
    (tmp_path / "names.cjs").write_text(_NAMES + _NO_DIAL, encoding="utf-8")
    argv[1:1] = ["--require", str(tmp_path / "names.cjs")]
    trust = {"NODE_EXTRA_CA_CERTS": str(tmp_path / "origin.pem")}
    return _node(tmp_path, argv, {**proxy_env, **env, **trust, "TEST_NAMES": json.dumps(names)})


@pytest.fixture
def origin(tmp_path):
    with Origin(write_certificate(tmp_path / "origin.pem", _HOSTS)) as server:
        yield server


def needs_node(test):
    """Skip without Node; one worker runs these, so Node's cold starts do not pile up."""
    test = pytest.mark.xdist_group("engine_proxy_node")(test)
    return pytest.mark.skipif(_NODE is None, reason="needs Node 18 or newer")(test)


@needs_node
def test_only_an_outside_https_host_goes_through_the_proxy(tmp_path, origin):
    with ConnectProxy(origin.port, user="us er", password="p%ss\u00e9") as proxy:
        port = origin.port
        env = {
            "HTTPS_PROXY": f"http://us%20er:p%ss%E9@127.0.0.1:{proxy.port}",
            "NO_PROXY": "skipped.example,stra\u00dfe.example",
        }
        names = {
            "public.example": ["2600:1f14::1", "93.184.216.34"],
            "private.example": ["127.0.0.1"],
            "a.skipped.example": ["127.0.0.1"],
            "localhost": ["127.0.0.1"],
        }
        direct = [f"https://{h}:{port}/" for h in ("127.0.0.1", "localhost", "private.example")]
        direct.append(f"https://a.skipped.example:{port}/")
        outside = [
            "https://public.example/",
            "https://unknown.example:8443/",
            "https://93.184.216.34/",
        ]
        # Nobody knows these two, so what shows that they went direct is the failed lookup.
        unproxied = ["http://unknown.example/", "https://stra\u00dfe.example/"]
        out = _run(tmp_path, env, names, [*direct, *outside, *unproxied])
        asked, named = list(proxy.asked), list(proxy.named)
    hosts = [url.split("/")[2] for url in (*direct, *outside)]
    assert out["answers"] == [*hosts, *["failed: unknown name"] * 2]
    # The proxy gets a name only where this computer has no address for it.
    assert asked == ["93.184.216.34:443", "unknown.example:8443", "93.184.216.34:443"]
    assert named == asked
    assert "public.example" in origin.names
    # What the engine starts inherits this environment.
    assert kas_engine_proxy.CONFIG_ENV not in out["env"]


@needs_node
def test_each_redirect_is_judged_on_its_own(tmp_path, origin):
    def to(url: str) -> bytes:
        return (
            f"HTTP/1.1 302 Found\r\nLocation: {url}\r\nConnection: close\r\n"
            "Content-Length: 0\r\n\r\n"
        ).encode()

    with ConnectProxy(origin.port) as proxy:
        origin.answers = {
            "/in": to(f"https://127.0.0.1:{origin.port}/"),
            "/out": to("https://unknown.example/"),
        }
        env = {"HTTPS_PROXY": f"http://127.0.0.1:{proxy.port}"}
        urls = ["https://public.example/in", f"https://127.0.0.1:{origin.port}/out"]
        out = _run(tmp_path, env, {"public.example": ["93.184.216.34"]}, urls)
        assert out["answers"] == [f"127.0.0.1:{origin.port}", "unknown.example"]
        assert proxy.asked == ["93.184.216.34:443", "unknown.example:443"]


@needs_node
def test_what_the_proxy_must_not_get(tmp_path, origin):
    """A name that can only be local, and a request to a host with another certificate."""
    with ConnectProxy(origin.port) as proxy:
        env = {"HTTPS_PROXY": f"http://127.0.0.1:{proxy.port}"}
        urls = ["https://printer/", "https://printer.local/", "https://other.example/"]
        out = _run(tmp_path, env, {}, urls)
        assert out["answers"][:2] == ["failed: unknown name"] * 2
        assert "other.example" in out["answers"][2] and "failed: " in out["answers"][2]
        assert proxy.asked == ["other.example:443"]
        assert origin.hosts == []


@needs_node
def test_the_proxy_gets_every_checked_address_and_never_the_name(tmp_path, origin):
    names = {"public.example": ["2600:1f14::1", "93.184.216.34"]}
    first, second = "93.184.216.34:443", "[2600:1f14::1]:443"
    url = "https://public.example/"
    with ConnectProxy(origin.port, unreachable=(first,)) as proxy:
        env = {"HTTPS_PROXY": f"http://127.0.0.1:{proxy.port}"}
        assert _run(tmp_path, env, names, [url])["answers"] == ["public.example"]
        assert proxy.asked == [first, second]
    with ConnectProxy(origin.port, unreachable=(first, second)) as proxy:
        env = {"HTTPS_PROXY": f"http://127.0.0.1:{proxy.port}"}
        assert "answered HTTP 502" in _run(tmp_path, env, names, [url])["answers"][0]
        assert proxy.asked == [first, second]


_FORMS = [
    "public.example",
    "public.example.",
    "PUBLIC.example",
    "b\u00fccher.example",
    "xn--bcher-kva.example",
    "93.184.216.34",
    "[2600:1f14::1]",
    "unknown.example",
    "unknown.example.",
    "localhost",
    "localhost.",
    "127.0.0.1",
    "[::1]",
    "private.example",
    "printer",
]


@needs_node
@pytest.mark.parametrize(
    ("exceptions", "direct"),
    [
        ("", set()),
        ("<local>", set()),
        ("*", set(_FORMS)),
        ("public.example", {"public.example", "PUBLIC.example"}),
        ("example", {f for f in _FORMS if f.endswith(".example")} | {"PUBLIC.example"}),
        ("b\u00fccher.example", {"b\u00fccher.example", "xn--bcher-kva.example"}),
        ("xn--bcher-kva.example", {"b\u00fccher.example", "xn--bcher-kva.example"}),
        ("93.184.216.34,[2600:1f14::1]", {"93.184.216.34"}),
        ("2600:1f14::1,localhost", {"[2600:1f14::1]"}),
    ],
)
def test_the_check_and_the_engine_treat_each_form_of_a_host_alike(
    monkeypatch, tmp_path, origin, exceptions, direct
):
    """Every way to write a host, with and without an exception for it, in both programs."""
    names = {
        "public.example": ["2600:1f14::1", "93.184.216.34"],
        "xn--bcher-kva.example": ["93.184.216.34"],
        "localhost": ["127.0.0.1"],
        "private.example": ["10.1.2.3"],
    }
    direct = direct | {"localhost", "localhost.", "127.0.0.1", "[::1]", "private.example"}
    asks = {
        form: f"{'93.184.216.34' if form[0] in 'pPbx9' else form.rstrip('.')}:443"
        for form in _FORMS
        if form not in direct | {"printer"}
    }
    urls = [f"https://{form}/" for form in _FORMS]

    def look_up(host, _port):
        host = host.rstrip(".").encode("idna").decode()
        if host not in names:
            raise OSError("no such name")
        return names[host]

    async def gateway():
        context = ssl.create_default_context(cafile=str(tmp_path / "origin.pem"))
        connector = functools.partial(mcp_remote_route.ProxyConnector, ssl=context)
        monkeypatch.setattr(mcp_remote_route, "ProxyConnector", connector)
        for url in urls:
            try:
                route = mcp_remote_route.route_remote_url(
                    url, allow_any_port=True, allow_private=True
                )
            except UnfurlUnresolved:
                continue
            if route.proxy is None:
                continue
            async with aiohttp.ClientSession(connector=route.connector()) as session:
                async with session.get(url, **route.request_options) as answer:
                    assert answer.status == 200

    simple = exceptions == "<local>"
    rules = http_proxy.OsBypassRules(exclude_simple=simple)
    for name in ("http_proxy", "https_proxy", "no_proxy", "all_proxy"):
        monkeypatch.delenv(name, raising=False)
        monkeypatch.delenv(name.upper(), raising=False)
    request = http_proxy.urllib.request
    monkeypatch.setattr(request, "getproxies", request.getproxies_environment)
    monkeypatch.setattr(request, "proxy_bypass", request.proxy_bypass_environment)
    monkeypatch.setattr(http_proxy, "_read_os_bypass_rules", lambda: rules)
    monkeypatch.setattr(link_unfurl, "_default_resolve", look_up)
    with ConnectProxy(origin.port) as proxy:
        address = f"http://127.0.0.1:{proxy.port}"
        env = {"NO_PROXY": "other.example" if simple else exceptions}
        if simple:  # only the Windows and macOS settings have this exception
            monkeypatch.setattr(http_proxy, "_system_proxies", lambda: {"https": address})
            monkeypatch.setattr(
                http_proxy, "_os_bypass", lambda: lambda host: "." not in host and ":" not in host
            )
        else:
            env["HTTPS_PROXY"] = address
        for name, value in env.items():
            monkeypatch.setenv(name, value)
        asyncio.run(gateway())
        by_gateway = list(proxy.asked)
        proxy.asked.clear()
        out = _run(tmp_path, {**env, "TEST_PROXY_PORT": str(proxy.port)}, names, urls)
        by_engine = list(proxy.asked)
    assert by_gateway == list(asks.values())
    assert by_engine == list(asks.values())
    reached = {form for form, answer in zip(_FORMS, out["answers"]) if "failed: " not in answer}
    assert reached == set(asks)


@needs_node
@pytest.mark.parametrize("host", ["proxy.example", "127.0.0.1"])
@pytest.mark.parametrize("genuine", [True, False])
def test_a_tls_proxy_proves_its_own_name_before_it_gets_the_password(
    tmp_path, origin, host, genuine
):
    # The other certificate names the target and another host, never the proxy.
    names = [host] if genuine else ["unknown.example", "localhost"]
    certificate = write_certificate(tmp_path / "proxy.pem", names)
    with (tmp_path / "origin.pem").open("ab") as trusted:
        trusted.write(certificate.read_bytes())
    with ConnectProxy(
        origin.port, user="user", password=_PASSWORD, certificate=certificate
    ) as proxy:
        env = {"HTTPS_PROXY": f"https://user:{_PASSWORD}@{host}:{proxy.port}"}
        known = {"proxy.example": ["127.0.0.1"], "public.example": ["93.184.216.34"]}
        urls = ["https://unknown.example/", "https://public.example/"]
        answers = _run(tmp_path, env, known, urls)["answers"]
        assert proxy.ended.wait(30)  # flake-ok: a hang guard; the test passes on the event
        assert set(proxy.names) == {None if host == "127.0.0.1" else host}
        asked = list(proxy.asked)
    if genuine:
        assert answers == ["unknown.example", "public.example"]
        assert asked == ["unknown.example:443", "93.184.216.34:443"]
    else:
        assert all("(ERR_TLS_CERT_ALTNAME_INVALID)" in answer for answer in answers)
        assert asked == []


def test_a_proxy_address_that_cannot_be_read_does_not_stop_the_engine(caplog):
    # A byte of the environment that is not UTF-8 arrives as a lone surrogate.
    ctx = _ctx({"HTTPS_PROXY": f"http://user:{_PASSWORD}\udcff@p.example:3128"})
    assert kas_engine_proxy.apply(["node"], ctx) == (["node"], {})
    assert "without the HTTP proxy" in caplog.text
    assert _PASSWORD not in caplog.text and "udcff" not in caplog.text


@needs_node
def test_a_simple_name_exception_does_not_match_an_ipv6_address(tmp_path, origin, monkeypatch):
    rules = http_proxy.OsBypassRules(exclude_simple=True)
    monkeypatch.setattr(http_proxy, "_read_os_bypass_rules", lambda: rules)
    with ConnectProxy(origin.port) as proxy:
        monkeypatch.setattr(
            http_proxy, "_system_proxies", lambda: {"https": f"http://127.0.0.1:{proxy.port}"}
        )
        urls = ["https://[2600:1f14::1]/", "https://printer/"]
        out = _run(tmp_path, {}, {}, urls)
        assert out["answers"] == ["[2600:1f14::1]", "failed: unknown name"]
        assert proxy.asked == ["[2600:1f14::1]:443"]


@needs_node
def test_a_refused_sign_in_names_the_proxy_without_its_password(tmp_path, origin):
    with ConnectProxy(origin.port, user="user", password="other") as proxy:
        env = {"HTTPS_PROXY": f"http://user:{_PASSWORD}@127.0.0.1:{proxy.port}"}
        out = _run(tmp_path, env, {}, ["https://unknown.example/"])
        shown = f"http://127.0.0.1:{proxy.port}"
    assert out["answers"] == [f"failed: The HTTP proxy {shown} answered HTTP 407"]


@needs_node
def test_settings_the_preload_cannot_read_leave_the_engine_running(tmp_path, monkeypatch):
    monkeypatch.setattr(kas_engine_proxy, "proxy_label", lambda _p: "x")
    argv, env = kas_engine_proxy.apply(
        [_NODE, "-e", "console.log(JSON.stringify('up'))"], _ctx({"HTTPS_PROXY": "http://p:1"})
    )
    assert _node(tmp_path, argv, {kas_engine_proxy.CONFIG_ENV: "not json"}) == "up"
    assert env


@needs_node
def test_the_engine_and_the_check_agree_on_which_addresses_are_public(tmp_path):
    addresses = [
        *("8.8.8.8", "93.184.216.34", "1.1.1.1", "100.63.0.1", "172.15.0.1", "172.32.0.1"),
        *("0.0.0.0", "10.1.2.3", "100.64.0.1", "100.127.255.1", "127.0.0.1", "169.254.169.254"),
        *("172.16.0.1", "172.31.255.1", "192.0.0.8", "192.0.2.1", "192.168.1.1", "198.18.0.1"),
        *("198.51.100.7", "203.0.113.9", "224.0.0.1", "240.0.0.1", "255.255.255.255"),
        *("2600:1f14::1", "2a00:1450::1", "::ffff:8.8.8.8", "::ffff:808:808"),
        *("::", "::1", "::ffff:10.0.0.1", "::ffff:a00:1", "fc00::1", "fd00:ec2::254", "fe80::1"),
        *("fec0::1", "ff02::1", "2001:db8::1", "2001::1", "2002:a00:1::1"),
    ]
    script = tmp_path / "inner.cjs"
    script.write_text(
        kas_engine_proxy._IS_INNER
        + "console.log(JSON.stringify(process.argv.slice(2).map(isInner)));",
        encoding="utf-8",
    )
    told = _node(tmp_path, [_NODE, str(script), *addresses], {})
    assert dict(zip(addresses, told)) == {a: address_is_not_public(a) for a in addresses}
