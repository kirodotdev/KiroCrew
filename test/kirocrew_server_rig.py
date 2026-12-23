"""A whole Kiro Crew Server as real processes, for journeys that cross them.

:func:`kirocrew_server_rig` runs ``kirocrew server serve`` on loopback with the
developer sign-in, and adds what a journey asks for: people signed in to it, a pool
with a runner of its own, or a pool whose runners start in sandboxes of
:mod:`kirocrew_server_sandbox_stand_in`. The agents on the runners are the packaged
fake engine, so nothing here needs a model, an account or the internet. Every
process it starts, and all it wrote, is gone when it closes.

Synchronous, so the browser suite's harness uses it as it is; an async test calls it
through ``asyncio.to_thread``.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import signal
import socket
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
from http.cookiejar import CookieJar
from pathlib import Path
from typing import Any, Iterator, Optional

import kirocrew_server_sandbox_stand_in as stand_in

from kiro_crew.testing import fake_acp_backend_resume
from kiro_crew.testing.fake_kas_engine import fake_kas_engine_env
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, wait_until

ADMIN = "boss@example.com"
_CLI = [sys.executable, "-P", "-m", "kiro_crew", "server"]
#: The gateway's own names that must not reach the server or a runner beside it.
_NOT_OURS = ("KIROCREW_HOME", "KIRO_HOME", "KIROCREW_KIRO_BIN", "KIROCREW_WORKSPACE")


#: In the environment of every process of a rig, naming the rig's folder.
_MARK = "KIROCREW_SERVER_TEST_RIG"


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *_args: Any, **_kw: Any) -> None:
        return None


class Person:
    """Somebody signed in to the server in a browser of their own."""

    def __init__(self, url: str, email: str, name: str) -> None:
        self.url = url
        self.email = email
        self.name = name
        self._http = urllib.request.build_opener(
            urllib.request.ProxyHandler({}),
            urllib.request.HTTPCookieProcessor(CookieJar()),
            _NoRedirect(),
        )
        self.csrf = ""
        _status, body, _headers = self.send(
            "POST", "/auth/dev-login", form={"email": email, "name": name}
        )
        self.csrf = body["csrf"]

    def send(
        self,
        method: str,
        path: str,
        body: Any = None,
        *,
        form: Optional[dict[str, str]] = None,
        ok: tuple[int, ...] = (200, 201, 204, 302, 303),
    ) -> tuple[int, Any, Any]:
        """One request; its status, body (JSON where it is) and headers."""
        headers = {"Origin": self.url, "Accept": "application/json", "X-PCS-CSRF": self.csrf}
        data: Optional[bytes] = None
        if form is not None:
            data = urllib.parse.urlencode(form).encode()
        elif body is not None:
            data = json.dumps(body).encode()
            headers["Content-Type"] = "application/json"
        asked = urllib.request.Request(self.url + path, data, headers, method=method)
        try:
            with self._http.open(asked, timeout=FALLBACK_TIMEOUT_SECS) as answer:
                status, raw, got = answer.status, answer.read(), answer.headers
        except urllib.error.HTTPError as refused:
            status, raw, got = refused.code, refused.read(), refused.headers
        text = raw.decode("utf-8", "replace")
        try:
            parsed = json.loads(text) if text else None
        except ValueError:
            parsed = text
        assert status in ok, (method, path, status, parsed)
        return status, parsed, got

    def api(self, method: str, path: str, body: Any = None) -> Any:
        return self.send(method, "/api/v1" + path, body)[1]

    def allow(self, authorize_url: str) -> str:
        """Say yes on the page a gateway's connect opened; where it sends the browser."""
        asked = urllib.parse.urlsplit(authorize_url)
        _status, page, _headers = self.send("GET", f"{asked.path}?{asked.query}")
        fields = dict(re.findall(r'<input type="hidden" name="([^"]+)" value="([^"]*)">', page))
        sent = {**{k: v.replace("&amp;", "&") for k, v in fields.items()}, "decision": "allow"}
        _status, _page, headers = self.send("POST", "/connect/approve", form=sent)
        return str(headers["Location"])


