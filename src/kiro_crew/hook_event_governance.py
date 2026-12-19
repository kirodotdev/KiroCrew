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

Every one of these checks takes the agent the hook belongs to (:func:`hook_agent`)
and its spec's origin, so a profile bound to that agent (``{"type": "task", "id":
"<agent>"}``) that names ``capabilities.script_hooks`` has a say (:func:`deciding_agents`).
"""

from __future__ import annotations

import logging
from collections import Counter
from collections.abc import Callable, Sequence
from typing import TypeVar

logger = logging.getLogger(__name__)

_T = TypeVar("_T")

#: The governed row whose inner ``events`` ruleset names the permitted events.
SCRIPT_HOOKS_SCOPE = "capabilities.script_hooks"


class PolicyRefusal(str):
    """A refusal reason that keeps the ``rule`` and ``layer`` of the decision behind it.

    A ``str`` because every caller reads a refusal as text: truthiness is the
    answer, and the text is what is logged and shown. The hook's audit row reads
    the two fields off it, so the row says which rule and layer refused.
    """

    rule: str
    layer: str

    # A default, as ``copy`` and ``pickle`` rebuild a ``str`` subclass from its text
    # alone (the SEL deep-copies an event carrying a refusal to hash it).
    def __new__(cls, reason: str, decision: object = None) -> "PolicyRefusal":
        self = super().__new__(cls, reason)
        self.rule = str(getattr(decision, "rule", "") or "")
        self.layer = str(getattr(decision, "layer", "") or "")
        return self


class HookDecision:
    """Runs every check of one hook decision against one profile snapshot.

    A hook is judged by several checks (the capability gate, its event, its names
    and command), often in separate worker hops. Each :meth:`ask` reads the pin the
    first one took, so a profile reload between two checks cannot make them answer
    from different states. A store that was unloaded at the first ask stays
    unloaded for the whole decision, which denies.
    """

    def __init__(self) -> None:
        self._pin: object = None

    def ask(self, check: "Callable[..., _T]", /, *args: object, **kwargs: object) -> "_T":
        """``check(*args, **kwargs)`` under the decision's pin. Blocking."""
        from kiro_crew.platform.governance_profiles import pinned_profile_snapshot, profile_pin

        if self._pin is None:
            try:
                self._pin = profile_pin()
            except Exception:  # noqa: BLE001 - the check answers a store error itself
                logger.debug("hook decision could not pin the profile store", exc_info=True)
                return check(*args, **kwargs)
        with pinned_profile_snapshot(self._pin):  # type: ignore[arg-type]
            return check(*args, **kwargs)


#: The spec origin whose hooks a ``task`` profile may widen past the surface's.
WIDENING_ORIGIN = "user"


def user_specs_sealed() -> bool:
    """Whether agents on this host run under Kiro Crew's own sandbox, which seals the
    kiro agents tree read-only against them (``sandbox_seals``).

    ``_user_dir_origin`` labels a spec ``user`` by its folder and links alone and
    trusts that seal to keep agents from writing it. Windows has no backend, an
    ``agent.sandbox`` of ``off`` (after the governance clamp) defers to kiro-cli's
    own sandbox or to none, and a host with no backend runs agents unconfined: in
    each an agent can rewrite a ``user`` spec, so none of them counts. Any error
    reads as unsealed.
    """
    from kiro_crew import platform_compat, sandbox

    if platform_compat.IS_WINDOWS:
        return False
    try:
        mode = sandbox.effective_sandbox_mode(sandbox.configured_sandbox_mode())
        return mode != "off" and sandbox.detect_backend(mode) != "none"
    except Exception:  # noqa: BLE001 - an unproven seal widens nothing
        logger.debug("could not tell whether the kiro agents tree is sealed", exc_info=True)
        return False


def deciding_agents(agent: str, spec_origin: str = "") -> "tuple[str, ...]":
    """The agents a ``capabilities.script_hooks`` check asks with; any refusal refuses.

    ``("",)`` (the surface alone) unless *agent*'s ``task`` profile names the row:
    one that leaves it out says nothing about hooks, so the surface profile, or the
    deny-all an unattended surface gets without one, still decides. A ``user``
    spec's hook is then asked of that profile in place of the surface's,
    ``(agent,)``, as the agent's tool calls are, but only while
    :func:`user_specs_sealed` holds: the spec and the profile both sit where only
    the owner writes. A hook of any other origin, a ``project`` spec's included,
    or a ``user`` spec's on a host where agents could write it, is asked of the
    surface and then of the profile alone, ``("", agent)``, so a spec an agent or
    a repository could write cannot inherit a widening the owner gave the agent's
    name.
    """
    if not agent:
        return ("",)
    from kiro_crew.platform.governance_profiles import resolve_task_bound_profile

    profile = resolve_task_bound_profile(agent)
    if profile is None or profile.get(SCRIPT_HOOKS_SCOPE) is None:
        return ("",)
    if spec_origin == WIDENING_ORIGIN and user_specs_sealed():
        return (agent,)
    return ("", agent)


