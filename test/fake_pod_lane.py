"""A second remote-provisioner lane for ``ctx.hosts.pod`` tests: a host in a temp folder.

The "host" is a home folder under ``tmp_path`` on this machine. Its lane's
``PodTransport`` (``platform/interfaces_pods.py``) is what a real lane would offer:

* ``run`` runs core's script with ``sh -c`` as that home's user, honouring the timeout;
* ``forward`` is a loopback relay thread from the gateway's port to the host's port.

The host has what a real one needs and no more: ``git`` (its own config sends the public
repository's URL to a local bare repository, as a host's own git config may), and a stub
``kirocrew`` whose ``pod`` verbs start, read, mint a token for and stop a tiny HTTP server.
Nothing in core is told which lane it is: the job picks the detached runner because the
host's environment forces it (``KIROCREW_POD_BACKEND=detached``), as a host without systemd
would decide on its own.
"""

from __future__ import annotations

import os
import shutil
import socket
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any, Optional

from kiro_crew.platform.interfaces_pods import PodRunResult, PodTransportError
from kiro_crew.testing.wait import default_timeout

#: The token the stub ``kirocrew pod token`` prints.
FAKE_POD_TOKEN = "fake-lane-token-0123456789abcdef"

#: The stub ``kiro_crew.pod.config``: a service pinned to the data home the CLI uses.
_STUB_CONFIG = """import os


class PodConfig:
    @classmethod
    def load(cls):
        return cls()


def environment_vars(cfg):
    home = os.environ.get("KIROCREW_HOME")
    return {"KIROCREW_HOME": home} if home else {}
"""