class Rig:
    def __init__(self, folder: Path, url: str) -> None:
        self.folder = folder
        self.url = url
        self.env = {k: v for k, v in os.environ.items() if k not in _NOT_OURS}
        self.env |= {"PYTHONUNBUFFERED": "1", "NO_PROXY": "127.0.0.1,localhost"}
        self.env[_MARK] = str(folder)
        # It keeps its conversations, as the real one does, for a chat that comes back.
        keeps = Path(str(fake_acp_backend_resume.__file__))
        self.env |= fake_kas_engine_env(folder / "engine", keeps)
        # What the runner's machine holds, so nothing reads the home of who runs this.
        self.env["HOME"] = str(folder / "home")
        (folder / "home").mkdir()
        self._started: list[subprocess.Popen[bytes]] = []
        self._sandboxes = ""

    def start(self, name: str, argv: list[str], env: Optional[dict[str, str]] = None) -> Any:
        """A process of the rig, its output in ``<name>.log``."""
        with (self.folder / f"{name}.log").open("ab") as log:
            proc = subprocess.Popen(
                argv,
                stdin=subprocess.DEVNULL,
                stdout=log,
                stderr=log,
                cwd=self.folder,
                env={**self.env, **(env or {})},
                start_new_session=True,
            )
        self._started.append(proc)
        return proc

    def logs(self) -> str:
        """The end of every process's output, for a failure to show."""
        return "\n".join(
            f"--- {log.name}\n{log.read_text(encoding='utf-8', errors='replace')[-3000:]}"
            for log in sorted(self.folder.rglob("*.log"))
        )

    def person(self, email: str, name: str = "") -> Person:
        return Person(self.url, email, name)

    @property
    def admin(self) -> Person:
        return self.person(ADMIN, "Boss")

    def pool(self, name: str, **settings: Any) -> dict[str, Any]:
        """A pool everyone on the server may use."""
        made = self.admin.api("POST", "/admin/pools", {"name": name, "settings": settings})
        return dict(made["pool"])

    def runner(self, pool: dict[str, Any], name: str) -> Any:
        """A runner of its own machine in ``pool``, online when this returns."""
        admin = self.admin
        token = admin.api("POST", f"/admin/pools/{pool['id']}/tokens", {"kind": "enroll"})
        proc = self.start(
            name,
            [
                *_CLI,
                *("runner", "--server", self.url, "--name", name, "--capacity", "4"),
                *("--engine", "none", "--unisolated-leases"),
                *("--state-dir", str(self.folder / name)),
            ],
            {"KIROCREW_SERVER_ENROLLMENT_TOKEN": token["secret"]},
        )

        def online() -> bool:
            assert proc.poll() is None, self.logs()
            listed = admin.api("GET", "/admin/runners")["runners"]
            return any(r["name"] == name and r["online"] for r in listed)

        wait_until(online)
        return proc

    def cloud(self, pool: dict[str, Any]) -> None:
        """Have ``pool`` start its runners in the stand-in's sandboxes."""
        ready = self.folder / "sandboxes.ready"
        proc = self.start(
            "sandboxes",
            [
                *(sys.executable, str(Path(stand_in.__file__))),
                *("--dir", str(self.folder / "sandboxes"), "--ready", str(ready)),
            ],
        )

        def up() -> bool:
            assert proc.poll() is None, self.logs()
            return ready.exists()

        wait_until(up)
        self._sandboxes = ready.read_text(encoding="utf-8")
        domain = "sandboxes.localhost:" + self._sandboxes.rpartition(":")[2]
        self.admin.api(
            "PUT",
            f"/admin/pools/{pool['id']}/cloud",
            {
                "provider": "e2b",
                "template": "kirocrew",
                "api_url": f"http://api.{domain}",
                "sandbox_domain": domain,
                "connect_to": "127.0.0.1",
                "api_key": stand_in.API_KEY,
                "suspend_days": 1,
                "enabled": True,
            },
        )

    def sandboxes(self) -> list[dict[str, Any]]:
        """Each sandbox the stand-in made, with every state it has been in."""
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        address = f"http://{self._sandboxes}/stand-in/sandboxes"
        with opener.open(address, timeout=FALLBACK_TIMEOUT_SECS) as answer:
            return list(json.load(answer))

    def close(self) -> None:
        """End everything the rig started, what its runners started included.

        Killed, not asked: a runner told to stop first waits for its chats to finish.
        """
        for pid in stand_in.marked_pids(_MARK, str(self.folder)):
            with contextlib.suppress(ProcessLookupError):
                os.kill(pid, signal.SIGKILL)
        for proc in self._started:
            proc.wait(timeout=FALLBACK_TIMEOUT_SECS)


def _free_port() -> int:
    """A port nothing holds now: the server's public address has to name it beforehand."""
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


@contextlib.contextmanager
def kirocrew_server_rig(folder: Path) -> Iterator[Rig]:
    """A running server under ``folder``, and what the test adds to it."""
    folder.mkdir(parents=True, exist_ok=True)
    port = _free_port()
    rig = Rig(folder, f"http://127.0.0.1:{port}")
    home = str(folder / "server")
    made = subprocess.run(
        [
            *_CLI,
            *("init", "--home", home, "--dev", "--port", str(port)),
            *("--public-url", rig.url, "--admin", ADMIN),
        ],
        env=rig.env,
        cwd=folder,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=FALLBACK_TIMEOUT_SECS,
        check=False,
    )
    assert made.returncode == 0, made.stderr
    try:
        server = rig.start("server", [*_CLI, "serve", "--home", home])

        def answers() -> bool:
            assert server.poll() is None, rig.logs()
            with socket.socket() as probe:
                return probe.connect_ex(("127.0.0.1", port)) == 0

        wait_until(answers)
        yield rig
    finally:
        rig.close()
