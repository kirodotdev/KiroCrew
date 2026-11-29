"""The ``credential_process`` helper a session's AWS SDK runs, and the config that names it.

The helper is a small script with no import of this package: the SDK starts it on
every ``aws`` command, so it must start fast and must run under whatever the
session's shell is confined by. It reads the spawn's bearer from the
environment, asks the gateway's hand-out listener for a profile (the one
:data:`PROFILE_ENV` names, else the default setup), and prints the answer in the ``credential_process`` format. A refusal
goes to stderr and a non-zero exit; nothing is cached anywhere.

It lives in a directory of its own (:data:`HELPER_LEAF`) that every sandbox
mounts read-only: a session must be able to run it and must never be able to
replace it. The config that names it holds no secret and sits in the session's
own scratch folder.
"""

from __future__ import annotations

import os
import secrets
import shlex
import stat
import sys
import tempfile
from contextlib import suppress
from pathlib import Path

from kiro_crew import platform_compat
from kiro_crew.aws_vend import BEARER_ENV

#: The data-home leaf that holds the helper. Spelled as a literal in the sandbox
#: seal lists (``sandbox_precreate``, ``sandbox_leaves``, ``security.paths_lists``).
HELPER_LEAF = "aws-handout"
HELPER_NAME = "credential_helper.py"
#: The session's config file, inside its scratch folder.
CONFIG_DIR_NAME = "aws-handout"
CONFIG_NAME = "config"
#: The variable a command sets to ask for a named profile through the config's
#: default section. It names a profile; it is not a credential.
PROFILE_ENV = "KIROCREW_AWS_HANDOUT_PROFILE"

_HELPER_SOURCE = '''\
"""Kiro Crew AWS hand-out helper (a credential_process). Written by the gateway."""
import json
import os
import socket
import sys

BEARER_ENV = {bearer_env!r}
PROFILE_ENV = {profile_env!r}
LIMIT = 65536


def main(argv):
    options = dict(zip(argv[0::2], argv[1::2]))
    path = options.pop("--socket", "")
    profile = os.environ.get(PROFILE_ENV, "")
    if not path or options or len(argv) % 2:
        sys.stderr.write("kirocrew aws hand-out: unexpected arguments\\n")
        return 2
    bearer = os.environ.get(BEARER_ENV, "")
    if not bearer:
        sys.stderr.write(
            "kirocrew aws hand-out: this shell has no hand-out from Kiro Crew. "
            "Call the aws_access tool, then run the command it gives you.\\n"
        )
        return 1
    try:
        conn = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        conn.settimeout(150)
        conn.connect(path)
        request = json.dumps({{"bearer": bearer, "profile": profile}})
        conn.sendall(request.encode("utf-8") + b"\\n")
        chunks = []
        size = 0
        while size <= LIMIT:
            chunk = conn.recv(8192)
            if not chunk:
                break
            chunks.append(chunk)
            size += len(chunk)
        conn.close()
        answer = json.loads(b"".join(chunks).decode("utf-8"))
    except (OSError, ValueError):
        sys.stderr.write(
            "kirocrew aws hand-out: the Kiro Crew gateway did not answer. "
            "No credentials were handed out.\\n"
        )
        return 1
    granted = answer.get("credentials") if isinstance(answer, dict) else None
    if isinstance(answer, dict) and answer.get("ok") is True and isinstance(granted, dict):
        sys.stdout.write(json.dumps(granted))
        return 0
    reason = answer.get("error") if isinstance(answer, dict) else ""
    sys.stderr.write("kirocrew aws hand-out: " + str(reason or "refused") + "\\n")
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
'''


def helper_dir() -> Path:
    """The helper's directory under the data home (not created here)."""
    from kiro_crew.config.loader import config_dir

    return Path(os.path.abspath(str(config_dir()))) / HELPER_LEAF


def helper_path() -> str:
    """Where the helper is (or will be) on this data home."""
    return str(helper_dir() / HELPER_NAME)


