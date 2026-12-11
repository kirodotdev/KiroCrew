"""The Kiro Files credential helper: ``python -m kiro_crew.kiro_files_helper``.

A local Kiro Files client (the ``kiro-files`` CLI and MCP server) runs a
``credential_process``-style helper and reads one JSON object from its stdout:

* ``{"files_session": ..., "expires_at": ...}``: a short-lived Files session the
  gateway minted from Kiro Crew's own Kiro sign-in
  (:mod:`kiro_crew.dashboard.handlers.kiro_files_session`). The Kiro token stays in
  the gateway; only the Files session, which the Files edge alone accepts, comes here.
* ``{}``: anything else. The client then tries its next source exactly as it does
  when no helper is published.

The helper lends Kiro Crew's sign-in only where the client would otherwise find none:
while kiro-cli's own sign-in is not PROVEN absent
(``acp.kas_route.kiro_cli_signed_out``), it prints ``{}`` without asking the gateway,
so a client that signs in through kiro-cli today keeps that identity.

The client finds this helper through the argv the gateway publishes at each start to
``<data home>/kiro-files/credential-helper.json`` (:func:`publish_helper_argv`). That
file holds no credential, and the sandbox seals it read-only
(``sandbox_leaves._CREW_READONLY_LEAVES``): the client runs it outside any sandbox.

The session is printed once and held nowhere else: the helper writes it to no file and
no log. The kiro-cli check reads kiro-cli's sign-in store, and that reader records the
read in the security event log, with no token in it. A failure writes one fixed code
from :data:`_REASONS` to stderr, never the gateway's text, which may quote a URL or a
transport error.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Sequence

logger = logging.getLogger(__name__)

#: The gateway route that mints the session. Strict internal (``server_internal_paths``).
SESSION_PATH = "/api/kiro-files/session"
#: The production Kiro Files api edge, the only one the gateway mints for.
FILES_API = "https://kirokura.kiro.dev"
#: The helper's argv file under the data home, read by the Kiro Files client.
HELPER_FILE_PARTS = ("kiro-files", "credential-helper.json")

#: The route's error codes this helper may echo on stderr. Anything else is ``unavailable``.
_REASONS = frozenset(
    {
        "edge_not_served",
        "files_refused",
        "files_unreachable",
        "forbidden",
        "no_profile",
        "not_signed_in",
        "signin_unavailable",
    }
)
#: Answers that mean "nothing to lend here", which the helper does not report.
_QUIET = frozenset({"not_signed_in", "no_profile", "edge_not_served"})
#: The helper waits this long for the gateway. The route's own budget fits inside it.
_TIMEOUT_SECS = 12
#: The most of the gateway's answer that is read.
_MAX_ANSWER_BYTES = 64 * 1024


def _interpreter() -> str:
    """This install's interpreter, as a console program on Windows.

    A gateway started without a console runs under ``pythonw.exe``, whose stdout goes
    nowhere, so the client would read no answer from it. ``python.exe`` beside it is the
    same install with a console.
    """
    exe = Path(sys.executable)
    if exe.name.lower() == "pythonw.exe":
        console = exe.with_name("python.exe")
        if console.is_file():
            return str(console)
    return str(exe)


def helper_argv(data_home: Path) -> list[str]:
    """The argv a Kiro Files client runs to ask this Kiro Crew for a Files session.

    Built as ``agent_parts.kirocrew_launcher`` builds its own: ``-P`` keeps the client's
    working directory off ``sys.path``, and ``platform_compat.isolated_python_argv`` adds
    ``-s`` where the user site cannot hold this install, so neither can shadow an import.
    """
    from kiro_crew import platform_compat

    return platform_compat.isolated_python_argv(
        "-P",
        "-m",
        "kiro_crew.kiro_files_helper",
        "--data-home",
        str(data_home),
        executable=_interpreter(),
    )


def publish_helper_argv() -> None:
    """Write the helper argv to ``<data home>/kiro-files/credential-helper.json``.

    Owner-only (``0600`` on POSIX, an owner-only DACL on Windows). The file names a
    command, not a credential: running it still needs the gateway's local secret and an
    owner process.

    Each gateway start writes it, so the argv follows the interpreter this start runs
    (an update moves it). Written in place (``rewrite_in_place``), never renamed over:
    a running Linux sandbox bind-mounts the file read-only, and a rename over that
    mount point would detach the seal there. An unchanged file is not written at all.
    """
    from kiro_crew.atomic_write import rewrite_in_place
    from kiro_crew.config.paths import data_home

    home = data_home()
    path = home.joinpath(*HELPER_FILE_PARTS)
    content = json.dumps(helper_argv(home)) + "\n"
    try:
        if path.read_text(encoding="utf-8") == content:
            return
    except OSError:
        pass
    rewrite_in_place(path, content, restrict_to_owner=True)


def _publish_quietly() -> None:
    try:
        publish_helper_argv()
    except Exception as exc:  # noqa: BLE001 - a boot step must not stop the gateway
        logger.warning("kiro files: helper argv not published (%s)", type(exc).__name__)


_PUBLISH_TASKS: set[asyncio.Future[Any]] = set()


async def startup_publish(_app: Any = None) -> None:
    """The gateway's startup hook: start the publish in a worker thread and return.

    Nothing is awaited in front of the listener (``no-new-work-on-gateway-boot-path``).
    A sandbox that starts before the publish lands finds no file to seal and runs
    without that seal, as every sandbox does on a host where the file was never written.
    """
    task = asyncio.ensure_future(asyncio.to_thread(_publish_quietly))
    _PUBLISH_TASKS.add(task)
    task.add_done_callback(_PUBLISH_TASKS.discard)


def _kiro_cli_signed_out() -> bool:
    """kiro-cli's own sign-in is proven absent. A seam for tests."""
    from kiro_crew.acp.kas_route import kiro_cli_signed_out

    return kiro_cli_signed_out(environ=os.environ, home=Path.home())


