"""The parts of the real-engine KAS test that run without the engine.

``test_kas_real_engine.py`` drives the real pinned engine; this file checks, on
every backend run, the pieces that test stands on: the event-stream frames decode
with botocore's own parser, the fake answers and records, the wrapper launcher
points only at loopback and passes Crew's argv through, both network guards refuse
an outside address before any packet, and no fixture holds a real person's data.
"""

from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from kiro_crew.loopback_http import loopback_urlopen
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

ROOT = Path(__file__).resolve().parents[1]
KAS_REAL = Path(__file__).resolve().parent / "kas_real"
sys.path.insert(0, str(KAS_REAL))

import engine_root  # noqa: E402
import eventstream  # noqa: E402
import fake_service  # noqa: E402

#: An address no packet is ever sent to (TEST-NET-3), and a name the guards must
#: not even look up.
OUTSIDE_IP = "203.0.113.1"
OUTSIDE_NAME = "example.com"


def _decode(body: bytes) -> list[tuple[dict, bytes]]:
    from botocore.eventstream import EventStreamBuffer

    buffer = EventStreamBuffer()
    buffer.add_data(body)
    return [(message.headers, message.payload) for message in buffer]


def test_frames_decode_with_botocore():
    body = eventstream.stream(
        [("assistantResponseEvent", {"content": "hi"}), ("metadataEvent", {"stopReason": "x"})]
    )
    messages = _decode(body)
    assert [headers[":event-type"] for headers, _ in messages] == [
        "assistantResponseEvent",
        "metadataEvent",
    ]
    assert all(headers[":message-type"] == "event" for headers, _ in messages)
    assert json.loads(messages[0][1]) == {"content": "hi"}


def _post(url: str, target: str, body: dict) -> tuple[int, bytes]:
    request = urllib.request.Request(
        url + "/",
        data=json.dumps(body).encode("utf-8"),
        headers={
            "Content-Type": "application/x-amz-json-1.0",
            "x-amz-target": target,
            "Authorization": f"Bearer {fake_service.PLACEHOLDER_TOKEN}",
        },
        method="POST",
    )
    try:
        # No proxy, the system's included: the fake is on 127.0.0.1.
        with loopback_urlopen(request, timeout=FALLBACK_TIMEOUT_SECS) as response:
            return response.status, response.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read()


