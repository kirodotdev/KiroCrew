"""The bundled shell-audit hook's deny judgement, kept when it is an allow.

Where Crew fires an agent spec's hooks itself, the bundled ``postToolUse`` audit hook
fires after every shell tool call, and ``run_script_hook`` judges its command through
the deny gate first, as it judges every hook's. That command is the shipped text
(``config/defaults.json``, or on Windows one of the two forms the spec build writes,
see ``shell_audit_record``): a ``sh`` script whose ``$(...)``, ``if``/``else`` and
``python3 -c`` body every always-on floor walks, about 30 ms of CPU on each fire for
the same answer.

:func:`vet_bundled_audit_command` keeps that answer when it is an allow, under a SHA-256
digest of every input the judgement reads, so a kept entry is 32 bytes whatever the
deny list holds:

* the command, and the effective deny list as it is given: its patterns, which of them
  are shipped-only (``EffectiveDenied.shipped``) and whether the list records that at
  all, because an operator's own copy of a shipped pattern gets no shipped-only
  narrowing;
* the companion overlay's patterns (``PolicyAuthority.effective_patterns``), read once
  per call; the key holds that read and the judgement applies it;
* the governance generation, which moves on every context install and is unique to
  each scoped context;
* the home the floors expand ``~`` to (``os.path.expanduser``, which reads
  ``USERPROFILE`` on Windows), ``KIROCREW_HOME`` and the platform flag.

Only an allow whose judgement wrote no audit row is kept (``deny_audit_rows``). A
refusal is judged again on every call and writes its ``deny_event`` each time, and so
is an allow that wrote a ``deny_exception`` or ``push_allowed`` row. The key is read
again after the judgement, and the allow is kept only if the key did not move.

The keep is sound only while judging the shipped text reads nothing outside the key.
``test/test_bundled_audit_vet.py`` traces the judgement of each shipped form, with every
shipped rule on, and fails on a second overlay read, a call of the clock, file,
directory, socket and password-database functions it lists, of a host, ssh-config,
tunnel-port or scratch-binding reader or an audit emitter, and on an environment
read outside ``os.path.expanduser("~")``. Any other command is judged on every call.
"""

from __future__ import annotations

import hashlib
import os
import sys
import threading
from collections import OrderedDict
from typing import Any

from kiro_crew import platform_compat
from kiro_crew.platform.context import governance_generation
from kiro_crew.platform.security_authority import PolicyAuthority
from kiro_crew.shell_audit_log import previous_windows_audit_hook_command
from kiro_crew.shell_audit_record import _bundled_audit_entries

from .deny_audit_rows import noting_rows

#: Keys of the kept allows, least recently used first, each a 32-byte digest, so no kept
#: entry holds any of the deny list. The shipped text has one form per platform (two on
#: Windows), and a key moves only when the deny list, the overlay, the context or the home
#: does, so only a few are live at once.
_KEPT_ALLOWS: "OrderedDict[bytes, None]" = OrderedDict()
_KEPT_ALLOWS_MAX = 16
_KEPT_ALLOWS_LOCK = threading.Lock()


class _OverlaySnapshot:
    """The overlay as one read gave it, so the judgement applies the patterns the key holds."""

    def __init__(self, patterns: "tuple[str, ...]") -> None:
        self._patterns = patterns

    def extra_deny_patterns(self) -> "tuple[str, ...]":
        return self._patterns


def _shipped_forms() -> frozenset[str]:
    """The commands a hook marked ``bundled_audit`` can carry on this platform."""
    forms = {entry["command"] for _key, _index, entry in _bundled_audit_entries()}
    if platform_compat.IS_WINDOWS:
        forms.add(previous_windows_audit_hook_command(sys.executable))
    return frozenset(forms)


def _key(overlay: "tuple[str, ...]", command: str, denied: "list[str]") -> bytes:
    """A SHA-256 digest of every input :meth:`PolicyAuthority.is_denied` reads when it
    judges the shipped text. ``ascii()`` of the tuple delimits and escapes each value."""
    # ``None`` for a plain list, which records no provenance and so narrows nothing.
    shipped = getattr(denied, "shipped", None)
    inputs = (
        command,
        tuple(denied),
        None if shipped is None else tuple(sorted(shipped)),
        overlay,
        governance_generation(),
        os.path.expanduser("~"),
        os.environ.get("KIROCREW_HOME"),
        platform_compat.IS_WINDOWS,
    )
    return hashlib.sha256(ascii(inputs).encode("ascii")).digest()


def vet_bundled_audit_command(authority: Any, command: str, denied: "list[str]") -> "str | None":
    """``authority.is_denied(command, denied_regexes=denied)``, kept when it is an allow.

    Kept only for a shipped form of the bundled audit command judged by a
    :class:`PolicyAuthority`, whose ``is_denied`` is final (``assert_security_floor``),
    and only when the judgement wrote no audit row. Blocking CPU work: run it off the
    event loop.
    """
    if not isinstance(authority, PolicyAuthority) or command not in _shipped_forms():
        return authority.is_denied(command, denied_regexes=denied)
    overlay = authority.effective_patterns()
    key = _key(overlay, command, denied)
    with _KEPT_ALLOWS_LOCK:
        if key in _KEPT_ALLOWS:
            _KEPT_ALLOWS.move_to_end(key)
            return None
    # shortcut: fires that reach a new key before its first judgement ends each judge it
    # (at most the hook pool's 8 workers, once per key), as every fire would with no keep;
    # join them on one judgement if keys start to change often.
    snapshot_authority = PolicyAuthority(_OverlaySnapshot(overlay))
    with noting_rows() as rows:
        reason = snapshot_authority.is_denied(command, denied_regexes=denied)
    if reason is None and not rows and _key(overlay, command, denied) == key:
        with _KEPT_ALLOWS_LOCK:
            _KEPT_ALLOWS[key] = None
            while len(_KEPT_ALLOWS) > _KEPT_ALLOWS_MAX:
                _KEPT_ALLOWS.popitem(last=False)
    return reason
