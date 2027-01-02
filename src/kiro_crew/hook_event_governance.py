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

Each check takes the hook's own agent (:func:`hook_agent`) and spec origin, so that
agent's ``task`` profile can have a say (:func:`deciding_agents`). A fire inside
:func:`governed_as` (a workflow step's) is also asked as the step's agent, its app and
the session that launched it, and any of those refusals refuses too
(:func:`governed_asks`).
"""

from __future__ import annotations

import logging
import threading
from collections import Counter
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from contextvars import ContextVar, copy_context
from typing import TypedDict, TypeVar

logger = logging.getLogger(__name__)

_T = TypeVar("_T")

#: The agent and app a hook fire is also judged as, beside its own agent: ``("", "")``
#: (the default) adds nothing, so the fire is judged as on main.
_GOVERNED_AS: ContextVar[tuple[str, str]] = ContextVar("hook_governed_as", default=("", ""))
#: The session that launched the step (its workflow run's origin), ``""`` for none: a
#: step's own worker key names no surface of its own (``sel._infer_source``).
_GOVERNED_FROM: ContextVar[str] = ContextVar("hook_governed_from", default="")


@contextmanager
def governed_as(agent: str, app: str, origin: str = "") -> Iterator[None]:
    """Also judge the hooks fired inside this block as *agent* of *app*, launched from
    the session *origin*.

    A workflow step runs an agent, maybe for an app, whose bound profile the session
    key does not resolve, and its worker key names no surface. Every check below still
    asks :func:`deciding_agents` first (the surface, or for a sealed user spec's hook
    its agent's task profile alone), then as *agent*, as *app* and as *origin*'s
    surface (:func:`governed_asks`); any refusal refuses, so a step's profiles can only
    narrow what those allow. The values follow the fire into the threads its checks
    run on (a context copy).
    """
    token = _GOVERNED_AS.set((agent, app))
    origin_token = _GOVERNED_FROM.set(origin)
    try:
        yield
    finally:
        _GOVERNED_FROM.reset(origin_token)
        _GOVERNED_AS.reset(token)


def regovern(agent: str, app: str) -> None:
    """Judge the rest of the enclosing :func:`governed_as` block as *agent* of *app*.

    For a mid-turn agent switch: the fires after it, in the same task, are the new
    agent's. The block's own exit still restores what was there before it.
    """
    _GOVERNED_AS.set((agent, app))


def governed_origin() -> str:
    """The session that launched the step whose hook fires now, ``""`` outside one."""
    return _GOVERNED_FROM.get()


class GovernedIdentity(TypedDict, total=False):
    agent: str
    app: str
    session_key: str


def governed_identity() -> GovernedIdentity:
    """The step ``agent``/``app`` the current fire is governed as, empty ones left out."""
    agent, app = _GOVERNED_AS.get()
    out = GovernedIdentity()
    if agent:
        out["agent"] = agent
    if app:
        out["app"] = app
    return out


def governed_asks(
    agents: "tuple[str, ...]", session_key: str = ""
) -> "tuple[GovernedIdentity, ...]":
    """The ``governance_permits`` keywords a check on *session_key* asks with (beside
    ``session_key`` itself, :func:`ask_kwargs`); any refusal refuses.

    Each of *agents* (:func:`deciding_agents`), then, inside :func:`governed_as`, the
    step's agent, its app and the surface of the session that launched it, each on its
    own, but only when that one's own bound profile names the row (:func:`_names_row`),
    and the launching surface only where *agents* asks a surface at all.
    Any other ask would resolve to the surface's profile (or deny an unattended one
    that has none) and so undo a widening :func:`deciding_agents` allowed. These
    extra asks only narrow. Blocking.
    """
    asks = [GovernedIdentity(agent=asked) for asked in agents]
    step_agent, step_app = _GOVERNED_AS.get()
    if step_agent and step_agent not in agents and _names_row("task", step_agent):
        asks.append(GovernedIdentity(agent=step_agent))
    if step_app and _names_row("app", step_app):
        asks.append(GovernedIdentity(app=step_app))
    origin = _GOVERNED_FROM.get()
    # A task profile that alone decides a sealed user spec's hook (``deciding_agents``
    # without the surface) is not overruled by the launching chat's surface either.
    if origin and origin != session_key and "" in agents:
        from kiro_crew.sel import _infer_source

        if _names_row("surface", _infer_source(origin)):
            asks.append(GovernedIdentity(session_key=origin))
    return tuple(asks)


def ask_kwargs(session_key: str, asked: GovernedIdentity) -> GovernedIdentity:
    """``session_key`` and *asked* as one set of ``governance_permits`` keywords."""
    out = GovernedIdentity(session_key=session_key)
    out.update(asked)
    return out


def _names_row(bind_type: str, bind_id: str) -> bool:
    """Whether the profile a *bind_type* bind names for *bind_id* has the
    ``capabilities.script_hooks`` row; an unloaded store answers yes, so the ask
    that follows denies, as :func:`deciding_agents`' lookup does."""
    from kiro_crew.platform.governance_profiles import profile_pin

    snap = profile_pin().snapshot
    if snap is None:
        return True
    name = snap.by_bind.get((bind_type, bind_id))
    profile = snap.by_name.get(name) if name else None
    return profile is not None and profile.get(SCRIPT_HOOKS_SCOPE) is not None


#: The governed row whose inner ``events`` ruleset names the permitted events.
SCRIPT_HOOKS_SCOPE = "capabilities.script_hooks"


class PolicyRefusal(str):
    """A refusal reason that keeps the ``rule`` and ``layer`` of the decision behind it.

    A ``str`` because every caller reads a refusal as text: truthiness is the
    answer, and the text is what is logged and shown. The hook's audit row reads
    the two fields off it, so the row says which rule and layer refused.

    ``bind`` is the type of the binding that selected the refusing profile
    (``surface``, ``app`` or ``task``), or ``""`` when no bound profile was active:
    the one given, else the decision's own (``Decision.bind``). A given *layer*
    likewise stands in for the decision's.
    """

    rule: str
    layer: str
    bind: str

    # Defaults, as ``copy`` and ``pickle`` rebuild a ``str`` subclass from its text
    # alone (the SEL deep-copies an event carrying a refusal to hash it).
    def __new__(
        cls, reason: str, decision: object = None, bind: str = "", layer: str = ""
    ) -> "PolicyRefusal":
        self = super().__new__(cls, reason)
        self.rule = str(getattr(decision, "rule", "") or "")
        self.layer = layer or str(getattr(decision, "layer", "") or "")
        self.bind = bind or str(getattr(decision, "bind", "") or "")
        return self


class HookDecision:
    """Runs every check of one hook decision, across worker hops, against the profile
    pin its first :meth:`ask` took; a store unloaded then stays unloaded, which denies."""

    def __init__(self) -> None:
        self._pin: object = None
        self._seal: list[bool] = []  # read once, by its first check that needs it

    def ask(self, check: "Callable[..., _T]", /, *args: object, **kwargs: object) -> "_T":
        """``check(*args, **kwargs)`` under the decision's pin. Blocking."""
        from kiro_crew.platform.governance_profiles import pinned_profile_snapshot, profile_pin

        if self._pin is None:
            try:
                self._pin = profile_pin()
            except Exception:  # noqa: BLE001 - the check answers a store error itself
                logger.debug("hook decision could not pin the profile store", exc_info=True)
                return self._run(check, args, kwargs)
        with pinned_profile_snapshot(self._pin):  # type: ignore[arg-type]
            return self._run(check, args, kwargs)

    def _run(self, check: "Callable[..., _T]", args: tuple, kwargs: dict) -> "_T":
        return copy_context().run(lambda: (_SEAL.set(self._seal), check(*args, **kwargs))[1])


_SEAL: ContextVar["list[bool] | None"] = ContextVar("hook_decision_seal", default=None)


def _sealed() -> bool:
    """:func:`user_specs_sealed`, read once per :class:`HookDecision`."""
    held = _SEAL.get()
    if held is not None and not held:
        held.append(user_specs_sealed())
    return held[0] if held else user_specs_sealed()


#: The spec origin whose hooks a ``task`` profile may widen past the surface's.
WIDENING_ORIGIN = "user"


def user_specs_sealed() -> bool:
    """Whether Kiro Crew's own sandbox seals the kiro agents tree against agents, which
    ``_user_dir_origin`` trusts, since this process's seal began (``sandbox_wrap.sealed_since``).
    Windows, ``off`` after the clamp, no backend, an unread setting, a tree reached through
    a link (``host_import_ledger.agents_dir_linked``) or an error: unsealed. Which spec file
    supplied a hook, and whether it was saved since, is :func:`hook_origin`'s check.
    """
    from kiro_crew import host_import_ledger, platform_compat, sandbox, sandbox_wrap

    if platform_compat.IS_WINDOWS:
        return False
    try:
        mode = sandbox.effective_sandbox_mode(_configured_sandbox())
        if mode == "off" or sandbox.detect_backend(mode) == "none":
            return False
        if host_import_ledger.agents_dir_linked():
            return False
        return sandbox_wrap.sealed_since() is not None
    except Exception:  # noqa: BLE001 - an unproven seal widens nothing
        logger.debug("could not tell whether the kiro agents tree is sealed", exc_info=True)
        return False


#: Matches :func:`_entry_holds` proved by hashing an entry again, each as (the agents
#: folder's real path, the entry as walked, the digest it matched). A later write moves the
#: entry's ctime and a moved folder resolves elsewhere, so a kept match needs no read, as
#: an entry old when pinned needs none (``agents_dir_revision``). Only a walk reaches it,
#: and no walk runs while ``AGENTS_DIR_MEMO_ENABLED`` is off.
_REHASH_MATCH_MEMO: set[tuple] = set()
_REHASH_MATCH_LOCK = threading.Lock()


def _entry_holds(folder: str, was: tuple, cur: tuple, real: list[str]) -> bool:
    """Whether the walked entry *cur* is still *was*: an entry pinned on its bytes while
    young is hashed again (hardened reader) once it is not, unless that match is kept.
    *real* holds *folder*'s real path, read once per walk by its first such entry."""
    import os

    from kiro_crew import agent_discovery as dr

    if was[:-1] != cur[:-1] or (was[-1] != cur[-1] and cur[-1] != dr._NO_DIGEST):
        return False
    if was[-1] == cur[-1]:
        return True
    if not real:
        real.append(os.path.realpath(folder))
    proven = (real[0], cur[:-1], was[-1])
    if proven in _REHASH_MATCH_MEMO:
        return True
    st = os.stat_result((cur[6], cur[4], cur[5], cur[7], 0, 0, cur[3], 0, 0, 0))  # as walked
    hashed = dr._young_entry_digest(
        os.path.join(folder, was[0]), st, dr._AGENTS_DIR_RACY_MAX_DIGEST_BYTES
    )
    if hashed is None or hashed[0] != was[-1]:
        return False
    if os.path.realpath(folder) == real[0]:  # kept only for the path the hash read through
        with _REHASH_MATCH_LOCK:
            if len(_REHASH_MATCH_MEMO) >= dr._AGENTS_DIR_MEMO_MAX_KEYS:
                _REHASH_MATCH_MEMO.clear()
            _REHASH_MATCH_MEMO.add(proven)
    return True


def _supplier_holds(pin: object, agent: str) -> bool:
    """Whether the spec file named in *pin*, ``(agents_dir_revision, name)`` taken before
    its read, still supplies *agent*'s hooks as read: saved since the seal began and
    unchanged. Another entry changing re-resolves *agent*, which must still read that file."""
    import os

    from kiro_crew import agent_discovery as dr
    from kiro_crew import sandbox_wrap
    from kiro_crew.agent_sdk.spec_hooks import _agent_spec_with_origin
    from kiro_crew.config.paths import kiro_agents_dir

    if not (isinstance(pin, tuple) and len(pin) == 2 and isinstance(pin[1], str)):
        return False
    revision, name = pin
    folder, since = kiro_agents_dir(), sandbox_wrap.sealed_since()
    real: list[str] = []

    def held() -> "tuple | None":
        real.clear()  # each walk reads the folder's real path again
        now = dr.fresh_agents_dir_revision(folder) if isinstance(revision, tuple) else None
        if now is None:
            return None
        was = {e[0]: e for e in revision[0]}.get(name)
        cur = {e[0]: e for e in now[0]}.get(name)
        ok = was is not None and cur is not None and _entry_holds(str(folder), was, cur, real)
        return now if ok else None

    try:
        st = os.lstat(folder / name)
        if since is None or os.path.islink(folder / name) or st.st_ctime <= since:
            return False
        now = held()
        if now is None:
            return False
        names = [e[0] for e in revision[0]]
        if names == [e[0] for e in now[0]] and all(
            _entry_holds(str(folder), w, c, real) for w, c in zip(revision[0], now[0])
        ):
            return True
        read_from: list = []
        _spec, origin = _agent_spec_with_origin(agent, read_from=read_from)
        supplied = [os.path.basename(f) for f in read_from] == [name]
        return origin == WIDENING_ORIGIN and supplied and held() is not None
    except Exception:  # noqa: BLE001 - an unproven supplier widens nothing
        logger.debug("could not tell whether %s still supplies %s", name, agent, exc_info=True)
        return False


def hook_origin(hook: object) -> str:
    """*hook*'s spec origin for :func:`deciding_agents`; ``""``, which only narrows, for a
    ``user`` hook unless the spec file it was read from still supplies it as read
    (``spec_revision``, :func:`_supplier_holds`), and for one copied in from the host
    (``host_import``). Blocking."""
    origin = "" if getattr(hook, "host_import", False) else str(getattr(hook, "spec_origin", ""))
    if origin != WIDENING_ORIGIN:
        return origin
    return origin if _supplier_holds(getattr(hook, "spec_revision", None), hook_agent(hook)) else ""


def _configured_sandbox() -> str:
    """``agent.sandbox`` as written; raises where a load fell back to any default."""
    from kiro_crew.config.loader import KiroCrewConfig

    cfg = KiroCrewConfig.load()
    unread = cfg._base_unreadable or cfg._overlay_unreadable or cfg._config_layer_unread
    if unread or cfg._read_degraded_sections != frozenset():
        raise ValueError("agent.sandbox was not read from the owner's config")
    return str(cfg.agent.sandbox)


def deciding_agents(agent: str, spec_origin: str = "") -> "tuple[str, ...]":
    """The agents a ``capabilities.script_hooks`` check asks with; any refusal refuses.

    ``("",)``, the surface, unless *agent*'s ``task`` profile names the row. Then a ``user``
    spec's hook asks that profile alone while :func:`user_specs_sealed` holds, so it may
    widen (RFC option C); any other hook asks ``("", agent)``, so the profile only narrows.
    """
    if not agent:
        return ("",)
    from kiro_crew.platform.governance_profiles import resolve_task_bound_profile

    profile = resolve_task_bound_profile(agent)
    if profile is None or profile.get(SCRIPT_HOOKS_SCOPE) is None:
        return ("",)
    if spec_origin == WIDENING_ORIGIN and _sealed():
        return (agent,)
    return ("", agent)


def task_decided(hooks: "tuple[object, ...]") -> bool:
    """Whether a ``task`` profile names the row for any of *hooks*' agents. Blocking."""
    return any(deciding_agents(hook_agent(h)) != ("",) for h in hooks)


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
        for asked in governed_asks(deciding_agents(agent, spec_origin), session_key):
            decision = governance_permits(
                SCRIPT_HOOKS_SCOPE,
                f"events:{event}",
                **ask_kwargs(session_key, asked),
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


def hook_refusal(
    session_key: str, hook: object, command: "str | None" = None, agent: str = "", origin=None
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
    (:func:`deciding_agents`); an origin that changes who *origin* (the event check's) asked
    refuses.
    """
    from kiro_crew.edition_locks import locked_off
    from kiro_crew.platform.context import PlatformCompositionError

    lts = locked_off()

    def ask_as(asked: GovernedIdentity) -> Callable[[str, str], object]:
        def ask(item: str, label: str) -> object:
            from kiro_crew.platform.governance_profiles import governance_permits, vet_and_audit

            if item.startswith("commands:"):
                decision = governance_permits(
                    SCRIPT_HOOKS_SCOPE,
                    item,
                    log_warning=False,
                    fail_closed=lts,
                    **ask_kwargs(session_key, asked),
                )
                _audit_command_decision(
                    session_key, hook, label, decision, agent or asked.get("agent", "")
                )
                return decision
            return vet_and_audit(
                SCRIPT_HOOKS_SCOPE,
                item,
                tool_name=f"run_script_hook:{label}",
                **ask_kwargs(session_key, asked),
                log_warning=False,
                fail_closed=lts,
                audit_agent=agent or asked.get("agent", ""),
            )

        return ask

    try:
        return _refusal_by_each(hook, agent, ask_as, command, origin)
    except PlatformCompositionError:
        raise
    except Exception:
        logger.debug("hook name governance unavailable", exc_info=True)
        return "script_hooks governance unavailable (fail-closed)" if lts else None


def hook_refusal_without_audit(
    session_key: str, hook: object, agent: str = "", *, every_event: bool = False
) -> "str | None":
    """What :func:`event_refusal` (the hook's own event) and then :func:`hook_refusal`
    answer, from one profile snapshot and without a decision row per name.

    The surface's own events list is skipped unless *every_event*, as the runner
    asks it of each folded copy once a task profile decides any.
    An evaluation error refuses in every edition. Blocking: call off the event loop.
    """
    return HookDecision().ask(_unaudited_refusal, session_key, hook, agent, every_event)


def _unaudited_refusal(
    session_key: str, hook: object, agent: str, every_event: bool = False
) -> "str | None":
    from kiro_crew.platform.context import PlatformCompositionError

    origin = hook_origin(hook)
    try:
        # No task profile deciding: the surface's events list judges parent and target
        # alike. A step's own agent or app (``governed_as``) still asks it here.
        if deciding_agents(agent, origin) == ("",) and not every_event and not governed_identity():
            refusal = None
        else:
            event = str(getattr(hook, "event", "") or "")
            refusal = _event_refusal(session_key, event, agent, origin, fail_closed=True)
    except PlatformCompositionError:
        raise
    except Exception:  # noqa: BLE001 - an unanswered event check refuses here
        return "script_hooks governance unavailable (fail-closed)"
    if refusal:
        return refusal

    def ask_as(asked: GovernedIdentity) -> Callable[[str, str], object]:
        def ask(item: str, label: str) -> object:
            from kiro_crew.platform.governance_profiles import governance_permits

            return governance_permits(
                SCRIPT_HOOKS_SCOPE,
                item,
                **ask_kwargs(session_key, asked),
                log_warning=False,
                fail_closed=True,
            )

        return ask

    return _refusal_by_each(hook, agent, ask_as, None, origin)


def _refusal_by_each(
    hook: object,
    agent: str,
    ask_as: Callable[[GovernedIdentity], Callable[[str, str], object]],
    command: "str | None",
    origin: "str | None" = None,
) -> "str | None":
    """The first of :func:`deciding_agents`' answers, from one profile snapshot, that
    refuses *hook*, else ``None``; so does an origin that changes who *origin* asked."""
    from kiro_crew.platform.governance_profiles import pinned_profile_snapshot

    if command is None:
        command = str(getattr(hook, "command", "") or "")
    now = hook_origin(hook)
    with pinned_profile_snapshot():
        agents = deciding_agents(agent, now)
        if origin is not None and agents != deciding_agents(agent, origin):
            return "hook spec changed while it was being checked"
        for asked in governed_asks(agents):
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