#: The stub ``kirocrew``: the ``pod`` verbs the host job runs, on one HTTP server per pod.
_STUB = r'''
import json, os, signal, subprocess, sys, time, urllib.request
HOME = os.path.expanduser("~")
# Where the real tools write, each from its own variable or else under HOME.
STATE = os.environ.get("KIROCREW_POD_ROOT") or os.path.join(HOME, ".kirocrew-pods")
WRITES = (
    os.environ.get("npm_config_cache") or os.path.join(HOME, ".npm"),
    os.environ.get("PIP_CACHE_DIR")
    or os.path.join(os.environ.get("XDG_CACHE_HOME") or os.path.join(HOME, ".cache"), "pip"),
    os.path.join(os.environ.get("KIROCREW_HOME") or os.path.join(HOME, ".kiro", "crew"), "pods"),
    os.path.join(os.environ.get("XDG_CONFIG_HOME") or os.path.join(HOME, ".config"), "kiro-desktop"),
    os.path.join(os.environ.get("XDG_DATA_HOME") or os.path.join(HOME, ".local", "share"), "kiro"),
)
SERVER = """
import http.server, json, sys
class H(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        body = json.dumps({"path": self.path, "pod": sys.argv[2]}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(body)
    do_HEAD = do_GET
    def log_message(self, *a):
        pass
http.server.HTTPServer(("127.0.0.1", int(sys.argv[1])), H).serve_forever()
"""
def doc(name):
    try:
        with open(os.path.join(STATE, name + ".json")) as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return {}
def health(port):
    try:
        with urllib.request.urlopen("http://127.0.0.1:%d/api/health" % port, timeout=5) as r:
            return r.status
    except Exception:
        return 0
def out(value):
    print(json.dumps(value))
args = sys.argv[1:]
if args == ["--version"]:
    print("kirocrew 0.0.0-stub")
    sys.exit(0)
if args[:1] != ["pod"]:
    sys.exit(2)
if "--help" in args:
    print("usage: kirocrew pod up NAME --checkout DIR --provision --json --no-token --sign-in MODE")
    print("verbs: up status url api token down logs restart --expect-checkout")
    sys.exit(0)
verb, name = args[1], (args[2] if len(args) > 2 else "")
os.makedirs(STATE, exist_ok=True)
if name == "--help":
    # A CLI of this release: its pod verbs take the guard option.
    print("usage: kirocrew pod %s NAME [--json] [--expect-checkout PATH]" % verb)
    sys.exit(0)
if "--expect-checkout" in args:
    # The pod CLI's guard: act only on the pod pinned to that checkout (no real lock here).
    i = args.index("--expect-checkout")
    expected, args = args[i + 1], args[:i] + args[i + 2:]
    pinned = doc(name).get("checkout")
    if not pinned or os.path.realpath(pinned) != os.path.realpath(expected):
        out({"name": name, "outcome": "failed", "pin": "pinned" if pinned else "absent",
             "checkout": pinned, "refused": "expect_checkout", "error": "not pinned there"})
        sys.exit(1)
if verb == "up":
    import socket
    for folder in WRITES:
        os.makedirs(folder, exist_ok=True)
        with open(os.path.join(folder, name + ".written"), "w") as fh:
            fh.write("x")
    with open(os.path.join(HOME, ".kirocrew-last-pod"), "w") as fh:
        fh.write(name)
    sign_in = "key" if os.environ.get("KIRO_API_KEY") else "none"
    # What a real pod up reads for ``api_key`` (``pod/sign_in.py``): the key line in its
    # data home's ``.env`` and the mode in its ``config.json``.
    crew = os.environ.get("KIROCREW_HOME") or ""
    try:
        with open(os.path.join(crew, ".env")) as fh:
            saved = [l for l in fh.read().splitlines() if l.startswith("POD_KIRO_API_KEY=")]
        with open(os.path.join(crew, "config.json")) as fh:
            mode = (json.load(fh).get("pods") or {}).get("sign_in")
    except (OSError, ValueError):
        saved, mode = [], ""
    flag = args[args.index("--sign-in") + 1] if "--sign-in" in args else ""
    if flag == "none":
        sign_in = "none"
    elif sign_in == "none" and saved and mode == "api_key":
        sign_in = "pod_key"
    with open(os.path.join(STATE, name + ".sign-in"), "w") as fh:
        fh.write(sign_in)
    probe = socket.socket(); probe.bind(("127.0.0.1", 0)); port = probe.getsockname()[1]; probe.close()
    proc = subprocess.Popen([sys.executable, "-c", SERVER, str(port), name],
                            start_new_session=True, stdin=subprocess.DEVNULL,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    with open(os.path.join(STATE, name + ".json"), "w") as fh:
        json.dump({"pid": proc.pid, "port": port, "checkout": args[args.index("--checkout") + 1]}, fh)
    deadline = time.time() + 30
    while time.time() < deadline and health(port) != 200:
        time.sleep(0.1)
    out({"status": "up", "port": port, "health": health(port)})
elif verb == "status":
    d = doc(name)
    port = d.get("port", 0)
    up = bool(port) and health(port) == 200
    pin = {"pin": "pinned", "checkout": d["checkout"]} if d.get("checkout") else {"pin": "absent", "checkout": None}
    # The boot's sign-in mode, as a real ``pod status --json`` reports it (``pod/read_json.py``).
    try:
        with open(os.path.join(STATE, name + ".sign-in")) as fh:
            booted = {"pod_key": "api_key", "none": "none", "key": "host"}.get(fh.read().strip())
    except OSError:
        booted = None
    mode = {"sign_in": booted} if booted else {}
    out({"status": "up" if up else "down", "port": port, "health": health(port) if port else 0, **pin, **mode})
elif verb == "url":
    port = doc(name).get("port", 0)
    out({"port": port, "status": "up" if port and health(port) == 200 else "down"})
elif verb == "token":
    print("@TOKEN@")
elif verb == "api":
    d = doc(name)
    with urllib.request.urlopen("http://127.0.0.1:%d%s" % (d["port"], args[4]), timeout=10) as r:
        out({"status": r.status, "body": r.read().decode()})
elif verb == "logs":
    out({"log": "stub log of " + name})
elif verb == "restart":
    out({"status": "up", "port": doc(name).get("port", 0)})
elif verb == "down":
    d = doc(name)
    if d.get("pid"):
        try:
            os.killpg(d["pid"], signal.SIGTERM)
        except OSError:
            pass
    try:
        os.remove(os.path.join(STATE, name + ".json"))
    except OSError:
        pass
    out({"outcome": "reclaimed"})
else:
    sys.exit(2)
'''.replace("@TOKEN@", FAKE_POD_TOKEN)


