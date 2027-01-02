"""Character budgets, model-window caps and whole-block background admission.

Every Crew context limit is a character count, never a token or cost estimate.
``_CONTEXT_BUDGET_BASE`` is the one discretionary allowance and each section cap is
a share of it (``_budget``); thread history and replay scale with the model window,
which never enlarges the background allowance. :func:`admit_background` is the
single place a session-context build spends that allowance: protected blocks are
kept whole and optional source blocks are admitted whole or omitted by name.

``_resolve_caps`` and ``_PROMPT_BUILD_EMBED_TIMEOUT_SECS`` stay on
:mod:`kiro_crew.context` because callers rebind them there; code here reads them
through the facade at call time.

New caps, window rules and admission policy belong here.
"""

from __future__ import annotations

import functools
import logging
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, replace

logger = logging.getLogger("kiro_crew.context")

# Crew-owned background admission, in characters, independent of the model
# window. Reuse the former smallest-window budget for every ordinary session.
# Contract, explicit rules/preferences, replay and current request are separate;
# this is NOT a bound on the provider's full model input or a token estimate.
_CONTEXT_BUDGET_BASE = 33_000


def _budget(fraction: float) -> int:
    """A section char cap as a percentage of the budget base."""
    return int(_CONTEXT_BUDGET_BASE * fraction)


# Fixed per-section limits. Explicit readers may still use the activity caps;
# ordinary startup does not retrieve that activity. Complete user constraints
# are protected separately from optional retrieval and discovery.
_HISTORY_REFERENCE_BASE = 165_000
_HISTORY_BUDGET_CHARS = int(_HISTORY_REFERENCE_BASE * 0.21)
_MEMORY_PREFS_CAP = _budget(0.026)  # user preferences                     = 2.6%
_MEMORY_PROJECTS_CAP = _budget(0.039)  # active projects                      = 3.9%
_MEMORY_HISTORY_CAP = _budget(0.16)  # daily history (multi-tier decay)     = 16%
_LESSONS_CAP = _budget(0.226)  # learned corrections (high priority)  = 22.6%
# Startup rule allowance for the authored directive tier. Window-INDEPENDENT
# and deliberately NOT a share of ``_CONTEXT_BUDGET_BASE``: that base is the
# ordinary discretionary pool, and standing rules are not discretionary. The
# value restores the allowance a 1M-window session had before the base was
# pinned to its smallest-window value (165_000 * 0.226 = 37_290).
_LESSONS_STARTUP_CAP = 37_000
# Startup allowance for the ``pref.*`` semantic rows read complete on a fresh
# session. Window-INDEPENDENT for the same reason as the rule allowance above,
# and derived the same way: the semantic share (7.7%) of the 165_000 reference
# base a 1M-window session had before the base was pinned (165_000 * 0.077 =
# 12_705). Until now this block had NO cap below the model-safe ceiling, and it
# was the one startup block that had outgrown the rule budget (47.7K measured
# on one real store). Rows past it are deferred to memory_recall, not dropped.
_PREFS_STARTUP_CAP = 12_700
# Past findings the author marked as experience rather than as standing rules.
# A SEPARATE, deliberately smaller allowance instead of a share of
# ``_LESSONS_CAP``: the two tiers answer different questions, so a user with many
# findings must not be able to crowd out their own standing rules, and a user with
# many rules must not lose the findings budget. Both are window-independent.
_LESSON_EXPERIENCE_CAP = _budget(0.05)  # learned experience (on-demand tier)  = 5%