def test_the_fake_answers_records_and_names_what_it_does_not_know(tmp_path):
    script = [[("assistantResponseEvent", {"content": "scripted"})]]
    service = fake_service.FakeService(tmp_path, turns=script)
    url = service.start()
    try:
        assert url.startswith("http://127.0.0.1:")
        status, body = _post(url, "Svc.ListAvailableModels", {"origin": "x"})
        assert status == 200
        assert json.loads(body)["defaultModel"]["modelId"] == fake_service.MODEL_ID
        status, body = _post(url, "Svc.GenerateAssistantResponse", {"conversationState": {}})
        assert status == 200
        assert json.loads(_decode(body)[0][1]) == {"content": "scripted"}
        status, body = _post(url, "Svc.GenerateAssistantResponse", {})
        assert [h[":event-type"] for h, _ in _decode(body)][-1] == "metadataEvent"
        status, _ = _post(url, "Svc.SomethingNew", {})
        assert status == 404
        # A method the engine is not expected to send is still recorded and named.
        head = urllib.request.Request(url + "/probe", method="HEAD")
        with pytest.raises(urllib.error.HTTPError) as refused:
            loopback_urlopen(head, timeout=FALLBACK_TIMEOUT_SECS)
        assert refused.value.code == 404
    finally:
        service.stop()
    assert service.unknown() == ["SomethingNew", "HEAD /probe"]
    assert service.unexpected() == ["SomethingNew", "HEAD /probe"]
    assert service.operations()[0] == "ListAvailableModels"
    assert all(call["placeholder_bearer"] for call in service.calls[:-1])
    assert not service.calls[-1]["placeholder_bearer"]
    lines = (tmp_path / "calls.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(lines) == 5
    assert "Bearer" not in "".join(lines)


@pytest.mark.parametrize(
    "url",
    [
        "http://10.0.0.1:80",
        "https://127.0.0.1:443",
        "http://127.0.0.1.example.com:80",
        "http://127.0.0.1:",
    ],
)
def test_the_wrapper_is_never_written_for_a_non_loopback_address(tmp_path, url):
    with pytest.raises(ValueError):
        engine_root.wrapper_script(Path("/bin/node"), url, tmp_path / "net.jsonl")


class _Engine:
    """The fields of an installed-engine record that ``wrapper_root`` reads."""

    def __init__(self, root: Path, node_bin: Path, acp_server: Path):
        from kiro_crew.agent_sdk.kas_bundle import pinned_version

        self.version = pinned_version()
        self.root = root
        self.node_bin = node_bin
        self.acp_server = acp_server
        self.node_version = "0"


def _stub_engine(tmp_path: Path) -> tuple[_Engine, Path]:
    """An engine whose ``node`` records its argv instead of running anything."""
    root = tmp_path / "engine"
    server = root / "bundle" / "acp-server.js"
    server.parent.mkdir(parents=True)
    server.write_text("// stand-in\n", encoding="utf-8")
    argv_log = tmp_path / "argv.json"
    node = root / "node"
    node.write_text(
        "#!/bin/sh\n"
        f"{shlex.quote(sys.executable)} -c 'import json,sys; json.dump(sys.argv[2:], open(sys.argv[1], \"w\"))' "
        f'{shlex.quote(str(argv_log))} "$@"\n',
        encoding="utf-8",
    )
    node.chmod(0o755)
    return _Engine(root, node, server), argv_log


#: The tests that cold-start a node or Python child share one worker, so their
#: starts never land together on a loaded shard.
_CHILDREN = pytest.mark.xdist_group("kas-real-offline-children")


@_CHILDREN
@pytest.mark.skipif(sys.platform == "win32", reason="the wrapper launcher is POSIX shell")
def test_crew_resolves_the_wrapper_root_and_the_wrapper_adds_only_loopback(tmp_path):
    from kiro_crew.acp import kas_bundle

    engine, argv_log = _stub_engine(tmp_path)
    url = "http://127.0.0.1:4321"
    wrap = engine_root.wrapper_root(engine, tmp_path / "wrap", url, tmp_path / "net.jsonl")
    found = kas_bundle.installed_bundle(root=wrap, version=engine.version)
    assert found is not None
    assert found.node_bin == wrap / engine.version / engine_root.WRAPPER_NAME
    assert found.acp_server.resolve() == engine.acp_server.resolve()

    crew_argv = [
        "--experimental-wasm-modules",
        str(found.acp_server),
        "--transport=stdio",
        "--auth=acp-callback",
        f"--cloud-config-endpoint={url}",
    ]
    subprocess.run([str(found.node_bin), *crew_argv], check=True, timeout=FALLBACK_TIMEOUT_SECS)
    seen = json.loads(argv_log.read_text(encoding="utf-8"))
    assert seen[:2] == ["--require", str(engine_root.GUARD)]
    assert seen[2:-2] == crew_argv
    assert seen[-2:] == [f"--endpoint={url}", f"--control-plane-endpoint={url}"]

    outside = [*crew_argv[:-1], "--cloud-config-endpoint=https://app.example"]
    refused = subprocess.run([str(found.node_bin), *outside], timeout=FALLBACK_TIMEOUT_SECS)
    assert refused.returncode == 97


_NODE_PROBE = """
const net = require("node:net");
const dns = require("node:dns");
const results = {};
const s = net.connect({ host: process.argv[1], port: 443 });
s.on("error", (e) => { results.tcp = e.code;
  dns.lookup(process.argv[2], (err) => { results.dns = err && err.code;
    fetch("https://" + process.argv[2] + "/").then(() => { results.fetch = "reached"; },
      (err) => { results.fetch = "refused"; }).finally(() => console.log(JSON.stringify(results)));
  });
});
"""


@_CHILDREN
@pytest.mark.skipif(shutil.which("node") is None, reason="needs node")
def test_the_node_guard_refuses_an_outside_address_before_any_packet(tmp_path):
    node = shutil.which("node")
    has_fetch = subprocess.run(
        [node, "-e", "process.exit(typeof fetch === 'function' ? 0 : 3)"],
        timeout=FALLBACK_TIMEOUT_SECS,
    )
    if has_fetch.returncode == 3:
        pytest.skip(f"{node} has no global fetch (Node 18 or later has it)")
    if has_fetch.returncode != 0:
        pytest.skip(
            f"{node} does not run (exit {has_fetch.returncode}), e.g. a shim with no runtime"
        )
    log = tmp_path / "net.jsonl"
    completed = subprocess.run(
        [
            node,
            "--require",
            str(engine_root.GUARD),
            "-e",
            _NODE_PROBE,
            OUTSIDE_IP,
            OUTSIDE_NAME,
        ],
        env={**os.environ, "KAS_E2E_NET_LOG": str(log)},
        capture_output=True,
        encoding="utf-8",
        timeout=FALLBACK_TIMEOUT_SECS,
    )
    results = json.loads(completed.stdout.strip().splitlines()[-1])
    assert results == {"tcp": "ECONNREFUSED", "dns": "ECONNREFUSED", "fetch": "refused"}
    kinds = [json.loads(line)["kind"] for line in log.read_text(encoding="utf-8").splitlines()]
    assert kinds[0] == "loaded"
    assert kinds[1:3] == ["tcp", "dns"] and len(kinds) >= 4


@_CHILDREN
def test_the_python_guard_refuses_an_outside_address_before_any_packet(tmp_path):
    log = tmp_path / "net.jsonl"
    probe = (
        "import socket, sys, json\n"
        f"sys.path.insert(0, {str(KAS_REAL)!r})\n"
        "import py_guard\n"
        "py_guard.install(sys.argv[1])\n"
        "out = {}\n"
        "s = socket.socket()\n"
        "try:\n    s.connect((sys.argv[2], 443))\nexcept ConnectionRefusedError:\n    out['tcp'] = 'refused'\n"
        "try:\n    socket.getaddrinfo(sys.argv[3], 443)\nexcept socket.gaierror:\n    out['dns'] = 'refused'\n"
        "server = socket.socket(); server.bind(('127.0.0.1', 0)); server.listen(1)\n"
        "socket.socket().connect(server.getsockname()); out['loopback'] = 'ok'\n"
        "print(json.dumps(out))\n"
    )
    completed = subprocess.run(
        [sys.executable, "-c", probe, str(log), OUTSIDE_IP, OUTSIDE_NAME],
        capture_output=True,
        encoding="utf-8",
        timeout=FALLBACK_TIMEOUT_SECS,
        check=True,
    )
    assert json.loads(completed.stdout) == {"tcp": "refused", "dns": "refused", "loopback": "ok"}
    assert len(log.read_text(encoding="utf-8").splitlines()) == 2


def _flaky_install(*errors):
    calls = []

    def install_once(root):
        calls.append(root)
        if len(calls) <= len(errors):
            raise errors[len(calls) - 1]
        return "installed"

    return install_once, calls


def test_the_install_retries_a_failed_download_only(tmp_path):
    from kiro_crew.acp.kas_bundle import KasBundleError

    pauses = []
    hiccup = KasBundleError("HTTPS download failed from https://cdn.invalid/x: timed out")
    once, calls = _flaky_install(hiccup, hiccup)
    assert engine_root.install_with_retries(tmp_path, install_once=once, pause=pauses.append) == (
        "installed"
    )
    assert len(calls) == 3 and len(pauses) == 2

    once, calls = _flaky_install(hiccup, hiccup, hiccup)
    with pytest.raises(KasBundleError, match="download failed"):
        engine_root.install_with_retries(tmp_path, install_once=once, pause=pauses.append)
    assert len(calls) == engine_root.INSTALL_TRIES

    for refusal in (
        KasBundleError("sha256 mismatch: got 0000…, expected 5fd2…  (corrupt download)"),
        KasBundleError("HTTPS download failed: body longer than the 10-byte ceiling (got 11)"),
    ):
        once, calls = _flaky_install(refusal)
        with pytest.raises(KasBundleError):
            engine_root.install_with_retries(tmp_path, install_once=once, pause=pauses.append)
        assert len(calls) == 1, refusal


def test_only_machine_mode_hands_the_engine_a_service_address():
    """The real-engine test adds ``--endpoint`` in a test-only launcher. A product
    path that adds it anywhere else could send a sign-in to another address."""
    pattern = re.compile(r"--(control-plane-)?endpoint=")
    holders = sorted(
        path.relative_to(ROOT).as_posix()
        for path in (ROOT / "src" / "kiro_crew").rglob("*.py")
        if pattern.search(path.read_text(encoding="utf-8", errors="replace"))
    )
    assert holders == ["src/kiro_crew/agent_sdk/kas_machine.py"]


#: What a fixture of a real person's run would hold.
_PERSONAL = {
    "a JWT": re.compile(r"eyJ[A-Za-z0-9_-]{10,}"),
    "a home folder": re.compile(r"/(home|Users)/[a-z]"),
    "an AWS account other than the zero one": re.compile(r"\b(?!0{12}\b)\d{12}\b"),
    "an email address": re.compile(r"[\w.+-]+@[\w-]+\.[\w.]+"),
    "an ARN": re.compile(r"arn:aws:"),
}


@pytest.mark.parametrize(
    "path",
    sorted(p for p in KAS_REAL.rglob("*") if p.suffix in {".py", ".cjs", ".json", ".jsonl"}),
    ids=lambda p: p.name,
)
def test_no_fixture_holds_a_real_persons_data(path):
    text = path.read_text(encoding="utf-8", errors="replace")
    found = [what for what, pattern in _PERSONAL.items() if pattern.search(text)]
    assert found == [], f"{path.name} holds {found}"