class FakeHost:
    """A host in *root*: its home, its ``kirocrew``, and its git config."""

    def __init__(self, root: Path, public_bare: Path, *urls: str) -> None:
        self.root = root
        self.home = root / "home"
        #: More of the host user's own environment (a sign-in the machine itself has).
        self.extra_env: dict[str, str] = {}
        bin_dir = self.home / ".local" / "bin"
        bin_dir.mkdir(parents=True)
        stub = bin_dir / "kirocrew"
        stub.write_text(f"#!{sys.executable}\n{_STUB}", encoding="utf-8")
        # What the capability probe looks for in the stub's interpreter: the pod runners.
        site = root / "stub-site" / "kiro_crew" / "pod"
        site.mkdir(parents=True)
        for init in (site.parent / "__init__.py", site / "__init__.py"):
            init.write_text("", encoding="utf-8")
        for runner in ("unit", "launchd", "detached"):
            (site / f"{runner}.py").write_text("", encoding="utf-8")
        # Its pod CLI runs detached even on a systemd boot, as the job asks (``able``).
        (site / "detached.py").write_text("def selected():\n    return True\n", encoding="utf-8")
        # Its pod service is given the data home the CLI uses, as the job asks (``able``).
        (site / "config.py").write_text(_STUB_CONFIG, encoding="utf-8")
        self.site = root / "stub-site"
        pass_the_kernel_probe(self.site)
        stub.chmod(0o755)
        # The preflight needs a Node.js at the dashboard's floor whatever the test computer
        # has on its fixed PATH: one that says it is, and passes anything else on.
        for tool, version in (("node", "v22.12.0"), ("npm", "10.9.0")):
            real = shutil.which(tool) or "/bin/false"
            wrapper = bin_dir / tool
            wrapper.write_text(
                f'#!/bin/sh\n[ "$1" = --version ] && {{ echo {version}; exit 0; }}\n'
                f'exec "{real}" "$@"\n',
                encoding="utf-8",
            )
            wrapper.chmod(0o755)
        rewrites = "".join(f"\tinsteadOf = {url}\n" for url in urls)
        (self.home / ".gitconfig").write_text(
            f'[url "file://{public_bare}"]\n{rewrites}'
            "[user]\n\tname = host\n\temail = host@example.test\n",
            encoding="utf-8",
        )

    def env(self) -> dict[str, str]:
        return {
            "HOME": str(self.home),
            "KCHP_LOGIN_PATH": "",
            "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
            "KIROCREW_POD_BACKEND": "detached",
            "LANG": "C.UTF-8",
            "PYTHONPATH": str(self.site),
            **self.extra_env,
        }

    def stop_all(self) -> None:
        """End every process the host started (the pods' servers, a job left running)."""
        pod_roots = (self.home / ".kirocrew-pods", self.home / "kirocrew-host-pods" / "pod-homes")
        for state in (s for root in pod_roots for s in root.glob("*.json")):
            _kill_group(state)
        for proc_file in (self.home / "kirocrew-host-pods" / "pods").glob("*/*.proc.json"):
            _kill_group(proc_file)


#: A fake host's pods are fakes, so the driver's kernel probe passes on a test runner
#: whose kernel has no pidfd. Only the probe's own process is changed.
_PROBE_SHIM = (
    "try:\n"
    '    with open("/proc/self/cmdline", "rb") as handle:\n'
    '        probe = b"call(434, os.getpid()" in handle.read()\n'
    "except OSError:\n"
    "    probe = False\n"
    "if probe:\n"
    "    import os\n"
    "    os._exit(0)\n"
)