_SEMANTIC_MEMORY_CAP = _budget(0.077)  # semantic memory (vector)             = 7.7%
_EPISODIC_MEMORY_CAP = _budget(0.077)  # episodic memory (vector)             = 7.7%
# Bound on the startup skill index (the ``[Skills:]`` discovery block, both the
# ranked directory and the short ``lazy_load: false`` entry). Window-INDEPENDENT
# and NOT a share of ``_CONTEXT_BUDGET_BASE``, for the same reason as the rule
# allowance above: the index is the only path a skill's name and description have
# to the model at session start, and a skill it drops is never triggered by
# description. A 15% share of the pinned base (4,950) held about 25 rows, so a
# library of 100+ skills lost most of its names with no notice to the user.
# Derived like the three startup allowances above: the skills share (15%) of the
# 165_000 reference base a 1M-window session had before the base was pinned.
# The block is appended as authored (``ContextParts.append_authored``), so it is
# charged to this allowance and not to the pool the memory blocks compete for;
# a wider window does not enlarge it.
_SKILLS_CAP = 24_750
# The most a skill allowance an operator sets (``skills.index_budget_chars``,
# ``skills.project_always_budget_chars`` or the policy's ``skill_budgets``) may
# take of the model window, in the same four-characters-per-token estimate as the
# model-safe ceiling: 200,000 characters on a 1M window, 40,000 on 200K. The
# ceiling never falls below the allowance's default, so an unset value keeps
# today's allowance on every window.
_SKILL_ALLOWANCE_WINDOW_FRACTION = 0.05
SKILL_ALLOWANCE_DEFAULT = "default"
SKILL_ALLOWANCE_CONFIG = "config"
SKILL_ALLOWANCE_POLICY = "policy"
# Bound on the ``[FOLDER STEERING ...]`` section (its only reader). Window-
# INDEPENDENT and NOT a share of ``_CONTEXT_BUDGET_BASE``, for the same reason as
# the rule allowance above: every document it carries is an every-session
# standing rule, and on a harness that does not load ``.kiro/steering`` itself
# this section is the only path the global and project trees have to the model.
# A 10% share of the pinned base (3,300) held about one small file. Derived like
# the two startup allowances above: the steering share (10%) of the 165_000
# reference base a 1M-window session had before the base was pinned.
_STEERING_CAP = 16_500
_PER_MESSAGE_CAP = 8_000  # truncate individual messages on fallback path
# Historical char cap for the episodic-memory block injected on new sessions
# (build_message). Bounds the top-8 episodic fragments; scaled down with the
# window at its call site but never exceeds this reference value.
_EPISODIC_INJECT_CAP = 3_000


def _startup_recall_timeout_secs() -> float:
    """``memory.startup_recall_timeout_secs``, read at call time; 0 turns it off."""
    from kiro_crew import context as ctx  # circular import: the facade imports this owner

    return ctx.live.adopted().memory.startup_recall_timeout_secs


@contextmanager
def _prompt_build_embedding_deadline(enabled: bool, *, query: str = "") -> Iterator[None]:
    """Carry one bounded embedding budget through a fresh prompt build.

    The budget is ``_PROMPT_BUILD_EMBED_TIMEOUT_SECS``, or the shorter
    ``memory.startup_recall_timeout_secs`` when the embedding of *query* is already
    running as the build starts (a dashboard turn starts it early). The build then
    only joins that inference, and a joined wait ends on time; one that runs its own
    inference keeps the long budget, since a running inference cannot be stopped.
    """
    if not enabled:
        yield
        return

    # Lazy on purpose: context.py already keeps the embedding backend behind
    # call-time seams so imports that only inspect context do not initialize it.
    from kiro_crew import context as ctx  # circular import: the facade imports this owner
    from kiro_crew.edition_locks import runtime_fabric_on
    from kiro_crew.embeddings import (
        PRIORITY_INTERACTIVE,
        EmbeddingWork,
        embedding_in_flight,
        embedding_work,
    )

    inherited_work = embedding_work.get()
    wait = ctx._PROMPT_BUILD_EMBED_TIMEOUT_SECS
    if query and embedding_in_flight(query, query=True):
        wait = _startup_recall_timeout_secs() or wait
    deadline = time.monotonic() + wait
    if inherited_work is not None:
        deadline = min(deadline, inherited_work.deadline)
    priority = PRIORITY_INTERACTIVE
    if runtime_fabric_on():
        from kiro_crew import cpu_lane  # noqa: PLC0415 -- on only

        priority = cpu_lane.embed_priority()
    work = EmbeddingWork(
        deadline=deadline,
        cancelled=(inherited_work.cancelled if inherited_work is not None else threading.Event()),
        priority=priority,
    )
    token = embedding_work.set(work)
    try:
        yield
    finally:
        embedding_work.reset(token)


_COMPRESSED_HISTORY_CAP = int(_HISTORY_REFERENCE_BASE * 0.27)

# Fixed overhead reference; admission protects actual constraints, not a guess
# at their size. `_MAX_CONTEXT_CHARS` is derived from the single shared budget.
_PREAMBLE_HEADROOM = _budget(0.03)

