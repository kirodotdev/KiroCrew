"""Which hook trigger events may fire a script hook: ``capabilities.script_hooks`` ``events``.

A policy names the events in the row's inner ``events`` ruleset (RFC
``rfc-crew-lts-edition``, appendix row "Hook trigger events"), e.g.
``{"capabilities": {"script_hooks": {"enabled": true, "scopes": {"events":
{"mode": "allow", "allow": ["PreToolUse"]}}}}}``. Event names are the
``hooks.HOOK_EVENT_*`` values; the identifier matcher is case-insensitive, so
kiro-cli's ``preToolUse`` reads as ``PreToolUse``.

Each place a hook fires asks :func:`event_refusal` right after the capability
check (``hook_runtime.governance_gate._script_hooks_capability_denied``), which
already decides whether hooks run at all and, in an LTS build, that only
the policy can turn them on. A list the policy does not name permits every event,
so with no policy nothing changes.
"""

from __future__ import annotations

import logging
from collections import Counter
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from typing import TypedDict

logger = logging.getLogger(__name__)

#: The agent and app a hook fire is judged as, beside its session key: ``("", "")``
#: (the default) judges it by the session key alone.
_GOVERNED_AS: ContextVar[tuple[str, str]] = ContextVar("hook_governed_as", default=("", ""))


@contextmanager
def governed_as(agent: str, app: str) -> Iterator[None]:
    """Judge the hooks fired inside this block as *agent* of *app*, not the session alone.

    A workflow step runs an agent, maybe for an app, whose bound profile the session
    key does not resolve; every check below then asks with both. The value follows
    the fire into the threads its checks run on (they run in a copy of the context).
    """
    token = _GOVERNED_AS.set((agent, app))
    try:
        yield
    finally:
        _GOVERNED_AS.reset(token)


def regovern(agent: str, app: str) -> None:
    """Judge the rest of the enclosing :func:`governed_as` block as *agent* of *app*.

    For a mid-turn agent switch: the fires after it, in the same task, are the new
    agent's. The block's own exit still restores what was there before it.
    """
    _GOVERNED_AS.set((agent, app))


class GovernedIdentity(TypedDict, total=False):
    agent: str
    app: str


def governed_identity() -> GovernedIdentity:
    """The ``agent``/``app`` keywords of the current fire's checks, empty ones left out."""
    agent, app = _GOVERNED_AS.get()
    out = GovernedIdentity()
    if agent:
        out["agent"] = agent
    if app:
        out["app"] = app
    return out


#: The governed row whose inner ``events`` ruleset names the permitted events.
SCRIPT_HOOKS_SCOPE = "capabilities.script_hooks"


class PolicyRefusal(str):
    """A refusal reason that keeps the ``rule`` and ``layer`` of the decision behind it.

    A ``str`` because every caller reads a refusal as text: truthiness is the
    answer, and the text is what is logged and shown. The hook's audit row reads
    the two fields off it, so the row says which rule and layer refused.

    ``bind`` is the type of the binding that selected the refusing profile
    (``surface``, ``app`` or ``task``), or ``""`` when no bound profile was active.
    """

    rule: str
    layer: str
    bind: str

    # Defaults, as ``copy`` and ``pickle`` rebuild a ``str`` subclass from its text
    # alone (the SEL deep-copies an event carrying a refusal to hash it).
    def __new__(cls, reason: str, decision: object = None, bind: str = "") -> "PolicyRefusal":
        self = super().__new__(cls, reason)
        self.rule = str(getattr(decision, "rule", "") or "")
        self.layer = str(getattr(decision, "layer", "") or "")
        self.bind = bind
        return self


def event_refusal(session_key: str, event: str) -> "str | None":
    """Why the policy refuses a script hook on *event*; ``None`` when it permits.

    Asked on *session_key*, as the capability check is. An empty *event* is not
    asked. An evaluation error refuses in an LTS build and permits in an
    ``oss`` one, matching the capability check. Blocking: call off the event loop.
    """
    if not event:
        return None
    from kiro_crew.edition_locks import locked_off
    from kiro_crew.platform.context import PlatformCompositionError

    lts = locked_off()
    try:
        from kiro_crew.platform.governance_profiles import governance_permits

        decision = governance_permits(
            SCRIPT_HOOKS_SCOPE,
            f"events:{event}",
            session_key=session_key,
            log_warning=False,
            fail_closed=lts,
            **governed_identity(),
        )
    except PlatformCompositionError:
        raise
    except Exception:
        logger.debug("hook event governance unavailable", exc_info=True)
        return "script_hooks governance unavailable (fail-closed)" if lts else None
    if not getattr(decision, "permitted", False):
        return PolicyRefusal(f"hook event {event!r} refused by the security policy", decision)
    return None


def _spec_place(hook: object) -> "tuple[str, int] | None":
    """``(<agent>/<Event>, n)`` for an agent spec's own hook, else ``None``."""
    hook_id = str(getattr(hook, "id", "") or "")
    if getattr(hook, "spec_origin", "") and hook_id.startswith("spec:"):
        # The id is ``spec:<agent>:<Event>:<index>`` (``agent_sdk.spec_hooks._hook``);
        # the agent part may hold ``:``, the event and index never do.
        parts = hook_id[len("spec:") :].rsplit(":", 2)
        if len(parts) == 3:
            agent, event, index = parts
            if agent and event and index.isascii() and index.isdigit():
                return f"{agent}/{event}", int(index) + 1
    return None


