"""The deny gate's allows, kept so the same command under the same rules is judged once.

One command text reaches :func:`~.deny_gate.is_denied` again and again: a tool call asks in
more than one place, a hook's own command line is the same text on every fire, and an agent
repeats ``git status`` all day. :func:`remembering_allows` answers a repeat from memory.

**What is kept.** Only an allow, and only when its judgement noted nothing
(``deny_audit_rows``): it wrote no audit row, asked nothing but the command and the rules,
and no reader of it gave up for a reason other than the text. A refusal is judged every
time, so its reason, its diagnostic and its ``deny_event`` row are always a judgement's own.
So is an allow that wrote a ``deny_exception`` or ``push_allowed`` row, and an allow of a
muted caller (``would_deny``), whose judgement cannot tell whether it would have written one.
A call that names no rule list is judged every time too: no gate makes one, and what it
stands for includes the pins in force, which are read from disk.

**The key** holds everything such an allow depends on, compared by value and taken again on
every call:

* the command, as the SHA-256 digest of its exact text, so no command text stays here;
* the rules: the patterns in order and which of them are shipped (``EffectiveDenied``; a
  plain list records nothing, which is a state of its own), and the glob patterns. The
  built-in, edition, governance and personal rules all reach the gate in these two lists;
* every other argument of the gate by name, the gate's own value for one the caller leaves
  out; one that is added later joins by itself;
* the home that ``~`` stands for, and whether this is Windows.

The gate judges text: the working directory, the clock and the files a command names decide
nothing, and a reader that does ask the machine notes it. ``test_deny_gate_memory.py``
traces the judgement of each kept allow and fails on any read that is not in the key.

**Who writes the rules, and how a change is seen.** The Settings page in this process, the
command line in another one, an administrator's policy file and a person's editor. Nothing
here has to detect any of them: the caller resolves the list for each call, and this module
compares the list it is given. Changed rules are another key, so a new rule acts on the next
call and a kept allow of the old rules is not asked for.

**Limits.** :data:`MAX_RULE_SETS` sets of conditions with :data:`MAX_ALLOWS` digests each,
least recently used out first, under one lock. An entry is a 32-byte digest (about 200 bytes
with its place in the table), so a full memory is about 3 MB whatever the commands hold. A
set also keeps the pattern list it was made from alive until it is dropped.
"""

from __future__ import annotations

import functools
import hashlib
import inspect
import os
import threading
from collections import OrderedDict
from collections.abc import Callable, Hashable
from contextvars import ContextVar
from typing import Any

from kiro_crew import platform_compat

from .call_views import _CALL_VIEWS
from .deny_audit_rows import noting_rows

#: Sets of conditions kept at once. One is live per rule list and shell a caller judges for.
MAX_RULE_SETS = 16
#: Kept allows per set of conditions.
MAX_ALLOWS = 1024

#: Conditions -> the digests of the commands allowed under them, both oldest first.
_KEPT: "OrderedDict[Hashable, OrderedDict[bytes, None]]" = OrderedDict()
_KEPT_LOCK = threading.Lock()


def _conditions(
    left_out: "dict[str, Any]", args: "tuple[Any, ...]", kwargs: "dict[str, Any]"
) -> "Hashable | None":
    """Everything but the command that decides an allow; ``None`` for a call to judge each time.

    *left_out* is what the gate takes for an argument the caller does not name.
    """
    if len(args) > 1 or (args and "extra_patterns" in kwargs):
        return None  # the gate itself refuses such a call
    named = {**left_out, **dict(zip(("extra_patterns",), args)), **kwargs}
    denied, globs = named.pop("denied_regexes", None), named.pop("extra_patterns", None) or ()
    named.pop("reason_notes", None)  # words of a refusal, and no refusal is kept
    if not isinstance(denied, (list, tuple)) or not isinstance(globs, (list, tuple)):
        return None  # no list, or an iterator, which can be read only once, by the gate
    rules = (tuple(denied), getattr(denied, "shipped", None), tuple(globs))
    home = os.path.expanduser("~")
    key = (rules, tuple(sorted(named.items())), home, platform_compat.IS_WINDOWS)
    try:
        hash(key)
    except TypeError:
        return None
    return key


def _is_kept(conditions: Hashable, command: bytes) -> bool:
    with _KEPT_LOCK:
        allows = _KEPT.get(conditions)
        if allows is None or command not in allows:
            return False
        _KEPT.move_to_end(conditions)
        allows.move_to_end(command)
        return True


def _keep(conditions: Hashable, command: bytes) -> None:
    with _KEPT_LOCK:
        allows = _KEPT.setdefault(conditions, OrderedDict())
        _KEPT.move_to_end(conditions)
        allows[command] = None
        allows.move_to_end(command)
        while len(allows) > MAX_ALLOWS:
            allows.popitem(last=False)
        while len(_KEPT) > MAX_RULE_SETS:
            _KEPT.popitem(last=False)


def remembering_allows(
    gate: "Callable[..., str | None]", muted: "ContextVar[bool]"
) -> "Callable[[Callable[..., str | None]], Callable[..., str | None]]":
    """Answer a repeated allow of *gate* from memory (module docstring).

    *muted* is the gate's own flag for a judgement that writes no audit row. Only the
    outermost judgement asks or keeps: a nested one reads under what the outer one set.
    """
    _command, *others = inspect.signature(gate).parameters.values()
    left_out = {argument.name: argument.default for argument in others}

    def mark(judge: "Callable[..., str | None]") -> "Callable[..., str | None]":
        @functools.wraps(judge)
        def ask(tool_name: str, *args: Any, **kwargs: Any) -> "str | None":
            conditions = None
            if _CALL_VIEWS.get() is None and type(tool_name) is str:
                conditions = _conditions(left_out, args, kwargs)
            if conditions is None:
                return judge(tool_name, *args, **kwargs)
            command = hashlib.sha256(tool_name.encode("utf-8", "surrogatepass")).digest()
            if _is_kept(conditions, command):
                return None
            with noting_rows() as notes:
                refusal = judge(tool_name, *args, **kwargs)
            if refusal is None and not notes and not muted.get():
                # Taken again: a list edited while it was judged answers for neither state.
                if _conditions(left_out, args, kwargs) == conditions:
                    _keep(conditions, command)
            return refusal

        return ask

    return mark