# Model-window metadata remains available to replay and callers. It does not
# change the ordinary Crew background allowance.
_REFERENCE_WINDOW_TOKENS = 1_000_000
_MIN_CONTEXT_BUDGET_BASE = _CONTEXT_BUDGET_BASE
# The prompt-size estimate used elsewhere in the repo is four characters per
# token. Reserve seven eighths of that estimated model window for the agent
# prompt, request, optional context, and dense text. The three-budget floor keeps
# this emergency ceiling well above ordinary 33K admission on known 200K+ models.
_PROTECTED_CONTEXT_CHARS_PER_TOKEN = 4.0
_PROTECTED_CONTEXT_WINDOW_FRACTION = 0.125
_PROTECTED_CONTEXT_FLOOR = _CONTEXT_BUDGET_BASE * 3


@dataclass(frozen=True)
class _ResolvedCaps:
    """Fixed Crew section limits, in characters; never a full-input token budget."""

    base: int
    prefs: int
    projects: int
    memory_history: int
    lessons: int
    lessons_startup: int
    prefs_startup: int
    lesson_experience: int
    semantic: int
    episodic: int
    skills: int
    steering: int
    history_fallback: int
    per_message: int
    compressed_history: int
    preamble_headroom: int
    protected_context: int
    # A trusted project's ``always: true`` bodies (``project_body_budget``).
    project_skill_bodies: int

    @property
    def max_context(self) -> int:
        """One shared admission budget; section limits do not add capacity."""
        return self.base


def _effective_window(window_tokens: int | None) -> int:
    """Resolve a usable context-window size, defaulting to the reference (1M).

    A ``None``/unset or non-positive window falls back to the reference window,
    NOT to a small default. This is deliberate: the default deployment runs
    ``provider=acp`` + ``model="auto"``, and the registry maps ``"auto"`` → 200K
    even though ACP auto actually runs a 1M-window model. Treating an
    unknown/auto window as the reference means ONLY an explicitly-selected
    smaller model scales the budget down — an unresolved window never silently
    shrinks the default deployment to 20%.
    """
    if not window_tokens or window_tokens <= 0:
        return _REFERENCE_WINDOW_TOKENS
    return window_tokens


_STARTUP_CONTEXT_CAP_FIELDS = (
    "base",
    "lessons_startup",
    "prefs_startup",
    "skills",
    "project_skill_bodies",
    "steering",
)


def startup_context_chars(window_tokens: int | None) -> int:
    """Capped Crew context, in characters, admitted to a fresh session.

    The projection counts ``base``, ``lessons_startup``, ``prefs_startup``,
    ``skills``, ``project_skill_bodies`` and ``steering`` from the builder's cap
    resolver. Fixed framing with no separate cap spends ``base``. The successor's
    first confirmed reading covers uncapped per-turn blocks and provider overhead.
    """
    from kiro_crew import context as ctx  # circular import: the facade imports this owner

    caps = ctx._resolve_caps(window_tokens)
    return sum(getattr(caps, field) for field in _STARTUP_CONTEXT_CAP_FIELDS)


@functools.lru_cache(maxsize=16)
def _resolve_caps_cached(window: int) -> _ResolvedCaps:
    # Window metadata never enlarges discretionary Crew context. Keep a single
    # derivation from the reference constants for existing diagnostic callers.
    base = _CONTEXT_BUDGET_BASE
    factor = 1.0

    def _scaled(reference_cap: int) -> int:
        return int(reference_cap * factor)

    return _ResolvedCaps(
        base=base,
        prefs=_scaled(_MEMORY_PREFS_CAP),
        projects=_scaled(_MEMORY_PROJECTS_CAP),
        memory_history=_scaled(_MEMORY_HISTORY_CAP),
        lessons=_scaled(_LESSONS_CAP),
        lessons_startup=_scaled(_LESSONS_STARTUP_CAP),
        prefs_startup=_scaled(_PREFS_STARTUP_CAP),
        lesson_experience=_scaled(_LESSON_EXPERIENCE_CAP),
        semantic=_scaled(_SEMANTIC_MEMORY_CAP),
        episodic=_scaled(_EPISODIC_MEMORY_CAP),
        skills=_scaled(_SKILLS_CAP),
        steering=_scaled(_STEERING_CAP),
        history_fallback=int(_HISTORY_BUDGET_CHARS * max(0.2, window / _REFERENCE_WINDOW_TOKENS)),
        per_message=int(_PER_MESSAGE_CAP * max(0.2, window / _REFERENCE_WINDOW_TOKENS)),
        compressed_history=int(
            _COMPRESSED_HISTORY_CAP * max(0.2, window / _REFERENCE_WINDOW_TOKENS)
        ),
        preamble_headroom=_scaled(_PREAMBLE_HEADROOM),
        protected_context=max(
            _PROTECTED_CONTEXT_FLOOR,
            int(window * _PROTECTED_CONTEXT_CHARS_PER_TOKEN * _PROTECTED_CONTEXT_WINDOW_FRACTION),
        ),
        project_skill_bodies=_project_skill_body_default(),
    )