def _post(path: str, body: dict) -> Any:
    """One POST to the local gateway: the core's port discovery and secret, no retry.

    The core's ``gateway._post`` re-dials a refused gateway with a backoff, which is
    right for a tool call and wrong here: the client waits on this helper for every
    mint, and a gateway that is not running has nothing to lend.
    """
    from kiro_crew.mcp_core_parts import gateway

    secret = gateway._internal_secret()
    if not secret:
        return {}
    base, socket_path = gateway._resolve_api_target()
    request = urllib.request.Request(
        f"{base}{path}",
        data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json", "X-Internal-Secret": secret},
        method="POST",
    )
    try:
        with gateway._api_urlopen(
            request, timeout=_TIMEOUT_SECS, unix_socket_path=socket_path
        ) as resp:
            return json.loads(resp.read(_MAX_ANSWER_BYTES))
    except urllib.error.HTTPError as exc:
        return _error_body(exc)


def _error_body(exc: urllib.error.HTTPError) -> dict:
    """The ``{"error": <code>}`` of a refusal, read to :data:`_MAX_ANSWER_BYTES` at most."""
    try:
        body = json.loads(exc.read(_MAX_ANSWER_BYTES))
    except (OSError, ValueError):
        return {}
    error = body.get("error") if isinstance(body, dict) else None
    return {"error": error} if isinstance(error, str) else {}


def _data_home_arg(argv: Sequence[str]) -> str | None:
    """The ``--data-home <absolute path>`` argument: ``""`` if absent, ``None`` if bad."""
    if not argv:
        return ""
    if len(argv) == 2 and argv[0] == "--data-home" and os.path.isabs(argv[1]):
        return argv[1]
    return None


def main(argv: Sequence[str] = ()) -> int:
    """Print one Files session or ``{}``. Always exits 0 except on bad arguments."""
    home = _data_home_arg(argv)
    if home is None:
        sys.stderr.write("kiro-files credential helper: bad_arguments\n")
        return 2
    if home:
        # The gateway's port and local secret are found under the data home.
        os.environ["KIROCREW_HOME"] = home
    try:
        if not _kiro_cli_signed_out():
            sys.stdout.write("{}")
            return 0
        answer = _post(SESSION_PATH, {"api": os.environ.get("KIRO_FILES_API_URL", "")})
    except Exception:  # noqa: BLE001 - the gateway is down or unreachable
        answer = {}
    if not isinstance(answer, dict):
        answer = {}
    session = answer.get("files_session")
    if isinstance(session, str) and session:
        out: dict[str, Any] = {"files_session": session}
        expires_at = answer.get("expires_at")
        if isinstance(expires_at, int) and not isinstance(expires_at, bool):
            out["expires_at"] = expires_at
        sys.stdout.write(json.dumps(out))
        return 0
    error = answer.get("error")
    if error not in _QUIET:
        reason = error if error in _REASONS else "unavailable"
        sys.stderr.write(f"kiro-files credential helper: {reason}\n")
    sys.stdout.write("{}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
