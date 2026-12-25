"""Write the bundled shell-audit hook's record from the gateway, with no process.

Where Crew fires an agent spec's hooks itself (KAS and the other backends in
``ACP_BACKENDS_CREW_FIRES_SPEC_HOOKS``), the bundled ``postToolUse`` hook from
``config/defaults.json`` runs after every shell tool call. Run as a hook, that
one append costs a sandbox plan build in the gateway and a sandboxed ``sh`` plus
``python3``: with twenty or more agents at once it was the largest single user of
the gateway's interpreter, and every other agent's step queued behind it. This
module writes the same record in the gateway instead.

Only the shipped hook takes this path, and it is known by where it sits, not by
its text: :func:`bundled_audit_hook_ids` names a spec hook only when it is the
bundled entry at the bundled entry's own event and position in the spec, which is
where the spec build always places it (bundled hooks first, a user's
``kiro_hooks`` after them). The same command copied into a Hooks-page hook, a
user's ``kiro_hooks`` or any later position runs as a sandboxed hook, as before.

:func:`append_shell_audit_record` writes what the hook's command writes: the UTC
stamp, `` BASH: ``, the hook-event payload with every CR and LF removed, and a
newline, in one append write to ``${KIROCREW_HOME:-$HOME/.kiro/crew}/audit.log``
as the hook's environment spells it, created ``0600``. It runs outside any
sandbox, so the final name must be a regular file: a symlink planted there is
refused (``O_NOFOLLOW``) rather than followed out of the data home, and so is a
file with a second hard link. A person who points ``audit.log`` elsewhere with a
symlink gets a warned failed hook run here instead of a record; kiro-cli, which runs
the command itself, still follows it.
"""

from __future__ import annotations

import errno
import functools
import json
import os
import posixpath
import stat
import sys
import time
from collections.abc import Mapping
from pathlib import Path

from kiro_crew import platform_compat
from kiro_crew.owner_only_files import open_append_only_fd
from kiro_crew.shell_audit_log import (
    _POSIX_AUDIT_HOOK_PREFIX,
    SHELL_AUDIT_LOG_NAME,
    platform_spec_hooks,
    previous_windows_audit_hook_command,
)

_APPEND_FLAGS = (
    os.O_WRONLY
    | os.O_APPEND
    | os.O_CREAT
    | getattr(os, "O_BINARY", 0)
    | getattr(os, "O_CLOEXEC", 0)
    | getattr(os, "O_NOFOLLOW", 0)
    # A FIFO at the name would block the open until a reader came; refuse it instead.
    | getattr(os, "O_NONBLOCK", 0)
)


@functools.lru_cache(maxsize=1)
def _bundled_audit_entries() -> tuple[tuple[str, int, dict], ...]:
    """``(event key, index, entry)`` of each bundled audit hook, in the spec build's form.

    Read from the package's own ``config/defaults.json`` and passed through the same
    two steps the spec build applies (:func:`platform_spec_hooks` over the kiro-cli
    event keys), so the entry compares equal to what a built spec holds.
    """
    # circular import: kiro_crew.agent imports shell_audit_log, and its owners load
    # after it; resolved at call time, through the facade every src caller uses.
    from kiro_crew.agent import _kiro_hooks_only

    path = Path(__file__).resolve().parent / "config" / "defaults.json"
    try:
        hooks = json.loads(path.read_text(encoding="utf-8")).get("hooks")
    except (OSError, ValueError, AttributeError):
        return ()
    if not isinstance(hooks, dict):
        return ()
    shipped = _kiro_hooks_only(hooks)
    built = platform_spec_hooks(shipped)
    out: list[tuple[str, int, dict]] = []
    for key, entries in shipped.items():
        if not isinstance(entries, list):
            continue
        for index, entry in enumerate(entries):
            command = entry.get("command") if isinstance(entry, dict) else None
            if isinstance(command, str) and command.startswith(_POSIX_AUDIT_HOOK_PREFIX):
                out.append((key, index, built[key][index]))
    return tuple(out)


def bundled_audit_hook_ids(
    agent_id: str, spec_hooks: object, event_names: Mapping[str, str]
) -> frozenset[str]:
    """Ids of the spec hooks that are the bundled audit hook in its own slot.

    *spec_hooks* is a spec's ``hooks`` field and *event_names* maps its object-form
    keys to hook event names, as ``agent_sdk.spec_hooks`` builds the ids
    (``spec:<agent>:<event>:<index>``). A slot counts only when the spec's entry
    there equals the bundled entry, or on Windows the entry the previous version
    built (:func:`previous_windows_audit_hook_command`, held until the spec's next
    rebuild); the array form carries no bundled hook.
    """
    if not isinstance(spec_hooks, dict):
        return frozenset()
    ids = set()
    for key, index, entry in _bundled_audit_entries():
        entries = spec_hooks.get(key)
        event = event_names.get(key)
        forms = [entry]
        if platform_compat.IS_WINDOWS:
            forms.append({**entry, "command": previous_windows_audit_hook_command(sys.executable)})
        if event and isinstance(entries, list) and len(entries) > index and entries[index] in forms:
            ids.add(f"spec:{agent_id}:{event}:{index}")
    return frozenset(ids)


def shell_audit_record(payload: bytes, now: float | None = None) -> bytes:
    """The line the bundled hook appends for *payload*, stamped at *now* (UTC)."""
    stamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now))
    return stamp.encode() + b" BASH: " + payload.replace(b"\r", b"").replace(b"\n", b"") + b"\n"


def shell_audit_record_path(env: Mapping[str, str]) -> str:
    """The file the hook's command names, under the hook's environment *env*."""
    home = env.get("KIROCREW_HOME")
    if platform_compat.IS_WINDOWS:
        # The Windows form resolves the home as ``os.path.expanduser('~')`` does.
        home = home or os.path.join(os.path.expanduser("~"), ".kiro", "crew")
        return os.path.join(home, SHELL_AUDIT_LOG_NAME)
    # ``${KIROCREW_HOME:-$HOME/.kiro/crew}``: an empty value falls back as an unset one,
    # and an empty HOME leaves ``/.kiro/crew``, as the shell's expansion does. A trailing
    # slash the shell would double names the same file.
    home = home or posixpath.join(env.get("HOME") or "/", ".kiro", "crew")
    return posixpath.join(home, SHELL_AUDIT_LOG_NAME)


def append_shell_audit_record(env: Mapping[str, str], payload: bytes) -> None:
    """Append the bundled hook's record for *payload* to the file *env* names.

    Raises ``OSError`` when the file cannot be opened or written, or when the name
    is not a regular file. Blocking filesystem work: run it off the event loop.
    """
    path = shell_audit_record_path(env)
    # Windows: append-only access, so the hook processes appending at the same
    # time never write over this record, nor this one over theirs.
    fd = open_append_only_fd(path)
    if fd is None:
        fd = os.open(path, _APPEND_FLAGS, 0o600)
    try:
        st = os.fstat(fd)
        # A second hard link could name a file outside the data home; rotation
        # renames the file, so the live log always has exactly one.
        if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:
            raise OSError(errno.EINVAL, "audit.log is not a regular file with one link")
        os.write(fd, shell_audit_record(payload))
    finally:
        os.close(fd)