def _project_skill_body_default() -> int:
    """The built-in project ``always: true`` budget, owned by the skill body reader."""
    from kiro_crew.skills_body_reads import PROJECT_SKILL_BODY_CAP

    return PROJECT_SKILL_BODY_CAP


@dataclass(frozen=True)
class SkillAllowance:
    """One skill allowance in characters, where it came from, and its window ceiling.

    ``requested`` is the chosen value before the clamp; ``chars`` is what a session
    gets. ``source`` is ``"policy"``, ``"config"`` or ``"default"``.
    """

    chars: int
    requested: int
    source: str
    ceiling: int


def _positive_chars(raw: object) -> int:
    """*raw* when it is a positive whole number, else 0 (unset)."""
    if isinstance(raw, bool) or not isinstance(raw, int) or raw <= 0:
        return 0
    return raw


def _configured_skill_allowances() -> tuple[int, int]:
    """``(skills.index_budget_chars, skills.project_always_budget_chars)``; 0 is unset."""
    from kiro_crew import context as ctx  # circular import: the facade imports this owner
    from kiro_crew.config import load_memo

    def _derive(cfg: object) -> tuple[int, int]:
        section = getattr(cfg, "skills", None)
        return (
            _positive_chars(getattr(section, "index_budget_chars", 0)),
            _positive_chars(getattr(section, "project_always_budget_chars", 0)),
        )

    try:
        return load_memo.memoized("skills.allowances", ctx.KiroCrewConfig.load, _derive)
    except Exception:  # noqa: BLE001 - an unreadable config keeps the built-in allowances
        logger.debug("skill allowances: config unreadable; using the defaults", exc_info=True)
        return (0, 0)


def _policy_skill_allowances() -> tuple[int, int]:
    """The security policy's ``skill_budgets`` pair from the installed ceiling; 0 is unset."""
    try:
        from kiro_crew.platform.context import current_context

        governance = current_context().governance
        return (
            _positive_chars(getattr(governance, "skill_index_budget_chars", 0)),
            _positive_chars(getattr(governance, "skill_project_always_budget_chars", 0)),
        )
    except Exception:  # noqa: BLE001 - no readable ceiling leaves the config to decide
        logger.debug("skill allowances: security policy unreadable", exc_info=True)
        return (0, 0)


def _skill_allowance(default: int, policy: int, configured: int, window: int) -> SkillAllowance:
    if policy:
        requested, source = policy, SKILL_ALLOWANCE_POLICY
    elif configured:
        requested, source = configured, SKILL_ALLOWANCE_CONFIG
    else:
        requested, source = default, SKILL_ALLOWANCE_DEFAULT
    ceiling = max(
        default,
        int(window * _PROTECTED_CONTEXT_CHARS_PER_TOKEN * _SKILL_ALLOWANCE_WINDOW_FRACTION),
    )
    return SkillAllowance(
        chars=min(requested, ceiling), requested=requested, source=source, ceiling=ceiling
    )


def skill_allowances(window_tokens: int | None) -> tuple[SkillAllowance, SkillAllowance]:
    """``(startup index, project always-on bodies)`` for a session on *window_tokens*.

    The security policy's value wins over the config's, and the config's over the
    built-in default; each is clamped to its window ceiling.
    """
    window = _effective_window(window_tokens)
    policy = _policy_skill_allowances()
    configured = _configured_skill_allowances()
    return (
        _skill_allowance(_SKILLS_CAP, policy[0], configured[0], window),
        _skill_allowance(_project_skill_body_default(), policy[1], configured[1], window),
    )


