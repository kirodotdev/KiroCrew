"""The Kiro Files credential helper: ``python -m kiro_crew.kiro_files_helper [--data-home <path>]``.

A Kiro Files client on this machine (the ``kiro-files`` CLI or MCP server) runs it, credential_process
style, with ``KIRO_FILES_API_URL`` set to the api edge it wants a session for, and reads one JSON object
from stdout:

* ``{"files_session": ..., "expires_at": ...}``: a short-lived Files session the gateway minted from Kiro
  Crew's own Kiro sign-in (``dashboard/handlers/kiro_files_session.py``). The Kiro bearer stays in the
  gateway.
* ``{}``: Kiro Crew has no Kiro sign-in, or does not mint for that edge. The client asks its next source.

Anything else (gateway down, the Files edge refused) exits 1 with a fixed, token-free reason on stderr.
The session is printed once and held nowhere else.

:func:`publish` writes ``<data home>/kiro-files/credential-helper.json`` (owner-only), naming this
helper's argv, so a client Kiro Crew did not start can find it. No credential is in that file.
"""

from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path
from typing import Sequence

#: The gateway route the helper asks (``dashboard/handlers/kiro_files_session.py``).
SESSION_PATH = "/api/kiro-files/session"

#: Route answers that mean "Kiro Crew lends nothing here", so the client asks its next source.
FALL_THROUGH = frozenset({"not_signed_in", "no_profile", "stage_not_served"})
_TIMEOUT_SECS = 12
#: The only error text echoed on stderr: one of the route's own fixed codes.
_CODE = re.compile(r"[a-z_]{1,40}")

#: Where the helper's argv is published, under the data home (the client reads it only when it is a
#: regular file of this user that no one else can write).
PUBLISHED_PARTS = ("kiro-files", "credential-helper.json")


def _post(path: str, body: dict) -> dict:
    """The core's own loopback POST (internal secret, port discovery). A seam for tests."""
    from kiro_crew.mcp_core_parts.gateway import _post as gateway_post

    return gateway_post(path, body, timeout=_TIMEOUT_SECS, session_key="")


def _data_home(argv: Sequence[str]) -> str | None:
    """The ``--data-home <absolute path>`` the argv names: ``""`` if absent, ``None`` if bad."""
    if not argv:
        return ""
    if len(argv) == 2 and argv[0] == "--data-home" and os.path.isabs(argv[1]):
        return argv[1]
    return None


def main(argv: Sequence[str] = ()) -> int:
    home = _data_home(argv)
    if home is None:
        sys.stderr.write("kiro-files credential helper: bad_arguments\n")
        return 1
    if home:
        # The gateway's port and internal secret are found under the data home.
        os.environ["KIROCREW_HOME"] = home
    answer = _post(SESSION_PATH, {"api": os.environ.get("KIRO_FILES_API_URL", "")})
    if not isinstance(answer, dict):
        answer = {}
    session = answer.get("files_session")
    if isinstance(session, str) and session:
        sys.stdout.write(json.dumps({"files_session": session, "expires_at": answer.get("expires_at")}))
        return 0
    error = answer.get("error")
    if error in FALL_THROUGH:
        sys.stdout.write("{}")
        return 0
    # A fixed code, never the gateway's text: that may quote a URL or a transport error.
    reason = error if isinstance(error, str) and _CODE.fullmatch(error) else "unavailable"
    sys.stderr.write(f"kiro-files credential helper: {reason}\n")
    return 1


def published_path(home: Path) -> Path:
    return home.joinpath(*PUBLISHED_PARTS)


def publish(home: Path) -> None:
    """Write ``{"argv": [...]}`` naming this helper for *home*, mode 0600. POSIX only: the client reads the
    file only after an owner and mode check, which it has only there. Never raises.

    The ``kiro-files`` leaf is sealed read-only in the sandbox (``sandbox_leaves``), so only this gateway
    writes it; the write still goes through a unique temp file and refuses a linked parent."""
    if os.name != "posix":
        return
    from kiro_crew.atomic_write import atomic_write

    path = published_path(home)
    text = json.dumps({"argv": [sys.executable, "-m", "kiro_crew.kiro_files_helper", "--data-home", str(home)]})
    try:
        if not path.is_symlink() and path.is_file() and path.read_text(encoding="utf-8") == text:
            return
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        atomic_write(path, text, restrict_to_owner=True)
    except OSError:
        return


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