def pass_the_kernel_probe(site: Path) -> None:
    """Put the probe's stand-in on *site*, a fake host's ``PYTHONPATH``."""
    site.mkdir(parents=True, exist_ok=True)
    (site / "sitecustomize.py").write_text(_PROBE_SHIM, encoding="utf-8")


def _kill_group(record: Path) -> None:
    import json
    import signal

    try:
        pid = int(json.loads(record.read_text(encoding="utf-8")).get("pid") or 0)
    except (OSError, ValueError):
        return
    if pid > 1:
        try:
            os.killpg(pid, signal.SIGKILL)
        except OSError:
            pass


class _Relay:
    """A loopback port that relays each connection to the host's port: ``PodForward``."""

    def __init__(self, local_port: int, remote_port: int) -> None:
        self.local_port = local_port
        self._remote = remote_port
        self._server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._server.bind(("127.0.0.1", local_port))
        self._server.listen(8)
        self._closed = threading.Event()
        self.closes = 0
        threading.Thread(target=self._accept, daemon=True, name="fake-lane-relay").start()

    def _accept(self) -> None:
        while not self._closed.is_set():
            try:
                conn, _ = self._server.accept()
            except OSError:
                return
            try:
                upstream = socket.create_connection(
                    ("127.0.0.1", self._remote), timeout=default_timeout()
                )
            except OSError:
                conn.close()
                continue
            for a, b in ((conn, upstream), (upstream, conn)):
                threading.Thread(target=_pipe, args=(a, b), daemon=True).start()

    def alive(self) -> bool:
        return not self._closed.is_set()

    def close(self) -> None:
        self.closes += 1
        self._closed.set()
        try:
            self._server.close()
        except OSError:
            pass


def _pipe(src: socket.socket, dst: socket.socket) -> None:
    try:
        while True:
            chunk = src.recv(65536)
            if not chunk:
                break
            dst.sendall(chunk)
    except OSError:
        pass
    finally:
        for sock in (src, dst):
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass


class FakeLaneTransport:
    """``PodTransport`` to a :class:`FakeHost`; *forwards* ``False`` makes it run-only."""

    def __init__(self, host: FakeHost, *, forwards: bool = True, prefix: str = "") -> None:
        self.host = host
        self.forwards = forwards
        #: Prepended to every script, as a lane's own prefix is (the attach lane's).
        self.prefix = prefix
        self.scripts: list[str] = []
        self.relays: list[_Relay] = []

    def run(self, script: str, *, timeout_secs: float) -> PodRunResult:
        self.scripts.append(script)
        try:
            done = subprocess.run(
                ["sh", "-c", self.prefix + script],
                env=self.host.env(),
                cwd=str(self.host.home),
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout_secs,
            )
        except subprocess.TimeoutExpired as exc:
            out = exc.stdout if isinstance(exc.stdout, str) else ""
            return PodRunResult(-1, out, "", timed_out=True)
        return PodRunResult(done.returncode, done.stdout, done.stderr)

    def forward(self, remote_port: int, *, local_port: int, ready_secs: float) -> Any:
        if not self.forwards:
            raise PodTransportError("this lane carries no forwards")
        relay = _Relay(local_port, remote_port)
        self.relays.append(relay)
        return relay


class FakeLaneEngine:
    """The second lane's engine, as far as pods need one: it hands out the transport."""

    def __init__(self, transport: FakeLaneTransport) -> None:
        self.transport = transport
        self.asked: list[dict[str, Any]] = []

    def pod_transport(
        self, *, instance_id: str, tag: str, profile: str, region: str
    ) -> Optional[FakeLaneTransport]:
        self.asked.append(
            {"instance_id": instance_id, "tag": tag, "profile": profile, "region": region}
        )
        return self.transport


__all__ = ["FAKE_POD_TOKEN", "FakeHost", "FakeLaneEngine", "FakeLaneTransport"]