def helper_source() -> str:
    return _HELPER_SOURCE.format(bearer_env=BEARER_ENV, profile_env=PROFILE_ENV)


def ensure_helper() -> str:
    """Write the helper if it is missing or stale, and return its path. Blocking.

    The directory must be a real directory of this user: a link there could aim
    the write, and the later exec, at a place an agent chose. Raises ``OSError``
    when it is not; the caller then wires nothing.
    """
    folder = helper_dir()
    os.makedirs(folder, mode=0o700, exist_ok=True)
    info = os.lstat(folder)
    if not stat.S_ISDIR(info.st_mode) or os.path.islink(folder):
        raise OSError(f"{folder} is not a real directory")
    target = folder / HELPER_NAME
    wanted = helper_source().encode("utf-8")
    try:
        if not os.path.islink(target) and target.read_bytes() == wanted:
            return str(target)
    except OSError:
        pass
    fd, tmp = tempfile.mkstemp(dir=folder, prefix=f".helper_{os.getpid()}_", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(wanted)
        os.chmod(tmp, 0o500)
        os.replace(tmp, target)  # rename-ok: POSIX only; nothing is wired on Windows
    except OSError:
        with suppress(OSError):
            os.remove(tmp)
        raise
    return str(target)


def config_text(helper: str, socket_path: str) -> str | None:
    """The session's AWS config: one section, whose ``credential_process`` is the helper.

    ``None`` when a path cannot be quoted for that line.
    """
    parts = [sys.executable, "-I", "-S", helper, "--socket", socket_path]
    if any(any(ch in part for ch in '"\r\n') for part in parts):
        return None
    return "[default]\ncredential_process = " + " ".join(f'"{part}"' for part in parts) + "\n"


def write_config(path: str, helper: str, socket_path: str) -> bool:
    """Write the session's config file (owner-only). ``False`` when it cannot be written.

    Written once, at spawn, before the child exists, and never again: the folder
    is one the session can write, so the gateway does not come back to it. The
    folder is opened without following a link and must be this user's own
    directory, and the file is created and renamed inside that open folder, so a
    link planted there by an earlier process of the session is replaced, never
    followed.
    """
    text = config_text(helper, socket_path)
    if text is None:
        return False
    folder, name = os.path.split(path)
    try:
        with suppress(FileExistsError):
            os.mkdir(folder, 0o700)
        dir_fd = os.open(folder, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except OSError:
        return False
    tmp = f".config_{secrets.token_hex(8)}.tmp"
    try:
        if os.fstat(dir_fd).st_uid != platform_compat.effective_uid():
            return False
        fd = os.open(
            tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=dir_fd
        )
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
        os.replace(tmp, name, src_dir_fd=dir_fd, dst_dir_fd=dir_fd)
    except OSError:
        with suppress(OSError):
            os.unlink(tmp, dir_fd=dir_fd)
        return False
    finally:
        os.close(dir_fd)
    return True


def command_prefix(config_path: str, profile: str, region: str = "") -> str:
    """What an agent puts in front of an ``aws`` command to use the hand-out.

    Both pointer variables, because an SDK reads the shared credentials file
    before a config file's ``credential_process``, and an outside sandbox may
    point either one at a folder of its own. Both profile selectors use ``default``
    so inherited bindings cannot hide the config's one section. A named profile
    travels in :data:`PROFILE_ENV`, which the helper reads, so the config never
    has to be rewritten for it.
    """
    quoted = shlex.quote(config_path)
    prefix = (
        f"AWS_CONFIG_FILE={quoted} AWS_SHARED_CREDENTIALS_FILE={quoted} "
        "AWS_PROFILE=default AWS_DEFAULT_PROFILE=default"
    )
    if region:
        prefix += f" AWS_DEFAULT_REGION={shlex.quote(region)}"
    if profile:
        prefix += f" {PROFILE_ENV}={shlex.quote(profile)}"
    return prefix
