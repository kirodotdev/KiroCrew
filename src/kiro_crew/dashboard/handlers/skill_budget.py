"""GET /api/skills/budget — per-skill 30-day injection cost with alias folding.

This is the *control-plane* read endpoint powering the Context Budget screen.
Unlike ``list_skills()`` (runs on the event loop during context assembly and
must be O(skills) with no extra IO), this does deliberate filesystem work
(``Path.resolve()`` per ledger key). The alias map is rebuilt on every call:
``resolve_ledger_aliases`` says why it is not cached, and ``_iter()``'s own TTL
is what keeps a dashboard refresh from re-walking the skills tree.

The fold logic lives here — not in ``list_skills()`` — because:
1. ``list_skills()`` guarantees one stat per skill (its docstring contract) and
   runs on the hot path; the fold needs per-ledger-key path resolution.
2. The fold is a user-action-frequency operation (dashboard page load), not a
   per-message one.
"""

from __future__ import annotations

import asyncio
import logging
import os
import time
from pathlib import Path
from typing import Any

from aiohttp import web

from kiro_crew.config.loader import config_dir
from kiro_crew.dashboard.state import DashboardState
from kiro_crew.executors import discovery_executor
from kiro_crew.security import redact_credentials, redact_exfiltration_urls
from kiro_crew.skill_usage import SkillUsageLedger
from kiro_crew.skills_builtin_provenance import _APP_SKILL_COPY_MARKER, in_app_skill_copy
from kiro_crew.skills_discovery import _within_any
from kiro_crew.skills_selection import _SHIPPED_ROOT_MEMO_MAX

from ._shared import _get_skills

logger = logging.getLogger(__name__)

#: 30-day window matching the ledger's _MAX_AGE_SECS.
_WINDOW_DAYS = 30


def _redacted(raw: str) -> str:
    """*raw* with credential-shaped text and exfiltration URLs redacted.

    An auto-skill's frontmatter is written by the agent, so its text is
    LLM-authored and reaches the dashboard verbatim. Redacting is cheap and a
    legitimate skill name or description never matches these patterns, so the
    display path pays nothing for the guarantee.
    """
    cleaned, _ = redact_exfiltration_urls(raw)
    cleaned, _ = redact_credentials(cleaned)
    return cleaned


def _safe_display_name(meta: dict[str, str], key: str) -> str:
    """The frontmatter ``name``, redacted (see :func:`_redacted`)."""
    return _redacted(meta.get("name", key))


def _safe_description(meta: dict[str, str]) -> str:
    """The frontmatter ``description``, redacted; ``""`` when the skill has none.

    The row needs it so a reader can tell what a skill is without leaving the
    screen; a skill they never added otherwise shows only a name and a number.
    """
    return _redacted(meta.get("description", "").strip())


def _apps_root() -> str | None:
    """The resolved ``<data home>/apps``, or ``None`` when the data home cannot resolve."""
    try:
        return os.path.realpath(config_dir() / "apps")
    except Exception:  # noqa: BLE001 — an unresolvable data home has no installed apps
        return None


