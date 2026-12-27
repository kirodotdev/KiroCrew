"""``kirocrew kas login --api-key-stdin | --api-key-receive | --api-key-sealed``.

Three ways to sign Kiro Crew's own engine in with a Kiro API key from a terminal, each
ending in the save the Settings form makes (``dashboard/handlers/kas_api_key_save.py``):

- ``--api-key-stdin`` reads the key, one line, from standard input. On a terminal it
  reads without echo, and refuses when the terminal cannot hide input; off one it
  refuses an empty read. For a person or a script on a headless host.
- ``--api-key-receive`` and ``--api-key-sealed`` are the host's half of the cloud
  launcher's hand-over (``cloud/api_key_handoff.py``), which runs them over
  ``ssm send-command``, whose parameters and output AWS keeps. ``--api-key-receive``
  makes a key pair, keeps the private half in ``<data home>/run/`` (0600, owner only on
  Windows too), one file per hand-over, and prints
  only the public half. ``--api-key-sealed`` reads the sealed key, one line, from
  standard input, finds the private half that opens it, deletes it (refusing when it
  cannot), opens the key with it and saves it. When
  the bundle also carries the key saved for pods, it saves that key and the pod
  sign-in mode as this host's ``POST /api/pods/sign-in`` would
  (``cloud/pod_key_seam.py``). A bundle may carry the pod key alone (an empty engine
  key): then only the pod sign-in is saved, and the engine's own sign-in is left as it is.

The key is never printed, echoed, logged or passed as an argument. Operator-facing like
the other ``kas`` sign-in verbs: not an MCP tool, because a sign-in moves a credential.
"""

from __future__ import annotations

import argparse
import contextlib
import getpass
import os
import secrets
import sys
import time
import warnings
from pathlib import Path

from kiro_crew.atomic_write import rename_with_retry

#: The line ``--api-key-sealed`` and ``--api-key-stdin`` print once the key is saved and a
#: new chat's engine signs in with it.
SAVED_LINE = "Signed in to Kiro Crew with a Kiro API key."
#: Printed instead of :data:`SAVED_LINE` when the engine signs in another way
#: (``agent_sdk.engine_sign_in``), with what that is.
SAVED_NOT_USED_LINE = "Saved the Kiro API key; the engine still signs in with {what}."
_SIGN_IN_WORDS = {
    "machine": "this machine's own token",
    "workload": "the workload identity",
    "login": "the stored sign-in",
    "none": "nothing yet",
}
#: Printed after :data:`SAVED_LINE`; the launcher reads this, not the sentence.
SAVED_SENTINEL = "__KIROCREW_API_KEY_SAVED__"
#: Printed after :data:`SAVED_NOT_USED_LINE` instead of :data:`SAVED_SENTINEL`: the key
#: is saved, but the engine does not sign in with it.
SAVED_NOT_USED_SENTINEL = "__KIROCREW_API_KEY_SAVED_NOT_USED__"
#: Printed after :data:`SAVED_SENTINEL` once a pod key that came along is saved too.
POD_KEY_SAVED_SENTINEL = "__KIROCREW_POD_KEY_SAVED__"
#: The receive key's file name under ``<data home>/run/`` in a build that kept one.
RECEIVE_KEY_LEAF = "kas-api-key-receive.key"
#: Each hand-over's own receive key (``kas-api-key-receive-<id>.key``), and the one above.
_RECEIVE_KEY_GLOB = "kas-api-key-receive*.key"
#: How long a receive key nobody used is kept: far past both commands' own waits.
_RECEIVE_KEY_KEEP_SECS = 3600
#: The longest line read from standard input: a key, or a sealed bundle, with room.
_MAX_LINE = 32768


def add_api_key_flags(login: argparse.ArgumentParser) -> None:
    """Attach the three flags to ``kas login``; they exclude each other."""
    group = login.add_mutually_exclusive_group()
    group.add_argument(
        "--api-key-stdin",
        action="store_true",
        help="Sign in with a Kiro API key read from standard input (one line, never echoed)",
    )
    group.add_argument(
        "--api-key-receive",
        action="store_true",
        help="Make a one-time key pair and print its public half (the cloud launcher's step)",
    )
    group.add_argument(
        "--api-key-sealed",
        action="store_true",
        help="Sign in with a sealed Kiro API key read from standard input (the launcher's step)",
    )


def receive_key_path() -> Path:
    from kiro_crew.config.loader import config_dir

    return config_dir() / "run" / RECEIVE_KEY_LEAF


def pending_receive_keys() -> list[Path]:
    """The receive keys hand-overs made here and have not used yet."""
    return sorted(receive_key_path().parent.glob(_RECEIVE_KEY_GLOB))


def _read_line() -> str:
    line = sys.stdin.readline(_MAX_LINE)
    return line.strip()


def _save(key: str) -> int:
    from kiro_crew.dashboard.handlers.kas_api_key_save import save_key

    result = save_key(key)
    if not result.ok:
        print(f"❌ {result.message} ({result.code})", file=sys.stderr)
        return 2 if result.code == "invalid_key" else 1
    from kiro_crew.agent_sdk.engine_sign_in import API_KEY, engine_sign_in

    kind = engine_sign_in(warn=False).kind
    if kind == API_KEY:
        print(SAVED_LINE, flush=True)
        print(SAVED_SENTINEL, flush=True)
    else:
        print(SAVED_NOT_USED_LINE.format(what=_SIGN_IN_WORDS.get(kind, kind)), flush=True)
        print(SAVED_NOT_USED_SENTINEL, flush=True)
    return 0