def with_skill_allowances(caps: _ResolvedCaps, window_tokens: int | None) -> _ResolvedCaps:
    """*caps* carrying the operator's skill allowances; *caps* itself when none is set."""
    index, project = skill_allowances(window_tokens)
    if index.chars == caps.skills and project.chars == caps.project_skill_bodies:
        return caps
    return replace(caps, skills=index.chars, project_skill_bodies=project.chars)


def resolve_model_window(model: str | None) -> int | None:
    """Map a model string to a context window in tokens for budget scaling.

    Returns ``None`` (⇒ caps fall back to the 1M reference) for anything that is
    NOT a confidently-known smaller window:

    - ``""`` / ``None`` / ``"auto"``: the caller hasn't pinned a model. The
      default deployment runs ``provider=acp`` + ``model="auto"`` on a 1M-window
      model, so we must NOT scale down here — ``None`` keeps the reference.
    - An id the registry does not list: ``window()`` would default it to 200k,
      which would wrongly shrink an unknown model's budget. Return ``None`` so an
      unknown id keeps the full reference budget — UNLESS the id itself advertises
      a 1M window via a ``[1m]``/``-1m`` token (forward-compat), in which case we
      trust it as 1M.
    - A KNOWN model: its real registry window (e.g. Opus 4.8 200K ⇒ scale down).

    A context window is a property of the MODEL, not the provider serving it —
    Opus 4.8 is 200K whether reached via kiro-cli/``acp`` (the default provider)
    or ``claude_code`` — so membership and window are provider-independent (see
    ``model_registry.has_known_window`` / ``_WINDOW_INDEX``). kiro/acp model ids
    (``claude-opus-4.8``, ``claude-opus-4-8[1m]``, …) resolve because they are
    registry aliases. (An earlier draft gated membership on the caller's
    provider, which silently no-op'd the whole feature on the acp default.)
    """
    # Guard non-str (a mock/mis-shaped value from a caller) so the downstream
    # registry lookups can't raise on the context-build hot path.
    if not isinstance(model, str) or not model or model == "auto":
        return None
    from kiro_crew import context as ctx  # circular import: the facade imports this owner

    # Delegate to the central window authority: operator window > kiro-list cache >
    # registry > [1m] heuristic > None. It returns None (not a silent 200k) for a
    # genuinely-unknown model, so an unrecognized id keeps the full reference
    # budget (via _effective_window(None)) rather than being wrongly shrunk.
    return ctx.model_registry.model_window(model)


def window_for_provider_client(client: object) -> int | None:
    """Resolve the active context window from a live provider client.

    Prefers a real usage-reported window via the provider's public
    :meth:`LLMProvider.context_window_tokens` accessor (0 until the backend has
    run a turn). Otherwise it derives the window from the resolved model id on
    the inner ACP client (``client.client._model``), or from the provider's
    public :attr:`LLMProvider.served_model` property when there is no inner
    client. Returns ``None`` (⇒ 1M reference) when none of those sources has a
    usable model or window. Never raises: a mis-shaped/None client yields
    ``None``.

    At a fresh (``is_new``) session — the only path that reads the budget — no
    turn has completed, so the live window is 0 and a model-id fallback resolves
    the window. Providers with an inner ACP client use its configured model;
    session providers expose the backend-resolved id through ``served_model``.
    """
    # Prefer the provider ABC's public accessor (per-backend dispatch, safe 0
    # default) over reaching into private attrs — a new backend that reports its
    # window there is picked up without touching this function.
    getter = getattr(client, "context_window_tokens", None)
    if callable(getter):
        try:
            live = getter()
        except Exception:
            live = 0
        # bool is an int subclass; exclude it so a stray True can't read as 1 token.
        if isinstance(live, int) and not isinstance(live, bool) and live > 0:
            return live
    inner = getattr(client, "client", None)
    if inner is None:
        try:
            model = getattr(client, "served_model", "")
        except Exception:
            return None
        if not isinstance(model, str) or not model:
            return None
        return resolve_model_window(model)
    model = getattr(inner, "_model", "") or ""
    return resolve_model_window(model)