def _origin(
    skills_loader: Any,
    key: str,
    skill_file: Path,
    confine_root: Any,
    fingerprint: str = "",
    apps_root: str | None = None,
) -> str:
    """Where this skill came from: ``"builtin"``, ``"app"`` or ``"user"``.

    The loader's own ``_is_user_authored`` decides the user's skills from the
    rest, so the tag never disagrees with it. Of the rest, a skill resolving
    into ``<data home>/apps`` was registered by an app the user installed, not
    shipped with Kiro Crew, so it gets its own answer instead of "builtin", and so
    does an app skill registration copied in because the data home holds no links.

    *fingerprint* is the file's stat in the spelling ``list_skills()`` rows
    carry. With it, ``_is_user_authored`` answers from the loader's ``(path,
    fingerprint)`` memo and the apps test from ``_budget_realpath_memo`` beside
    it, so an unchanged skill costs no path resolution on a repeat request;
    without it, both resolve every time. Both memos are emptied on every catalog
    invalidation, and both share the shortcut ``_is_user_authored`` documents.
    *apps_root* is resolved once per request by the caller; left out, it is
    resolved here.
    """
    row: dict[str, Any] = {"key": key, "path": str(skill_file), "confine_root": confine_root}
    if fingerprint:
        row["fingerprint"] = fingerprint
    if skills_loader._is_user_authored(row):
        return "user"
    if os.path.lexists(os.path.join(os.path.dirname(str(skill_file)), _APP_SKILL_COPY_MARKER)):
        return "app"  # copied in from the app where the data home holds no links
    if apps_root is None:
        apps_root = _apps_root()
        if apps_root is None:
            return "builtin"
    path = str(skill_file)
    if not fingerprint:
        resolved = os.path.realpath(path)
    else:
        memo = skills_loader._budget_realpath_memo
        cached = memo.get((path, fingerprint))
        if cached is None:
            cached = os.path.realpath(path)
            if len(memo) >= _SHIPPED_ROOT_MEMO_MAX:
                memo.clear()
            memo[(path, fingerprint)] = cached
        resolved = cached
    if _within_any(resolved, (apps_root,)):
        return "app"
    return "builtin"


