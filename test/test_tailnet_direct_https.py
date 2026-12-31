"""The direct tailnet listener's HTTPS sites: config, certificate, binding and renewal.

The daemon (``tailscale cert``) and the socket binds are fakes. What is real is the
config reader, the context built from a real certificate and key, and the listener's
own decision of when to bind and what to publish.
"""

from __future__ import annotations

import asyncio
import dataclasses
import datetime
import os
import ssl
import threading
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from aiohttp import web
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.config.sections_shared_crew import shared_crew_config_from
from kiro_crew.dashboard import (
    tailnet_direct,
    tailnet_direct_listener,
    tailnet_direct_tls,
    tailnet_serve,
)
from kiro_crew.dashboard.tailnet_direct import DirectGate, DirectResolution, SelfNode
from kiro_crew.shared_crew import access
from kiro_crew.testing.wait import async_wait_until, await_until, default_timeout, finished

PORT = 5476
HTTPS_PORT = 8443
NAME = "crew.tail1234.ts.net"
OWNER = SelfNode(
    addresses=("100.64.0.1", "fd7a:115c:a1e0::1"),
    login="owner@example.com",
    user_id="11",
    dns_name=NAME,
)


@pytest.fixture(autouse=True)
def _isolated(tmp_path: Path, _floor_monkeypatch: pytest.MonkeyPatch) -> None:
    _floor_monkeypatch.setenv("KIROCREW_SHARED_CREW_PREVIEW", "1")
    _floor_monkeypatch.setattr("kiro_crew.config.loader.config_dir", lambda: tmp_path)
    previous = access.tailnet_direct()
    yield  # type: ignore[misc]
    access.note_tailnet_direct(previous)


def _write_certificate(cert_file: str, key_file: str) -> None:
    """A real self-signed certificate and key, as ``tailscale cert`` leaves them."""
    key = ec.generate_private_key(ec.SECP384R1())
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, NAME)])
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now)
        .not_valid_after(now + datetime.timedelta(days=90))
        .add_extension(x509.SubjectAlternativeName([x509.DNSName(NAME)]), critical=False)
        .sign(key, hashes.SHA256())
    )
    Path(cert_file).write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    Path(key_file).write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    # The daemon's own file mode is its business; the listener narrows it.
    Path(key_file).chmod(0o644)


@pytest.fixture(autouse=True)
def serve_port_state(
    _floor_monkeypatch: pytest.MonkeyPatch,
) -> list[tailnet_serve.ServeState]:
    """What ``tailscale serve status`` reports for the HTTPS port: free until a test says."""
    state = [tailnet_serve.ServeState(False, False, "", port_free=True)]
    _floor_monkeypatch.setattr(tailnet_serve, "serve_state", lambda _port, *, https_port: state[0])
    return state


@pytest.fixture
def daemon(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """``tailscale cert`` that writes a real certificate; the names it was asked for."""
    asked: list[str] = []

    def issue(name: str, cert_file: str, key_file: str) -> tailnet_serve.ServeResult:
        asked.append(name)
        _write_certificate(cert_file, key_file)
        return tailnet_serve.ServeResult(True, "ok", "")

    monkeypatch.setattr(tailnet_serve, "issue_cert", issue)
    return asked


def _cfg(https_port: int) -> KiroCrewConfig:
    cfg = KiroCrewConfig()
    shared = dataclasses.replace(
        cfg.dashboard.shared_crew, tailnet_direct=True, tailnet_direct_https_port=https_port
    )
    return dataclasses.replace(
        cfg, dashboard=dataclasses.replace(cfg.dashboard, shared_crew=shared)
    )


# -- Config --------------------------------------------------------------- #


def test_the_https_port_is_off_by_default() -> None:
    assert shared_crew_config_from({}).tailnet_direct_https_port == 0


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (8443, 8443),
        (1024, 1024),
        (65535, 65535),
        ("8443abc", 0),
        (True, 0),
        (None, 0),
        (70000, 0),
        (1023, 0),
        (80, 0),
        (-3, 0),
    ],
)
def test_the_https_port_is_read_as_a_bounded_integer(raw: Any, expected: int) -> None:
    got = shared_crew_config_from({"tailnet_direct_https_port": raw}).tailnet_direct_https_port
    assert got == expected


@pytest.mark.parametrize("raw", ["8444", 8444.0, True, 70000])
def test_a_port_that_reads_as_off_is_said_so(raw: Any, caplog: pytest.LogCaptureFixture) -> None:
    # The suite's per-test reset empties the once-only warning set before each case.
    with caplog.at_level("WARNING"):
        shared_crew_config_from({"tailnet_direct_https_port": raw})
    assert "tailnet_direct_https_port" in caplog.text