def event_refusal(
    session_key: str, event: str, agent: str = "", spec_origin: str = ""
) -> "str | None":
    """Why the policy refuses a script hook on *event*; ``None`` when it permits.

    Asked on *session_key* with each of :func:`deciding_agents`, as the capability
    check is. An empty *event* is not
    asked. An evaluation error refuses in an LTS build and permits in an
    ``oss`` one, matching the capability check. Blocking: call off the event loop.
    """
    from kiro_crew.edition_locks import locked_off
    from kiro_crew.platform.context import PlatformCompositionError

    lts = locked_off()
    try:
        return _event_refusal(session_key, event, agent, spec_origin, fail_closed=lts)
    except PlatformCompositionError:
        raise
    except Exception:
        logger.debug("hook event governance unavailable", exc_info=True)
        return "script_hooks governance unavailable (fail-closed)" if lts else None


def _event_refusal(
    session_key: str, event: str, agent: str, spec_origin: str, *, fail_closed: bool
) -> "str | None":
    if not event:
        return None
    from kiro_crew.platform.governance_profiles import (
        governance_permits,
        pinned_profile_snapshot,
    )

    with pinned_profile_snapshot():
        for asked in deciding_agents(agent, spec_origin):
            decision = governance_permits(
                SCRIPT_HOOKS_SCOPE,
                f"events:{event}",
                session_key=session_key,
                agent=asked,
                log_warning=False,
                fail_closed=fail_closed,
            )
            if not getattr(decision, "permitted", False):
                return PolicyRefusal(
                    f"hook event {event!r} refused by the security policy", decision
                )
    return None


def _spec_parts(hook: object) -> "tuple[str, str, int] | None":
    """``(agent, Event, n)`` for a hook converted from a spec or hook file, else ``None``."""
    hook_id = str(getattr(hook, "id", "") or "")
    if getattr(hook, "spec_origin", "") and hook_id.startswith("spec:"):
        # The id is ``spec:<agent>:<Event>:<index>`` (``agent_sdk.spec_hooks._hook``);
        # the agent part may hold ``:``, the event and index never do.
        parts = hook_id[len("spec:") :].rsplit(":", 2)
        if len(parts) == 3:
            agent, event, index = parts
            if agent and event and index.isascii() and index.isdigit():
                return agent, event, int(index) + 1
    return None


def _spec_place(hook: object) -> "tuple[str, int] | None":
    """``(<agent>/<Event>, n)`` for an agent spec's own hook, else ``None``."""
    parts = _spec_parts(hook)
    return None if parts is None else (f"{parts[0]}/{parts[1]}", parts[2])


#: A hook file's hook carries another origin: its ``userfile:``/``projectfile:`` "agent" is no agent.
_AGENT_SPEC_ORIGINS = frozenset({"user", "project"})


def hook_agent(hook: object) -> str:
    """The agent whose spec supplied *hook*, or ``""`` for a hook no agent owns.

    Read from the hook's id only when its in-memory ``spec_origin`` says a spec
    supplied it, so a ``hooks.json`` entry whose id copies the spec shape names no
    agent. A sub-agent's hook names the sub-agent, whichever session it is judged on.
    """
    if getattr(hook, "spec_origin", "") not in _AGENT_SPEC_ORIGINS:
        return ""
    parts = _spec_parts(hook)
    return parts[0] if parts is not None else ""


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


def hook_stable_name(hook: object) -> str:
    """The other name the ``hooks`` ruleset knows *hook* by, or ``""``.

    An agent spec's hook document with a name of its own (``spec_name``, set in
    memory only by ``agent_sdk.spec_hooks`` through :func:`with_stable_names`) is
    also ``<agent>/<Event>/<name>``, which a reorder of the spec's hooks does not move.
    """
    place = _spec_place(hook)
    spec_name = str(getattr(hook, "spec_name", "") or "")
    return f"{place[0]}/{spec_name}" if place is not None and spec_name else ""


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