def _char_length(skill_file: Path) -> int | None:
    """Characters in *skill_file*, or ``None`` if it cannot be read/decoded.

    A context budget is denominated in characters, and ``st_size`` is bytes —
    the two diverge for any skill with non-ASCII prose. Reading the file is
    acceptable at this endpoint's frequency (a user opening a screen), which is
    exactly why the cost is computed here and not in ``list_skills()``.
    """
    try:
        return len(skill_file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _compute_budget(
    skills_loader: Any,
) -> dict[str, Any]:
    """Blocking function that computes the full budget response.

    Runs on the discovery executor, off the event loop.
    """
    # `_iter` yields (name, path, confine_root). The root is KEPT: this view reads
    # each skill's frontmatter below, and a project skill must be read confined to
    # the directory the operator granted -- not unconfined just because this screen
    # only reports sizes.
    skill_items = skills_loader._iter()
    skill_pairs = [(name, path) for name, path, _root in skill_items]
    confine_by_key = {name: root for name, _path, root in skill_items}
    ledger: SkillUsageLedger | None = skills_loader._usage

    # Build the alias map via the loader's public method (rebuilt on every call).
    alias_map: dict[str, list[str]] = {}
    ledger_snapshot: dict[str, tuple[int, float]] = {}
    if ledger is not None:
        # Folding is supplementary: a missing ledger or an unreadable one still
        # yields usable rows, so an I/O error or a malformed ledger degrades to
        # "no folds". A programming error must NOT degrade — silently returning
        # zero folds is indistinguishable from correct output and reinstates the
        # undercount this endpoint exists to correct.
        try:
            ledger_snapshot = ledger.snapshot()
            alias_map = skills_loader.resolve_ledger_aliases()
        except (OSError, ValueError):
            logger.warning("skill-budget: alias map build failed", exc_info=True)

    now = time.time()
    apps_root = _apps_root()
    rows: list[dict[str, Any]] = []
    total_chars = 0

    # A served key can be an alias of another served key (a file-level symlink
    # leaves both directories real, so both are served). Its hits were folded
    # into the canonical row, so emitting it again would list one file twice and
    # count its size twice in the total.
    folded_away = {alias for aliases in alias_map.values() for alias in aliases}

    for key, skill_file in skill_pairs:
        if key in folded_away:
            continue
        # Size, and the stat fingerprint in ``skill_runtime.listing``'s spelling,
        # which ``_origin`` keys its memos on. A failed stat leaves it empty.
        fingerprint = ""
        try:
            st = skill_file.stat()
            size_bytes = st.st_size
            fingerprint = f"{st.st_dev}:{st.st_ino}:{st.st_ctime_ns}:{st.st_mtime_ns}:{st.st_size}"
        except OSError:
            size_bytes = 0

        # Frontmatter. Caught HERE, not in the loader: this endpoint only reads,
        # so one undecodable SKILL.md should cost that row its metadata rather
        # than 500 the whole screen. The loader deliberately propagates instead,
        # because its write callers must abort rather than rewrite a file with
        # metadata they failed to read.
        try:
            meta = skills_loader._cached_frontmatter(skill_file, within=confine_by_key.get(key))
        except (OSError, ValueError):
            logger.warning("skill-budget: unreadable frontmatter for %s", key, exc_info=True)
            meta = {}

        is_always = meta.get("always", "").strip().lower() == "true"

        # Deliveries: own key + aliases. Both stay None ("untracked") when the
        # key has no ledger entry and no alias folds into it, which is also the
        # no-ledger case: the snapshot and the alias map are then both empty.
        deliveries: int | None = None
        idle_days: float | None = None
        own_entry = ledger_snapshot.get(key)
        alias_keys = alias_map.get(key, [])

        if own_entry is not None or alias_keys:
            total_hits = 0
            latest_seen = 0.0
            for entry_key in (key, *alias_keys):
                entry = ledger_snapshot.get(entry_key)
                if entry is not None:
                    total_hits += entry[0]
                    latest_seen = max(latest_seen, entry[1])
            # This branch already established that the skill IS tracked, so a
            # zero total reads as "tracked, never delivered" (0) rather than
            # "untracked" (None).
            deliveries = max(total_hits, 0)
            # idle_days: days since last_seen
            if latest_seen > 0:
                idle_days = round((now - latest_seen) / 86400.0, 1)

        # chars computation:
        # For always:true skills, the ledger never records deliveries (they are
        # injected unconditionally every turn without going through
        # _record_use), so deliveries is unreliable. Report chars as None to
        # signal "unmeasurable" rather than a misleading 0.
        chars: int | None
        if is_always:
            chars = None
        else:
            # Cost is CHARACTERS, which is what the screen says and what a
            # context budget is denominated in. `st_size` is BYTES: a skill with
            # non-ASCII prose encodes to more UTF-8 bytes than it has characters,
            # so using it here inflated that skill's spend and misranked the
            # table. `size_bytes` stays as-is — it is the file size, correctly.
            char_len = _char_length(skill_file)
            if char_len is None:
                # Undecodable: no honest character count exists for it.
                chars = None
            else:
                computed = char_len * (deliveries if deliveries is not None else 0)
                total_chars += computed
                chars = computed

        # Determine source
        try:
            owned = skills_loader._owned_hint(skill_file) and not in_app_skill_copy(
                skill_file, skills_loader._dir
            )
        except Exception:
            owned = False
        source = "kirocrew" if owned else "external"

        row: dict[str, Any] = {
            "key": key,
            "name": _safe_display_name(meta, key),
            "description": _safe_description(meta),
            "origin": _origin(
                skills_loader, key, skill_file, confine_by_key.get(key), fingerprint, apps_root
            ),
            "size_bytes": size_bytes,
            "deliveries": deliveries,
            "chars": chars,
            "inject_on_trigger": (meta.get("inject_on_trigger", "").strip().lower() != "false"),
            "always": is_always,
            "owned": owned,
            "source": source,
            "idle_days": idle_days,
        }

        # folded_from: alias keys whose SKILL.md resolves to the same file
        folded = alias_map.get(key, [])
        if folded:
            row["folded_from"] = sorted(folded)

        rows.append(row)

    return {
        "window_days": _WINDOW_DAYS,
        "total_chars": total_chars,
        "rows": rows,
    }


def _startup_index(skills_loader: Any) -> dict[str, Any]:
    """How many on-demand skills the startup ``[Skills:]`` index names, of how many.

    ``index_budget_chars`` is the index's own allowance (``caps.skills``) and
    ``project_always_budget_chars`` the project ``always: true`` budget, each with
    its ``*_source`` (``"policy"``, ``"config"`` or ``"default"``, from
    ``skill_allowances``); ``index_listed`` / ``index_total`` come from the
    loader's own render through ``index_counts_out``, so the screen reports the
    admission arithmetic that builds the block rather than a second estimate.
    Computed for the DEFAULT agent at session start with no project open and the
    configured ``skills.lazy_load`` mode; a mapped agent or a trusted project sees
    its own index, and the screen says so. The render applies the listing gates
    that session start applies, each skill's own and those of the contract's
    off-blocks (``inclusion.default_session_unlisted``), so a gated skill counts in
    ``index_total`` and not in ``index_listed``. Both counts are ``None`` when the
    render itself fails (an ``always: true`` body over the pinned capacity fails
    every session the same way, which the log already names).
    """
    from kiro_crew import context as ctx  # circular import: the facade imports handlers
    from kiro_crew.config.loader import resolve_effective_model
    from kiro_crew.context_assembly import inclusion
    from kiro_crew.context_assembly.budget import resolve_model_window, skill_allowances
    from kiro_crew.skills import SkillContextCapacityError

    cfg = ctx.KiroCrewConfig.load()
    # The model a new default-agent session starts with, from the one resolver the
    # model chip and the provider factory share; its window sizes both allowances.
    # An unpinned or unknown model keeps the 1M reference window. A live session
    # can still learn a smaller served window after its first turn; this cannot.
    try:
        model = resolve_effective_model(cfg)
    except Exception:
        model = ""
    window = resolve_model_window(model if isinstance(model, str) and model else None)
    caps = ctx._resolve_caps(window)
    budget = caps.skills
    index_allowance, project_allowance = skill_allowances(window)
    allowances = {
        "index_budget_chars": budget,
        "index_budget_source": index_allowance.source,
        "project_always_budget_chars": caps.project_skill_bodies,
        "project_always_budget_source": project_allowance.source,
    }
    counts: dict[str, int] = {"listed": 0, "total": 0}
    try:
        # The same call ``inclusion.skill_parts`` makes for a default-agent
        # session start (no mapping, no project). ``required_parts_out`` is what
        # keeps pinned ``always: true`` bodies OUT of the index allowance: without
        # it the loader charges them to ``budget`` first, and a large pinned
        # body makes this screen report fewer rows than every session lists.
        skills_loader.get_context(
            budget=budget,
            only=None,
            project_dir=None,
            project_body_budget=caps.project_skill_bodies,
            discovery_only=not bool(getattr(cfg.skills, "lazy_load", False)),
            required_parts_out=[],
            index_counts_out=counts,
            unlisted=inclusion.default_session_unlisted(),
        )
    except SkillContextCapacityError:
        logger.warning("skill-budget: startup index render failed", exc_info=True)
        return {**allowances, "index_listed": None, "index_total": None}
    return {
        **allowances,
        "index_listed": counts["listed"],
        "index_total": counts["total"],
    }


def _budget_response(skills_loader: Any) -> dict[str, Any]:
    """The full ``GET /api/skills/-/budget`` body; blocking, off the event loop."""
    result = _compute_budget(skills_loader)
    result.update(_startup_index(skills_loader))
    return result


async def api_skills_budget(request: web.Request) -> web.Response:
    """GET /api/skills/budget — per-skill 30-day injection cost and the startup index.

    Offloads the blocking filesystem work (path resolution for alias folding,
    frontmatter reads, the index render) to the discovery executor, same as
    GET /api/skills.
    """
    state: DashboardState = request.app["state"]
    skills = _get_skills(state)

    result = await asyncio.get_running_loop().run_in_executor(
        discovery_executor(),
        _budget_response,
        skills,
    )
    return web.json_response(result)