# -- The certificate ------------------------------------------------------- #


@pytest.mark.asyncio
async def test_a_certificate_loads_into_a_new_context(daemon: list[str], tmp_path: Path) -> None:
    certificate = await tailnet_direct_tls.load(NAME)
    assert certificate is not None and isinstance(certificate.context, ssl.SSLContext)
    assert certificate.context.minimum_version >= ssl.TLSVersion.TLSv1_2
    key = tmp_path / "tailnet-tls" / "key.pem"
    assert certificate.pem == (tmp_path / "tailnet-tls" / "cert.pem").read_bytes()
    assert daemon == [NAME] and key.exists()
    if os.name == "posix":
        assert key.stat().st_mode & 0o777 == 0o600
    again = await tailnet_direct_tls.load(NAME)
    assert again is not None and again.context is not certificate.context


@pytest.mark.asyncio
async def test_the_certificate_loads_off_the_event_loop(
    daemon: list[str], _floor_monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew import _ssl_compat

    loaded_on: list[int] = []

    class Recording(ssl.SSLContext):
        def load_cert_chain(self, *args: Any, **kwargs: Any) -> None:
            loaded_on.append(threading.get_ident())
            super().load_cert_chain(*args, **kwargs)

    _floor_monkeypatch.setattr(
        _ssl_compat, "server_context", lambda: Recording(ssl.PROTOCOL_TLS_SERVER)
    )
    assert await tailnet_direct_tls.load(NAME) is not None
    assert loaded_on and loaded_on[0] != threading.get_ident()


@pytest.mark.asyncio
async def test_no_certificate_means_none(monkeypatch: pytest.MonkeyPatch) -> None:
    refused = tailnet_serve.ServeResult(False, "failed", "HTTPS is not enabled for the tailnet")
    monkeypatch.setattr(tailnet_serve, "issue_cert", lambda *_a: refused)
    assert await tailnet_direct_tls.load(NAME) is None


@pytest.mark.asyncio
async def test_a_certificate_that_does_not_load_means_none(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def junk(_name: str, cert_file: str, key_file: str) -> tailnet_serve.ServeResult:
        Path(cert_file).write_text("not a certificate")
        Path(key_file).write_text("not a key")
        return tailnet_serve.ServeResult(True, "ok", "")

    monkeypatch.setattr(tailnet_serve, "issue_cert", junk)
    assert await tailnet_direct_tls.load(NAME) is None


@pytest.mark.asyncio
async def test_a_data_home_that_cannot_make_the_directory_leaves_https_off(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def broken(*_a: Any, **_k: Any) -> Path:
        raise PermissionError("read-only file system")

    monkeypatch.setattr(Path, "mkdir", broken)
    monkeypatch.setattr(tailnet_serve, "issue_cert", pytest.fail)
    assert await tailnet_direct_tls.load(NAME) is None


def test_the_daemon_is_asked_with_the_two_files_and_the_name(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[list[str], float]] = []
    monkeypatch.setattr(tailnet_serve, "policy_refusal", lambda **_k: None)
    monkeypatch.setattr(tailnet_serve, "is_governance_pinned_off", lambda **_k: False)
    monkeypatch.setattr(
        tailnet_serve, "_run", lambda args, timeout: calls.append((args, timeout)) or (0, "", "")
    )
    assert tailnet_serve.issue_cert(NAME, "/a/cert.pem", "/a/key.pem").ok
    assert calls[0][0] == ["cert", "--cert-file", "/a/cert.pem", "--key-file", "/a/key.pem", NAME]


def test_a_policy_that_keeps_the_machine_off_the_tailnet_requests_no_certificate(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(tailnet_serve, "policy_refusal", lambda **_k: None)
    monkeypatch.setattr(tailnet_serve, "is_governance_pinned_off", lambda **_k: True)
    monkeypatch.setattr(tailnet_serve, "_run", pytest.fail)
    result = tailnet_serve.issue_cert(NAME, "/a/cert.pem", "/a/key.pem")
    assert (result.ok, result.code) == (False, "governance_pinned")


# -- The sites and what they publish --------------------------------------- #


class _Server:
    """A site's asyncio server, as ``listener_guard.release_site`` closes it."""

    def __init__(self, released: list[str], name: str) -> None:
        self._released, self._name = released, name
        self.sockets = (object(),)

    def close(self) -> None:
        self._released.append(self._name)


class _FakeTCPSite:
    """``web.TCPSite`` that binds nothing; *fail* names the addresses that refuse."""

    built: list[_FakeTCPSite] = []
    released: list[str] = []
    fail: dict[str, BaseException] = {}

    def __init__(self, runner: Any, address: str, port: int, **kw: Any) -> None:
        self.name = f"{address}:{port}"
        self.kw = kw
        self._runner = runner
        self._server: _Server | None = None
        _FakeTCPSite.built.append(self)

    async def start(self) -> None:
        refusal = _FakeTCPSite.fail.get(self.name)
        if refusal is not None:
            raise refusal
        self._server = _Server(_FakeTCPSite.released, self.name)


@pytest.fixture
def fake_tcp_site(monkeypatch: pytest.MonkeyPatch) -> type[_FakeTCPSite]:
    monkeypatch.setattr(_FakeTCPSite, "built", [])
    monkeypatch.setattr(_FakeTCPSite, "released", [])
    monkeypatch.setattr(_FakeTCPSite, "fail", {})
    monkeypatch.setattr(web, "TCPSite", _FakeTCPSite)
    return _FakeTCPSite


@pytest.mark.asyncio
async def test_the_sites_speak_tls_only_when_given_a_context(
    fake_tcp_site: type[_FakeTCPSite],
) -> None:
    gate = DirectGate(owner=OWNER, port=PORT)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    await tailnet_direct.start_sites(object(), PORT, gate)  # type: ignore[arg-type]
    await tailnet_direct.start_sites(object(), HTTPS_PORT, gate, context)  # type: ignore[arg-type]
    plain = [s for s in fake_tcp_site.built if s.name.endswith(f":{PORT}")]
    tls = [s for s in fake_tcp_site.built if s.name.endswith(f":{HTTPS_PORT}")]
    assert plain and all(s.kw["ssl_context"] is None for s in plain)
    assert tls and all(s.kw["ssl_context"] is context for s in tls)


@pytest.mark.asyncio
async def test_an_address_that_will_not_bind_is_skipped_unless_every_one_is_required(
    fake_tcp_site: type[_FakeTCPSite],
) -> None:
    gate = DirectGate(owner=OWNER, port=PORT)
    first, second = (f"{a}:{HTTPS_PORT}" for a in OWNER.addresses)
    fake_tcp_site.fail[second] = OSError("in use")
    some = await tailnet_direct.start_sites(object(), HTTPS_PORT, gate)  # type: ignore[arg-type]
    assert [s.name for s in some] == [first] and fake_tcp_site.released == []
    none = await tailnet_direct.start_sites(
        object(), HTTPS_PORT, gate, require_all=True  # type: ignore[arg-type]
    )
    assert none == [] and fake_tcp_site.released == [first]


@pytest.mark.asyncio
async def test_a_bind_cancelled_midway_releases_the_sites_already_bound(
    fake_tcp_site: type[_FakeTCPSite],
) -> None:
    gate = DirectGate(owner=OWNER, port=PORT)
    first, second = (f"{a}:{HTTPS_PORT}" for a in OWNER.addresses)
    fake_tcp_site.fail[second] = asyncio.CancelledError()
    with pytest.raises(asyncio.CancelledError):
        await tailnet_direct.start_sites(
            object(), HTTPS_PORT, gate, require_all=True  # type: ignore[arg-type]
        )
    assert fake_tcp_site.released == [first]


def test_the_https_origin_is_the_magicdns_name_alone() -> None:
    gate = DirectGate(owner=OWNER, port=PORT)
    assert tailnet_direct.direct_origins(gate, HTTPS_PORT, https=True) == {
        f"https://{NAME}:{HTTPS_PORT}"
    }
    assert not any(o.startswith("https://") for o in tailnet_direct.direct_origins(gate, PORT))


def test_the_https_link_leads_when_it_runs() -> None:
    gate = DirectGate(owner=OWNER, port=PORT)
    urls = tailnet_direct.direct_urls(gate, PORT, https_port=HTTPS_PORT)
    assert urls[0] == f"https://{NAME}:{HTTPS_PORT}/"
    plain = tailnet_direct.direct_urls(gate, PORT)
    assert urls[1:] == [u for u in plain if not u.startswith(f"http://{NAME}")]
    assert f"http://{NAME}:{PORT}/" in plain


@dataclasses.dataclass
class _Binder:
    """``start_sites`` that binds nothing: what it was asked and what was released."""

    bound: list[tuple[int, Any]] = dataclasses.field(default_factory=list)
    released: list[str] = dataclasses.field(default_factory=list)
    refuse_tls: bool = False
    generation: int = 0

    def ports(self) -> list[int]:
        return [port for port, _ in self.bound]

    async def start_sites(
        self, _runner: Any, port: int, _gate: Any, ssl_context: Any = None, **_kw: Any
    ) -> list[Any]:
        self.bound.append((port, ssl_context))
        if ssl_context is not None and self.refuse_tls:
            return []
        self.generation += 1
        name = f"100.64.0.1:{port}#{self.generation}"
        return [SimpleNamespace(name=name, _server=_Server(self.released, name))]


@pytest.fixture
def binder(monkeypatch: pytest.MonkeyPatch) -> _Binder:
    fake = _Binder()
    monkeypatch.setattr(tailnet_direct, "start_sites", fake.start_sites)
    return fake


async def _start(
    https_port: int, owner: SelfNode = OWNER, reserved: tuple[int, ...] = ()
) -> tuple[list[Any], DirectGate, web.Application]:
    """Start the listener; its background HTTPS task runs on its own."""
    app = web.Application()
    app["allowed_origins"] = set()
    gate = DirectGate(owner=owner, port=0)
    active = DirectResolution(tailnet_direct.STATE_ACTIVE, gate=gate)
    sites = await tailnet_direct_listener.start(
        app, object(), PORT, active, https_port=https_port, reserved_ports=reserved  # type: ignore[arg-type]
    )
    return sites, gate, app


async def _stop(gate: DirectGate) -> None:
    await finished(
        tailnet_direct_listener.stop_https_renewal(tailnet_direct.GateRef(gate=gate)),
        "the HTTPS task to stop",
    )


async def _published_https() -> None:
    await async_wait_until(
        lambda: access.tailnet_direct().urls[0].startswith("https://"),
        describe=lambda: access.tailnet_direct().urls,
    )


async def _ended(gate: DirectGate) -> None:
    """Wait for an HTTPS task that gives up to end."""
    task = gate.tls_renewal
    if task is not None:
        await finished(task, "the HTTPS task to give up")


@pytest.mark.asyncio
async def test_the_plain_listener_is_published_before_the_certificate_is_asked_for(
    monkeypatch: pytest.MonkeyPatch, binder: _Binder
) -> None:
    asked = asyncio.Event()
    release = asyncio.Event()
    published: list[tuple[str, ...]] = []

    async def slow_load(_name: str) -> tailnet_direct_tls.Certificate | None:
        published.append(access.tailnet_direct().urls)
        asked.set()
        await release.wait()
        return None

    monkeypatch.setattr(tailnet_direct_tls, "load", slow_load)
    sites, gate, app = await _start(HTTPS_PORT)
    assert len(sites) == 1 and binder.ports() == [PORT]
    assert access.tailnet_direct().state == tailnet_direct.STATE_ACTIVE
    assert tailnet_direct.direct_origins(gate, PORT) <= app["allowed_origins"]
    assert tailnet_direct.direct_origins(gate, PORT) == access.tailnet_direct().origins
    await await_until(asked, what="the certificate request")
    assert published[0] and published[0][0].startswith("http://")
    release.set()
    await _stop(gate)


@pytest.mark.asyncio
async def test_the_https_sites_bind_beside_the_plain_ones_and_are_published(
    daemon: list[str], binder: _Binder
) -> None:
    sites, gate, app = await _start(HTTPS_PORT)
    assert len(sites) == 1
    await _published_https()
    assert binder.ports() == [PORT, HTTPS_PORT]
    assert binder.bound[0][1] is None and isinstance(binder.bound[1][1], ssl.SSLContext)
    assert f"https://{NAME}:{HTTPS_PORT}" in app["allowed_origins"]
    assert access.tailnet_direct().urls[0] == f"https://{NAME}:{HTTPS_PORT}/"
    # The plain MagicDNS link is not shown; its listener's origin is still published.
    assert f"http://{NAME}:{PORT}" in access.tailnet_direct().origins
    assert f"https://{NAME}:{HTTPS_PORT}" in access.tailnet_direct().origins
    await _stop(gate)


@pytest.mark.asyncio
async def test_the_https_port_off_binds_no_tls_site(daemon: list[str], binder: _Binder) -> None:
    sites, gate, app = await _start(0)
    assert binder.ports() == [PORT] and len(sites) == 1
    assert daemon == [] and gate.tls_renewal is None
    assert not any(o.startswith("https://") for o in app["allowed_origins"])


@pytest.mark.asyncio
@pytest.mark.parametrize("port", [80, 1023, PORT])
async def test_a_port_an_unprivileged_process_cannot_use_or_the_dashboards_own_stays_off(
    daemon: list[str], binder: _Binder, port: int
) -> None:
    sites, gate, _app = await _start(port)
    await _ended(gate)
    assert binder.ports() == [PORT] and len(sites) == 1
    assert daemon == []


@pytest.mark.asyncio
async def test_the_port_tailscale_serve_uses_stays_off(daemon: list[str], binder: _Binder) -> None:
    _sites, gate, _app = await _start(HTTPS_PORT, reserved=(HTTPS_PORT,))
    await _ended(gate)
    assert binder.ports() == [PORT] and daemon == []


@pytest.mark.asyncio
@pytest.mark.parametrize("port_free", [False, None])
async def test_a_port_serve_may_use_stays_off(
    daemon: list[str],
    binder: _Binder,
    serve_port_state: list[tailnet_serve.ServeState],
    port_free: bool | None,
) -> None:
    serve_port_state[0] = tailnet_serve.ServeState(None, None, "x", port_free=port_free)
    _sites, gate, _app = await _start(HTTPS_PORT)
    await _ended(gate)
    assert binder.ports() == [PORT] and daemon == []


@pytest.mark.asyncio
async def test_a_machine_with_no_magicdns_name_stays_plain(
    daemon: list[str], binder: _Binder
) -> None:
    nameless = dataclasses.replace(OWNER, dns_name="")
    sites, gate, _app = await _start(HTTPS_PORT, nameless)
    await _ended(gate)
    assert binder.ports() == [PORT] and len(sites) == 1
    assert daemon == []


@pytest.mark.asyncio
async def test_a_refused_certificate_leaves_the_plain_listener_running(
    monkeypatch: pytest.MonkeyPatch, binder: _Binder
) -> None:
    asked: list[str] = []
    refused = tailnet_serve.ServeResult(False, "failed", "HTTPS is not enabled for the tailnet")

    def issue(name: str, *_a: Any) -> tailnet_serve.ServeResult:
        asked.append(name)
        return refused

    monkeypatch.setattr(tailnet_serve, "issue_cert", issue)
    sites, gate, app = await _start(HTTPS_PORT)
    await async_wait_until(lambda: asked, describe=lambda: asked)
    await _stop(gate)
    assert binder.ports() == [PORT] and len(sites) == 1
    assert access.tailnet_direct().state == tailnet_direct.STATE_ACTIVE
    assert not any(o.startswith("https://") for o in app["allowed_origins"])


@pytest.mark.asyncio
async def test_a_round_that_raises_is_logged_and_the_listener_keeps_running(
    monkeypatch: pytest.MonkeyPatch, binder: _Binder, caplog: pytest.LogCaptureFixture
) -> None:
    async def boom(_name: str) -> tailnet_direct_tls.Certificate | None:
        raise RuntimeError("the executor is gone")

    monkeypatch.setattr(tailnet_direct_tls, "load", boom)
    with caplog.at_level("WARNING"):
        sites, gate, _app = await _start(HTTPS_PORT)
        await async_wait_until(
            lambda: "renewal failed to run" in caplog.text, describe=lambda: caplog.text
        )
    await _stop(gate)
    assert len(sites) == 1 and binder.ports() == [PORT]


@pytest.mark.asyncio
async def test_a_task_that_raises_is_logged_and_the_listener_keeps_running(
    monkeypatch: pytest.MonkeyPatch, binder: _Binder, caplog: pytest.LogCaptureFixture
) -> None:
    def boom(*_a: Any, **_k: Any) -> tailnet_serve.ServeState:
        raise RuntimeError("the executor is gone")

    monkeypatch.setattr(tailnet_serve, "serve_state", boom)
    sites, gate, _app = await _start(HTTPS_PORT)
    await _ended(gate)
    assert len(sites) == 1 and "tailnet direct HTTPS stopped" in caplog.text


@pytest.mark.asyncio
async def test_tls_sites_that_do_not_all_bind_publish_nothing(
    daemon: list[str], binder: _Binder
) -> None:
    binder.refuse_tls = True
    sites, gate, app = await _start(HTTPS_PORT)
    await async_wait_until(lambda: HTTPS_PORT in binder.ports(), describe=binder.ports)
    await _stop(gate)
    assert len(sites) == 1
    assert not any(o.startswith("https://") for o in app["allowed_origins"])
    assert access.tailnet_direct().urls[0].startswith("http://")


def _https(app: web.Application) -> tailnet_direct_listener._Https:
    gate = DirectGate(owner=OWNER, port=PORT)
    active = DirectResolution(tailnet_direct.STATE_ACTIVE, gate=gate)
    return tailnet_direct_listener._Https(
        app, object(), PORT, active, gate, HTTPS_PORT  # type: ignore[arg-type]
    )


@pytest.mark.asyncio
async def test_a_renewal_with_the_same_certificate_changes_nothing(
    binder: _Binder, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked: list[str] = []

    def issue(name: str, cert_file: str, key_file: str) -> tailnet_serve.ServeResult:
        # The daemon answers from its cache: the files it wrote the first time.
        asked.append(name)
        if not Path(cert_file).exists():
            _write_certificate(cert_file, key_file)
        return tailnet_serve.ServeResult(True, "ok", "")

    monkeypatch.setattr(tailnet_serve, "issue_cert", issue)
    https = _https(web.Application())
    await https.renew()
    first = https.held.sites
    await https.renew()
    assert asked == [NAME, NAME]
    assert binder.ports() == [HTTPS_PORT] and https.held.sites == first
    assert binder.released == []


@pytest.mark.asyncio
async def test_a_new_certificate_replaces_the_sites_on_a_new_context(
    daemon: list[str], binder: _Binder
) -> None:
    https = _https(web.Application())
    await https.renew()
    old_name = https.held.sites[0].name
    await https.renew()  # the fake daemon writes a fresh certificate each time it is asked
    assert binder.ports() == [HTTPS_PORT, HTTPS_PORT]
    first, second = (context for _port, context in binder.bound)
    assert first is not second
    assert binder.released == [old_name]
    assert https.held.sites[0].name != old_name
    assert access.tailnet_direct().urls[0] == f"https://{NAME}:{HTTPS_PORT}/"


@pytest.mark.asyncio
async def test_a_new_certificate_that_does_not_bind_withdraws_the_link(
    daemon: list[str], binder: _Binder
) -> None:
    https = _https(web.Application())
    await https.renew()
    assert access.tailnet_direct().urls[0].startswith("https://")
    binder.refuse_tls = True
    await https.renew()
    assert not https.held.serving and len(binder.released) == 1
    published = access.tailnet_direct()
    assert published.urls and not any(u.startswith("https://") for u in published.urls)
    assert f"http://{NAME}:{PORT}" in published.origins
    assert f"https://{NAME}:{HTTPS_PORT}" not in published.origins
    binder.refuse_tls = False
    await https.renew()  # the next round binds again
    assert https.held.serving and access.tailnet_direct().urls[0].startswith("https://")


@pytest.mark.asyncio
async def test_a_renewal_with_no_certificate_keeps_the_sites(
    daemon: list[str], binder: _Binder, monkeypatch: pytest.MonkeyPatch
) -> None:
    https = _https(web.Application())
    await https.renew()
    sites = https.held.sites
    refused = tailnet_serve.ServeResult(False, "timeout", "slow")
    monkeypatch.setattr(tailnet_serve, "issue_cert", lambda *_a: refused)
    await https.renew()
    assert https.held.sites == sites and binder.released == []
    assert access.tailnet_direct().urls[0].startswith("https://")


@pytest.mark.asyncio
async def test_the_task_renews_each_interval(
    daemon: list[str], binder: _Binder, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(tailnet_direct_tls, "RENEW_INTERVAL_SECS", 0)
    _sites, gate, _app = await _start(HTTPS_PORT)
    await async_wait_until(lambda: len(daemon) >= 2, describe=lambda: daemon)
    await _stop(gate)
    assert set(daemon) == {NAME}


@pytest.mark.asyncio
async def test_a_round_that_raises_after_releasing_the_sites_withdraws_the_link(
    daemon: list[str], binder: _Binder, monkeypatch: pytest.MonkeyPatch
) -> None:
    bind = binder.start_sites

    async def once_then_raise(*args: Any, **kwargs: Any) -> list[Any]:
        if binder.generation >= 2:
            raise RuntimeError("the runner is gone")
        return await bind(*args, **kwargs)

    monkeypatch.setattr(tailnet_direct, "start_sites", once_then_raise)
    monkeypatch.setattr(tailnet_direct_tls, "RENEW_INTERVAL_SECS", 0)
    _sites, gate, _app = await _start(HTTPS_PORT)
    await async_wait_until(
        lambda: binder.released and access.tailnet_direct().urls[0].startswith("http://"),
        describe=lambda: (binder.released, access.tailnet_direct().urls),
    )
    await _stop(gate)


@pytest.mark.asyncio
async def test_shutdown_waits_for_the_task_to_release_its_sites(
    daemon: list[str], binder: _Binder
) -> None:
    _sites, gate, _app = await _start(HTTPS_PORT)
    await _published_https()
    task = gate.tls_renewal
    assert task is not None and not task.done()
    await tailnet_direct_listener.stop_https_renewal(tailnet_direct.GateRef(gate=gate))
    assert task.cancelled()
    assert len(binder.released) == 1
    await tailnet_direct_listener.stop_https_renewal(tailnet_direct.GateRef())


@pytest.mark.asyncio
async def test_withdrawn_sites_take_back_only_the_origin_the_task_added(
    daemon: list[str], binder: _Binder
) -> None:
    app = web.Application()
    app["allowed_origins"] = set()
    https = _https(app)
    origin = f"https://{NAME}:{HTTPS_PORT}"
    await https.renew()
    assert origin in app["allowed_origins"]
    binder.refuse_tls = True
    await https.renew()
    assert origin not in app["allowed_origins"]
    # An origin that was in the set before the task bound stays when its sites go.
    app["allowed_origins"].add(origin)
    binder.refuse_tls = False
    await https.renew()
    https.withdraw()
    assert origin in app["allowed_origins"]


@pytest.mark.asyncio
async def test_the_task_ending_takes_its_origin_back(daemon: list[str], binder: _Binder) -> None:
    _sites, gate, app = await _start(HTTPS_PORT)
    await _published_https()
    assert f"https://{NAME}:{HTTPS_PORT}" in app["allowed_origins"]
    await _stop(gate)
    assert not any(o.startswith("https://") for o in app["allowed_origins"])


@pytest.mark.asyncio
async def test_a_withdrawal_after_https_served_keeps_the_plain_name_link_out(
    daemon: list[str], binder: _Binder
) -> None:
    plain_name = f"http://{NAME}:{PORT}/"
    https = _https(web.Application())
    https.publish()
    assert plain_name in access.tailnet_direct().urls
    await https.renew()
    binder.refuse_tls = True
    await https.renew()
    urls = access.tailnet_direct().urls
    assert urls and not any(u.startswith("https://") for u in urls)
    assert plain_name not in urls
    assert f"http://{NAME}:{PORT}" in access.tailnet_direct().origins


@pytest.mark.asyncio
async def test_a_renewal_keeps_the_sites_when_serve_may_use_the_port(
    daemon: list[str], binder: _Binder, serve_port_state: list[tailnet_serve.ServeState]
) -> None:
    https = _https(web.Application())
    await https.renew()
    sites = https.held.sites
    serve_port_state[0] = tailnet_serve.ServeState(None, None, "x", port_free=None)
    await https.renew()  # a new certificate, but the port may be Serve's now
    assert https.held.sites == sites and binder.released == []
    assert binder.ports() == [HTTPS_PORT]


@pytest.mark.asyncio
async def test_a_renewal_withdraws_the_sites_when_serve_takes_the_port(
    binder: _Binder,
    monkeypatch: pytest.MonkeyPatch,
    serve_port_state: list[tailnet_serve.ServeState],
) -> None:
    def cached(name: str, cert_file: str, key_file: str) -> tailnet_serve.ServeResult:
        # The daemon answers from its cache: the same certificate every round.
        if not Path(cert_file).exists():
            _write_certificate(cert_file, key_file)
        return tailnet_serve.ServeResult(True, "ok", "")

    monkeypatch.setattr(tailnet_serve, "issue_cert", cached)
    app = web.Application()
    app["allowed_origins"] = set()
    https = _https(app)
    origin = f"https://{NAME}:{HTTPS_PORT}"
    await https.renew()
    assert https.held.serving and origin in app["allowed_origins"]
    serve_port_state[0] = tailnet_serve.ServeState(False, True, "another service", port_free=False)
    await https.renew()
    assert not https.held.serving and len(binder.released) == 1
    assert origin not in app["allowed_origins"]
    published = access.tailnet_direct()
    assert not any(u.startswith("https://") for u in published.urls)
    assert origin not in published.origins


@pytest.mark.asyncio
async def test_an_unreadable_serve_status_keeps_sites_with_the_same_certificate(
    binder: _Binder,
    monkeypatch: pytest.MonkeyPatch,
    serve_port_state: list[tailnet_serve.ServeState],
) -> None:
    def cached(name: str, cert_file: str, key_file: str) -> tailnet_serve.ServeResult:
        if not Path(cert_file).exists():
            _write_certificate(cert_file, key_file)
        return tailnet_serve.ServeResult(True, "ok", "")

    monkeypatch.setattr(tailnet_serve, "issue_cert", cached)
    app = web.Application()
    app["allowed_origins"] = set()
    https = _https(app)
    await https.renew()
    sites = https.held.sites
    serve_port_state[0] = tailnet_serve.ServeState(None, None, "x", port_free=None)
    await https.renew()
    assert https.held.sites == sites and binder.released == []
    assert f"https://{NAME}:{HTTPS_PORT}" in app["allowed_origins"]
    assert access.tailnet_direct().urls[0].startswith("https://")


# -- start_after_bind -------------------------------------------------------- #


def _with_serve(cfg: KiroCrewConfig, *, enabled: bool, https_port: int) -> KiroCrewConfig:
    ts = dataclasses.replace(cfg.dashboard.tailscale, enabled=enabled, https_port=https_port)
    return dataclasses.replace(cfg, dashboard=dataclasses.replace(cfg.dashboard, tailscale=ts))


@pytest.mark.asyncio
@pytest.mark.parametrize(("serve_on", "binds"), [(False, True), (True, False)])
async def test_start_after_bind_reserves_the_serve_port_only_while_serve_is_on(
    daemon: list[str],
    binder: _Binder,
    monkeypatch: pytest.MonkeyPatch,
    serve_on: bool,
    binds: bool,
) -> None:
    gate = DirectGate(owner=OWNER, port=0)

    async def resolved(*_a: Any) -> DirectResolution:
        return DirectResolution(tailnet_direct.STATE_ACTIVE, gate=gate)

    monkeypatch.setattr(tailnet_direct_listener, "resolve", resolved)
    app = web.Application()
    app["allowed_origins"] = set()
    cfg = _with_serve(_cfg(HTTPS_PORT), enabled=serve_on, https_port=HTTPS_PORT)
    await tailnet_direct_listener.start_after_bind(
        app, object(), PORT, cfg, tailnet_direct.GateRef(), local_only=True  # type: ignore[arg-type]
    )
    if binds:
        await _published_https()
        await _stop(gate)
        assert binder.ports() == [PORT, HTTPS_PORT]
    else:
        await _ended(gate)
        assert binder.ports() == [PORT] and daemon == []


def test_the_server_context_ignores_a_client_side_replacement_of_ssl_context(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from kiro_crew import _ssl_compat

    class Replacement(ssl.SSLContext):
        """What truststore installs: a client-side class that is not the interpreter's own."""

    Replacement.__module__ = "truststore._api"
    monkeypatch.setattr(ssl, "SSLContext", Replacement)
    context = _ssl_compat.server_context()
    assert type(context).__module__ == "ssl" and not isinstance(context, Replacement)
    assert type(context).__name__ == "SSLContext"


_INJECTED_SERVER = """
import asyncio, ssl, sys
import truststore
truststore.inject_into_ssl()
from kiro_crew.dashboard import tailnet_direct_tls
from kiro_crew import _ssl_compat

async def main():
    context = _ssl_compat.server_context()
    context.load_cert_chain(sys.argv[1], sys.argv[2])
    done = asyncio.Event()

    async def handle(reader, writer):
        writer.write(b"hello")
        await writer.drain()
        writer.close()
        done.set()

    server = await asyncio.start_server(handle, "127.0.0.1", 0, ssl=context)
    print(server.sockets[0].getsockname()[1], flush=True)
    await asyncio.wait_for(done.wait(), 60)
    server.close()

asyncio.run(main())
"""


def test_a_listener_context_handshakes_in_a_process_that_injected_the_system_trust_store(
    tmp_path: Path,
) -> None:
    """The gateway swaps in truststore's client-side ``SSLContext`` on macOS and Windows."""
    pytest.importorskip("truststore")
    import socket
    import subprocess
    import sys

    cert, key = tmp_path / "cert.pem", tmp_path / "key.pem"
    _write_certificate(str(cert), str(key))
    child = subprocess.Popen(  # noqa: S603 - this interpreter, a fixed script, no shell
        [sys.executable, "-c", _INJECTED_SERVER, str(cert), str(key)],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
    )
    try:
        assert child.stdout is not None
        port = int(child.stdout.readline())
        client = ssl.create_default_context()
        client.minimum_version = ssl.TLSVersion.TLSv1_2
        client.check_hostname = False
        client.verify_mode = ssl.CERT_NONE
        with socket.create_connection(("127.0.0.1", port), timeout=default_timeout()) as raw:
            with client.wrap_socket(raw, server_hostname=NAME) as tls:
                assert tls.recv(5) == b"hello"
        assert child.wait(timeout=default_timeout()) == 0
    finally:
        if child.poll() is None:
            child.kill()
        child.communicate(timeout=default_timeout())