def _from_stdin() -> int:
    stdin = sys.stdin
    if stdin is None:
        print("❌ no standard input to read the key from", file=sys.stderr)
        return 2
    if stdin.isatty():
        # ``getpass`` reads with echo, after a warning, where it cannot turn echo off.
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("error", getpass.GetPassWarning)
                key = getpass.getpass("Kiro API key: ").strip()
        except getpass.GetPassWarning:
            print(
                "❌ this terminal cannot hide input; pipe the key on standard input instead. "
                "Nothing was saved.",
                file=sys.stderr,
            )
            return 2
    else:
        key = _read_line()
    if not key:
        print("❌ no key on standard input; nothing was saved", file=sys.stderr)
        return 2
    return _save(key)


def _receive() -> int:
    from kiro_crew.atomic_write import atomic_write
    from kiro_crew.cloud.api_key_seal import RECEIVE_PREFIX, new_receiver

    private, public = new_receiver()
    for stale in pending_receive_keys():
        with contextlib.suppress(OSError):
            if time.time() - stale.stat().st_mtime > _RECEIVE_KEY_KEEP_SECS:
                os.unlink(stale)
    # A file per hand-over, so one that overlaps another never replaces its key.
    path = receive_key_path().with_name(f"kas-api-key-receive-{secrets.token_hex(8)}.key")
    try:
        atomic_write(path, private, mode=0o600, restrict_to_owner=True, fsync=True)
    except OSError as exc:
        print(f"❌ could not keep the receive key ({type(exc).__name__})", file=sys.stderr)
        return 1
    print(f"{RECEIVE_PREFIX}{public}", flush=True)
    return 0


def _take_receive_key(payload: str) -> bytes:
    """The private half of the pending receive key that opens *payload*, deleted first.

    ``b""`` when this host holds none. Renaming the file claims it, so two commands with
    one payload save it once. Raises ``SealError`` when keys are pending but none opens
    *payload*, and ``OSError`` when the claimed key cannot be deleted.
    """
    from kiro_crew.cloud.api_key_seal import SealError, open_sealed

    pending = pending_receive_keys()
    for path in pending:
        try:
            data = path.read_bytes()
            open_sealed(payload, data)
        except (OSError, SealError):
            continue
        claimed = path.with_name(f"{path.name}.{secrets.token_hex(8)}.taken")
        try:
            rename_with_retry(path, claimed)
        except FileNotFoundError:
            return b""  # another command with this payload took it first
        os.unlink(claimed)
        return data
    if pending:
        raise SealError(
            "the sealed key does not open with this host's receive key; start the hand-over again"
        )
    return b""


def _sealed() -> int:
    from kiro_crew.cloud.api_key_seal import SealError, open_sealed, unbundle

    payload = _read_line()
    if not payload:
        print("❌ no sealed key on standard input; nothing was saved", file=sys.stderr)
        return 2
    try:
        private = _take_receive_key(payload)
    except SealError as exc:
        print(f"❌ {exc}. Nothing was saved.", file=sys.stderr)
        return 1
    except OSError as exc:
        print(
            f"❌ could not delete the receive key ({type(exc).__name__}). Nothing was saved.",
            file=sys.stderr,
        )
        return 1
    if not private:
        print(
            "❌ this host holds no receive key; run `kirocrew kas login --api-key-receive` "
            "first. Nothing was saved.",
            file=sys.stderr,
        )
        return 1
    try:
        key, pod_key, pod_mode = unbundle(open_sealed(payload, private))
    except SealError as exc:
        print(f"❌ {exc}. Nothing was saved.", file=sys.stderr)
        return 1
    if not key and pod_key:
        # A bundle for pods alone: the engine's own sign-in stays as it is.
        return _save_pod_key(pod_key, pod_mode, alone=True)
    if not key:
        print("❌ the sealed bundle carries no key. Nothing was saved.", file=sys.stderr)
        return 1
    saved = _save(key)
    if saved != 0 or not pod_key:
        return saved
    return _save_pod_key(pod_key, pod_mode)


def _save_pod_key(pod_key: str, pod_mode: str, *, alone: bool = False) -> int:
    """Save the pod key that came along. With the engine key saved first the exit is 0
    either way; a bundle for pods *alone* exits 1 when the pod key was not saved."""
    from kiro_crew.cloud.pod_key_seam import save_pod_key_here

    code, message = save_pod_key_here(pod_key, pod_mode)
    if code:
        print(f"⚠ the key for pods was not saved: {message} ({code})", file=sys.stderr)
        return 1 if alone else 0
    print("Saved the key for pods; pods.sign_in is api_key.", flush=True)
    print(POD_KEY_SAVED_SENTINEL, flush=True)
    return 0


def api_key_login(args: argparse.Namespace) -> int | None:
    """Run the flag *args* names, or ``None`` when it names none of them."""
    if getattr(args, "api_key_stdin", False):
        return _from_stdin()
    if getattr(args, "api_key_receive", False):
        return _receive()
    if getattr(args, "api_key_sealed", False):
        return _sealed()
    return None