def hook_refusal(
    session_key: str, hook: object, command: "str | None" = None, agent: str = ""
) -> "str | None":
    """Why the policy's ``hooks`` list refuses *hook*; ``None`` when it permits.

    Asked as ``hooks:<name>`` (:func:`hook_policy_name`) on *session_key* and *agent*, after
    :func:`event_refusal`, and, for a hook with a :func:`hook_stable_name`, as
    ``hooks:<that name>`` too. Each name is judged by the policy and the profile
    together. A refusal of either name that :func:`_binds` refuses; short of
    that, a permit of either name admits the hook. A list the policy does not
    name permits every hook. A hook the names admit is then asked as
    ``commands:<its command>``, and a refusal there refuses it
    (:func:`_command_refusal`); *command* is the string the caller will run,
    read once, and defaults to ``hook.command``. Errors follow
    :func:`event_refusal`; so is *agent*, with the hook's own ``spec_origin``
    (:func:`deciding_agents`). Blocking: call off the event loop.
    """
    from kiro_crew.edition_locks import locked_off
    from kiro_crew.platform.context import PlatformCompositionError

    lts = locked_off()

    def ask_as(asked: str) -> Callable[[str, str], object]:
        def ask(item: str, label: str) -> object:
            from kiro_crew.platform.governance_profiles import governance_permits, vet_and_audit

            if item.startswith("commands:"):
                decision = governance_permits(
                    SCRIPT_HOOKS_SCOPE,
                    item,
                    session_key=session_key,
                    agent=asked,
                    log_warning=False,
                    fail_closed=lts,
                )
                _audit_command_decision(session_key, hook, label, decision, asked)
                return decision
            return vet_and_audit(
                SCRIPT_HOOKS_SCOPE,
                item,
                session_key=session_key,
                tool_name=f"run_script_hook:{label}",
                agent=asked,
                log_warning=False,
                fail_closed=lts,
            )

        return ask

    try:
        return _refusal_by_each(hook, agent, ask_as, command)
    except PlatformCompositionError:
        raise
    except Exception:
        logger.debug("hook name governance unavailable", exc_info=True)
        return "script_hooks governance unavailable (fail-closed)" if lts else None


def hook_refusal_without_audit(session_key: str, hook: object, agent: str = "") -> "str | None":
    """What :func:`event_refusal` and then :func:`hook_refusal` answer, without a
    decision row per name.

    The event is the hook's own, so two hooks that differ only in their agent's
    events list do not read as the same permission. An evaluation error refuses
    in every edition. The event and the names are asked from one profile snapshot.
    Blocking: call off the event loop.
    """
    return HookDecision().ask(_unaudited_refusal, session_key, hook, agent)


def _unaudited_refusal(session_key: str, hook: object, agent: str) -> "str | None":
    from kiro_crew.platform.context import PlatformCompositionError

    try:
        refusal = _event_refusal(
            session_key,
            str(getattr(hook, "event", "") or ""),
            agent,
            str(getattr(hook, "spec_origin", "") or ""),
            fail_closed=True,
        )
    except PlatformCompositionError:
        raise
    except Exception:  # noqa: BLE001 - an unanswered event check refuses here
        return "script_hooks governance unavailable (fail-closed)"
    if refusal:
        return refusal

    def ask_as(asked: str) -> Callable[[str, str], object]:
        def ask(item: str, label: str) -> object:
            from kiro_crew.platform.governance_profiles import governance_permits

            return governance_permits(
                SCRIPT_HOOKS_SCOPE,
                item,
                session_key=session_key,
                agent=asked,
                log_warning=False,
                fail_closed=True,
            )

        return ask

    return _refusal_by_each(hook, agent, ask_as, None)


def _refusal_by_each(
    hook: object,
    agent: str,
    ask_as: Callable[[str], Callable[[str, str], object]],
    command: "str | None",
) -> "str | None":
    """The first of :func:`deciding_agents`' answers that refuses *hook*, else ``None``.

    The agents are picked and asked from one profile snapshot.
    """
    from kiro_crew.platform.governance_profiles import pinned_profile_snapshot

    if command is None:
        command = str(getattr(hook, "command", "") or "")
    with pinned_profile_snapshot():
        for asked in deciding_agents(agent, str(getattr(hook, "spec_origin", "") or "")):
            refusal = _name_refusal(hook, ask_as(asked), command)
            if refusal:
                return refusal
    return None


def _name_refusal(hook: object, ask: Callable[[str, str], object], command: str) -> "str | None":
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


def _audit_command_decision(
    session_key: str, hook: object, name: str, decision: object, agent: str = ""
) -> None:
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
            agent=agent or "kirocrew",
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