def hook_policy_name(hook: object) -> str:
    """The name the ``hooks`` ruleset knows *hook* by.

    An agent spec's own hook (``spec_origin`` set, in memory only) is
    ``<agent>/<Event>/<n>``, where ``n`` is the ``#n`` of the hook's display
    name; a ``~/.kiro/hooks`` file's hook reads ``userfile:<stem>`` as its agent.
    A Hooks-page hook is its name, trimmed. The name only decides whether the
    hook runs: a listed hook still meets the shell deny list and the sandbox, so
    a hook that borrows a listed name can do no more than the turn's own shell.
    """
    place = _spec_place(hook)
    if place is not None:
        return f"{place[0]}/{place[1]}"
    return str(getattr(hook, "name", "") or getattr(hook, "id", "") or "").strip()


#: The key of an object-form hook entry that holds the whole stable name of the hook
#: document it was written for, ``<agent>/<Event>/<name>`` as that document's agent
#: knew it (``mate_spec_policy.object_form_hooks``). A reader honours it only for an
#: entry the Bot-move ledger lists (``mate_restriction_carry.session_hook_names``).
CARRIED_NAME_KEY = "_crewHookName"

#: The fields of a Bot-move ledger row, in :func:`carried_identity`'s order.
CARRIED_ROW_FIELDS = ("name", "event", "command", "matcher")

#: :func:`carried_identity`'s answer.
CarriedIdentity = tuple[str, str, str, str]


def carried_identity(event: str, entry: dict) -> "CarriedIdentity | None":
    """``(name, event, command, matcher)`` that a ledger row records for object-form
    *entry* on *event* and that its reader compares, ``""`` for no ``matcher``;
    ``None`` while its name, command or matcher is not a string."""
    name, command = entry.get(CARRIED_NAME_KEY), entry.get("command")
    matcher = entry.get("matcher", "")
    if isinstance(name, str) and isinstance(command, str) and isinstance(matcher, str):
        return (name, event, command, matcher)
    return None


def hook_stable_name(hook: object) -> str:
    """The other name the ``hooks`` ruleset knows *hook* by, or ``""``.

    An agent spec's hook document with a name of its own (``spec_name``, set in
    memory only by ``agent_sdk.spec_hooks`` through :func:`with_stable_names`) is
    also ``<agent>/<Event>/<name>``, which a reorder of the spec's hooks does not move.
    A carried name (:data:`CARRIED_NAME_KEY`) is that whole name already, which
    holds ``/`` where a document's own name never does.
    """
    place = _spec_place(hook)
    spec_name = str(getattr(hook, "spec_name", "") or "")
    if place is None or not spec_name:
        return ""
    return spec_name if "/" in spec_name else f"{place[0]}/{spec_name}"


def with_stable_names(docs: Sequence[dict]) -> "list[tuple[dict, str]]":
    """Each normalized hook document with the name :func:`hook_stable_name` takes, or ``""``.

    ``""`` for a name that could read as a hook's number, a glob, or more than one
    document: the ``<trigger>-<n>`` the normalizer gives a nameless document, an
    all-digit name, one holding ``/`` or ``\\`` (where ``agent/*/1``, written for
    numbers, would meet it; Windows matching folds the two) or ``*``, ``?`` or
    ``[``, and one that two documents share as the ruleset compares names.
    """
    names: list[str] = []
    for doc in docs:
        name = str(doc.get("name") or "").strip()
        numbered = name.removeprefix(f"{doc.get('trigger')}-").isdigit()
        names.append("" if numbered or set(name) & set("/\\*?[") else name)
    uses = Counter(name.casefold() for name in names)
    return [(doc, name if uses[name.casefold()] == 1 else "") for doc, name in zip(docs, names)]


def _binds(decision: object) -> bool:
    """A refusal the hook's other name cannot lift.

    An explicit deny, or an LTS build's fail-closed answer to an evaluation
    error, the one refusal ruled ``default`` (``governance_permits``).
    """
    if getattr(decision, "permitted", False):
        return False
    return bool(getattr(decision, "explicit_deny", False)) or (
        getattr(decision, "rule", "") == "default"
    )


