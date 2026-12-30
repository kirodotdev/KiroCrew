"""The receive key and the pack of an attached host's ``key_wait``, run by the driver's Python.

One of the host job's files (``host_pod_scripts.JOB_FILES``). The job itself has only the
standard library, so ``host_pod_job_key`` runs this file with the Python of the pod driver
it chose (an installed Kiro Crew's or the bootstrap's own venv), which has
``cryptography``. It imports its siblings ``api_key_seal`` and ``host_pod_job_key`` from
the same folder, and nothing else of Kiro Crew, so any driver version works.

Two steps, each printing one JSON line and never the key, the private half or the pack:

* ``receive DIR``: make a key pair, write the private half to ``DIR/key.private`` (0600,
  never over an existing file) and print ``{"public": <base64url>}``.
* ``open DIR NAME RUN CREW``: read the sealed pack, one line, from standard input; read
  and delete ``DIR/key.private`` before anything else; open the pack; refuse one not bound
  to run *RUN*, pod *NAME* and this receive key (``key_pack_refused``); then write the key
  into the pods' data home *CREW* (``host_pod_job_key.save_key``). Prints ``{"ok": true}``
  or ``{"ok": false, "code"}``.
"""

from __future__ import annotations

import json
import os
import sys

try:  # imported from the package (the gateway's tests)
    from . import api_key_seal as seal
    from . import host_pod_job_key as job_key
except ImportError:  # run on the host: the siblings the script wrote into the same folder
    import api_key_seal as seal  # type: ignore[no-redef]
    import host_pod_job_key as job_key  # type: ignore[no-redef]


def _say(value: dict) -> int:
    sys.stdout.write(json.dumps(value) + "\n")
    sys.stdout.flush()
    return 0 if value.get("ok", True) is True else 1


def receive(folder: str) -> int:
    private, public = seal.new_receiver()
    os.makedirs(folder, exist_ok=True)
    path = os.path.join(folder, job_key.PRIVATE_LEAF)
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(path, flags, 0o600)
    except OSError:
        return _say({"ok": False, "code": job_key.PYTHON_UNUSABLE})
    with os.fdopen(fd, "wb") as fh:
        fh.write(private)
    return _say({"ok": True, "public": public})


def _take(path: str) -> bytes:
    """The private half's bytes, the file deleted first; ``b""`` when there is none, or
    when it cannot be deleted: a private half that stays could open this pack again."""
    try:
        with open(path, "rb") as fh:
            data = fh.read(64)
    except OSError:
        data = b""
    try:
        os.unlink(path)
    except FileNotFoundError:
        pass
    except OSError:
        return b""
    return data


def open_pack(folder: str, name: str, run: str, crew: str) -> int:
    pack = sys.stdin.readline(job_key.MAX_PACK_CHARS + 2).strip()
    private = _take(os.path.join(folder, job_key.PRIVATE_LEAF))
    if not private:
        return _say({"ok": False, "code": job_key.NOT_WAITING})
    try:
        public = seal.public_of(private)
        key, mode = seal.open_pod_pack(
            seal.open_sealed(pack, private), run=run, pod=name, public=public
        )
    except seal.SealError:
        return _say({"ok": False, "code": job_key.PACK_REFUSED})
    if mode != job_key.MODE_API_KEY:
        return _say({"ok": False, "code": job_key.PACK_REFUSED})
    code = job_key.save_key(crew, key)
    return _say({"ok": False, "code": code} if code else {"ok": True})


def main(argv: list) -> int:
    if argv[:1] == ["receive"] and len(argv) == 2:
        return receive(argv[1])
    if argv[:1] == ["open"] and len(argv) == 5:
        return open_pack(argv[1], argv[2], argv[3], argv[4])
    return _say({"ok": False, "code": "invalid_argument"})


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