class ContextParts:
    """The ordered blocks of one session-context build, and which are protected.

    A protected block -- explicit preferences, rules, identity, steering, pinned
    skill bodies -- is kept whole below the model-safe ceiling; every other block
    competes for the discretionary allowance in :func:`admit_background`.

    ``authored`` names the protected blocks that are bounded outside the pool: the
    learned-rule tier (``_LESSONS_STARTUP_CAP``), the preferences block (its
    ``pref.*`` rows by ``_PREFS_STARTUP_CAP``, the whole block by the model-safe
    ceiling) and the startup skill index (``_SKILLS_CAP``, applied by the skills
    loader before the block is appended). Those bounds are deliberately not shares
    of ``_CONTEXT_BUDGET_BASE``, so the blocks do not use up its pool either.

    ``recalls`` says whether the session's agent has the memory tools.
    """

    __slots__ = ("authored", "held_chars", "parts", "protected", "recalls")

    def __init__(self, *, recalls: bool = True) -> None:
        self.recalls = recalls
        self.parts: list[str] = []
        self.protected: set[int] = set()
        self.authored: set[int] = set()
        self.held_chars = 0

    def append_required(self, text: str) -> None:
        # User rules, preferences and steering are not disposable background.
        self.protected.add(len(self.parts))
        self.parts.append(text)

    def append_memory_tools(self, text: str) -> None:
        """Append the pointer to the memory tools, for an agent that has them."""
        if self.recalls:
            self.append_required(text)

    def charge_held(self, text: str) -> None:
        """Charge a protected block the session head carries instead of this message.

        The model still reads it, so it keeps its protected charge and memory
        admission is the same as when the block was in the message.
        """
        self.held_chars += len(text)

    def append_authored(self, text: str) -> None:
        """Append a protected block sized by its own startup allowance, not the pool."""
        self.authored.add(len(self.parts))
        self.append_required(text)

    def authored_chars(self) -> int:
        return sum(len(self.parts[index]) for index in self.authored)


def admit_background(
    blocks: ContextParts,
    *,
    protected_chars: int,
    max_context_chars: int,
    caps: _ResolvedCaps,
    compressed_history: str | None,
) -> str:
    """Join *blocks*, admitting background as whole source blocks.

    Never slices the joined prompt. Protected rules and preferences are outside the
    discretionary pool, and their overflow is reported rather than silently
    truncating a safety contract.

    *protected_chars* is every protected character. The authored blocks
    (``blocks.authored``: learned rules, preferences and the skill index) are
    subtracted from it before it is charged to the pool, because each has its own
    startup allowance; the rest of the protected content (identity, safety rules,
    steering, the activity index, pinned skill bodies) still shares the pool with
    the optional blocks.
    """
    from kiro_crew.messaging import split as _fences  # owners import nothing at module scope

    admitted: list[str] = []
    pooled_protected = max(0, protected_chars - blocks.authored_chars())
    remaining = max(0, max_context_chars - pooled_protected)
    omitted: set[str] = set()
    for index, part in enumerate(blocks.parts):
        if index in blocks.protected:
            admitted.append(part)
        elif part.startswith("[THREAD CONVERSATION HISTORY"):
            # Thread continuity has its own window-scaled allowance, not
            # the old-activity pool. Preserve framing and the newest tail.
            # The LLM-compressed variant is sized to the larger
            # ``compressed_history`` cap and opens with a verbatim thread
            # start; bounding it at the fallback cap would clip that head.
            # The tail starts at a whole line, with a code block it starts
            # inside reopened, so no later block or notice is read as code.
            thread_cap = caps.compressed_history if compressed_history else caps.history_fallback
            if len(part) > thread_cap:
                header, body = part.split("]\n", 1)
                marker = "[Older thread history omitted]\n"
                room = max(0, thread_cap - len(header) - 2 - len(marker))
                part = header + "]\n" + marker + _fences.cut_tail_fence_safe(body, room)
                omitted.add("older thread history")
            admitted.append(part)
        elif len(part) <= remaining:
            admitted.append(part)
            remaining -= len(part)
        else:
            omitted.add("skills" if "[Skills:]" in part else "background context")
    if omitted:
        # Imported at call time, like every Kiro Crew name an owner reads.
        from kiro_crew import context_omissions

        context_omissions.record(context_omissions.BACKGROUND, "budget", sections=omitted)
        admitted.append(
            "[Context budget: omitted "
            + ", ".join(sorted(omitted))
            + "; use memory_recall for old memory and skill_search for skills.]\n\n"
        )
    if pooled_protected > max_context_chars:
        logger.warning(
            "Protected context exceeds background budget: chars=%d budget=%d; "
            "mandatory content kept and model-safe lesson cap applied",
            pooled_protected,
            max_context_chars,
        )
    return "".join(admitted)