def hook_refusal(session_key: str, hook: object, command: "str | None" = None) -> "str | None":
    """Why the policy's ``hooks`` list refuses *hook*; ``None`` when it permits.

    Asked as ``hooks:<name>`` (:func:`hook_policy_name`) on *session_key*, after
    :func:`event_refusal`, and, for a hook with a :func:`hook_stable_name`, as
    ``hooks:<that name>`` too. Each name is judged by the policy and the profile
    together. A refusal of either name that :func:`_binds` refuses; short of
    that, a permit of either name admits the hook. A list the policy does not
    name permits every hook. A hook the names admit is then asked as
    ``commands:<its command>``, and a refusal there refuses it
    (:func:`_command_refusal`); *command* is the string the caller will run,
    read once, and defaults to ``hook.command``. Errors follow
    :func:`event_refusal`. Blocking: call off the event loop.
    """
    from kiro_crew.edition_locks import locked_off
    from kiro_crew.platform.context import PlatformCompositionError

    lts = locked_off()

    def ask(item: str, label: str) -> object:
        from kiro_crew.platform.governance_profiles import governance_permits, vet_and_audit

        if item.startswith("commands:"):
            decision = governance_permits(
                SCRIPT_HOOKS_SCOPE,
                item,
                session_key=session_key,
                log_warning=False,
                fail_closed=lts,
                **governed_identity(),
            )
            _audit_command_decision(session_key, hook, label, decision)
            return decision
        return vet_and_audit(
            SCRIPT_HOOKS_SCOPE,
            item,
            session_key=session_key,
            tool_name=f"run_script_hook:{label}",
            log_warning=False,
            fail_closed=lts,
            **governed_identity(),
        )

    try:
        return _name_refusal(hook, ask, command)
    except PlatformCompositionError:
        raise
    except Exception:
        logger.debug("hook name governance unavailable", exc_info=True)
        return "script_hooks governance unavailable (fail-closed)" if lts else None


def hook_refusal_without_audit(session_key: str, hook: object) -> "str | None":
    """What :func:`hook_refusal` answers, without a decision row per name.

    An evaluation error refuses in every edition. Blocking: call off the event loop.
    """

    def ask(item: str, label: str) -> object:
        from kiro_crew.platform.governance_profiles import governance_permits

        return governance_permits(
            SCRIPT_HOOKS_SCOPE,
            item,
            session_key=session_key,
            log_warning=False,
            fail_closed=True,
            **governed_identity(),
        )

    return _name_refusal(hook, ask, None)


def _name_refusal(
    hook: object, ask: Callable[[str, str], object], command: "str | None"
) -> "str | None":
    name = hook_policy_name(hook)
    stable = hook_stable_name(hook)
    decisions = [ask(f"hooks:{asked}", asked) for asked in ((name, stable) if stable else (name,))]
    binding = [d for d in decisions if _binds(d)]
    if binding or not any(getattr(d, "permitted", False) for d in decisions):
        also = f" (also {stable!r})" if stable else ""
        # Who refused: a binding refusal, else the first name's (every name refused).
        return PolicyRefusal(
            f"hook {name!r}{also} is not in the security policy's hooks list",
            (binding or decisions)[0],
        )
    if command is None:
        command = str(getattr(hook, "command", "") or "")
    from kiro_crew.platform.governance_parts.matching import SHELL_BLANKS

    if not command.strip(SHELL_BLANKS):
        # A hook with no command (a skills-only hook, or one made only of the
        # blanks ``/bin/sh`` skips) runs nothing, so the list has nothing to
        # judge. Any other character, a Unicode space included, is a word the
        # shell would run, so that command is judged.
        return None
    return _command_refusal(command, name, ask)


#: Where a policy or profile names the commands a hook may run.
COMMANDS_LIST = f"{SCRIPT_HOOKS_SCOPE}.scopes.commands"


def _audit_command_decision(session_key: str, hook: object, name: str, decision: object) -> None:
    """Record a ``commands`` decision by the hook's name and event, never its command.

    The decision's own item and reason quote the command, which can carry a
    secret, so the row is written here with the hook's name in their place.
    Best-effort, as ``vet_and_audit``'s write is: a failed write never changes
    the answer.
    """
    permitted = bool(getattr(decision, "permitted", False))
    event = str(getattr(hook, "event", "") or "")
    try:
        from kiro_crew.sel import sel

        sel().log_governance_decision(
            session_key=session_key,
            tool_name=f"run_script_hook:{name}",
            scope=SCRIPT_HOOKS_SCOPE,
            item=f"commands:{name}",
            outcome="allowed" if permitted else "denied",
            rule=str(getattr(decision, "rule", "") or ""),
            layer=str(getattr(decision, "layer", "") or ""),
            reason=(
                f"the command of hook {name!r} ({event}) is "
                f"{'' if permitted else 'not '}permitted by {COMMANDS_LIST}"
            ),
        )
    except Exception:  # noqa: BLE001 - an audit write never decides the call
        logger.debug("hook command decision audit failed", exc_info=True)


def _command_refusal(command: str, name: str, ask: Callable[[str, str], object]) -> "str | None":
    """Why the policy's ``commands`` list refuses hook *name*'s *command*; ``None`` when it permits.

    The list names whole command strings, compared exactly (the ``exact``
    matcher), so a command with anything added is another command. It is asked
    after the names and only for a hook they admit: both lists must permit, and
    neither lifts a refusal of the other. A list the policy does not name permits
    every command. The refusal names the list and the hook, never the command,
    which can carry a secret; its audit row does the same (:func:`_audit_command_decision`).
    """
    decision = ask(f"commands:{command}", name)
    if getattr(decision, "permitted", False):
        return None
    return PolicyRefusal(f"hook {name!r} is not in {COMMANDS_LIST}", decision)
