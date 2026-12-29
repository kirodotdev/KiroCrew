"""Bringing the specs already on disk up to date.

The one-time migrations of bookkeeping keys and relocated skill URIs, the model pin a
rebuild propagates and the commands that clear or reset one, and the startup repair of
the hooks in the specs Kiro Crew owns. New work on upgrading an existing spec goes here.

Composed onto ``kiro_crew.agent``, the import path and patch target of every name
here; see :mod:`kiro_crew.agent_parts`.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import TYPE_CHECKING, MutableMapping

if TYPE_CHECKING:
    from kiro_crew.agent import (
        OWNED_KIRO_AGENT_FILES,
        SKILL_URI_PREFIX,
        _AgentSpecUnreadable,
        _atomic_json_write,
        _conflicting_spec_for,
        _mc_config_path,
        _read_agent_spec,
        _read_spec_capped,
        _refresh_dynamic_fields,
        _set_aside_damaged_main_spec,
        _spec_path_is_safe,
        agent_spec_path,
        agent_state,
        agents_spec_lock,
        build_agent_config,
        is_markdown_spec,
        kiro_agents_dir_path,
        kiro_hooks,
        loads_user_json,
        logger,
        read_bytes_with_retry,
        sel,
        worker_agent,
    )


def _global_agent_model() -> str:
    """The global ``agent.model`` a spec refresh copies into the spec, or ``""``.

    Read from ``config.json`` with ``config.local.json`` merged over it, as the loader
    and ``resolve_effective_model`` read it, so a default model the overlay sets reaches
    the spec and a base pin the overlay replaced does not. An "auto", blank or
    non-string value reads as ``""`` (inherit), through the resolver's own
    ``normalize_agent_model``.
    """
    from kiro_crew.config.loader import coerce_config_field, normalize_agent_model
    from kiro_crew.config.loader_locations import config_local_path, read_merged_config_files

    merged = read_merged_config_files(_mc_config_path(), config_local_path())
    return normalize_agent_model(coerce_config_field(merged, "agent", dict, {}).get("model"))


def _claim_propagated_model(config: dict, name: str) -> None:
    """Record *name*'s model as managed once a published spec carries the global.

    Runs only after the spec write returned, so a write that fails leaves the
    sidecar as it was. When the spec on disk holds the concrete global model,
    that value is the propagation's, not a legacy pin: recording it managed is
    what lets returning the global to "auto" clear it. An explicit pick
    (``False``) is never claimed, and an unreadable sidecar claims nothing.
    """
    global_model = _global_agent_model()
    if not global_model or config.get("model") != global_model:
        return
    try:
        agent_state.claim_model_managed_if_unset(name)
    except (OSError, ValueError):
        logger.warning(
            "Agent state sidecar unreadable; not recording model ownership for %s",
            name,
            exc_info=True,
        )


def _read_existing_spec(path: Path) -> bytes | None:
    """The bytes of the spec at *path*, or ``None`` when there is no file.

    Read through :func:`read_bytes_with_retry`, so a Windows sharing violation
    is retried first. Any other read failure raises
    :class:`_AgentSpecUnreadable`: the file is there, and what it holds is
    unknown.
    """
    try:
        return read_bytes_with_retry(path)
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise _AgentSpecUnreadable(f"{type(exc).__name__}: {exc}") from exc


def _load_existing_config(
    path: Path,
    *,
    gated_off: "frozenset[str] | None" = None,
    _raw_out: "list[bytes | None] | None" = None,
    _set_aside_out: "list[bool] | None" = None,
) -> tuple[dict, bool]:
    """Load and refresh an existing kirocrew.json.

    Returns (config, fresh_install).  Falls back to build_agent_config()
    when the file is missing or invalid JSON; a file that was read is first copied
    to ``kirocrew.json.damaged``. When the refresh fails, the file is copied the
    same way, its wrongly typed top-level fields take their defaults and the rest
    is kept; only a spec that still cannot be refreshed is rebuilt from defaults. The read goes
    through :func:`read_bytes_with_retry`, so a Windows sharing violation while
    another writer replaces the file is retried first; a read that still fails
    on a present file raises :class:`_AgentSpecUnreadable`, because defaults
    persisted on that path would erase the user's spec.

    *gated_off* is the caller's spec-gate snapshot, forwarded so whichever branch
    runs reads the same decision the caller's audit will report.

    *_raw_out*, when given, receives the exact bytes that were parsed (``None``
    for no file), so a caller comparing the file later compares against this
    read and not a second one a concurrent write could land before.

    *_set_aside_out*, when given, receives ``True`` once the file is copied aside, so
    the caller holds the write if the file changes before it lands.
    """
    # Where a spec is built from defaults, an ``agent.json`` that cannot be read raises
    # :class:`CrewConfigUnreadable` (:func:`build_agent_config`), before any copy is
    # kept, so that rebuild holds. The refresh of a spec that parses takes only the
    # model from it, so a torn ``agent.json`` leaves the model as it is and does not
    # hold the refresh.
    raw = _read_existing_spec(path)
    if _raw_out is not None:
        _raw_out.append(raw)
    try:
        config = None if raw is None else loads_user_json(raw.decode("utf-8"))
    except ValueError:
        # Invalid UTF-8 (UnicodeDecodeError) or invalid JSON: the file was
        # read and is damaged, so the rebuild starts from defaults once it is kept.
        config = None
    if not isinstance(config, dict):
        fresh = build_agent_config(gated_off=gated_off)
        if raw is not None:
            damaged = _keep_damaged_copy(path, even_if_it_parses=False, raw=raw)
            if _set_aside_out is not None:
                _set_aside_out.append(True)
            logger.warning(
                "Agent config %s is not a JSON object; kept it as %s and rebuilding "
                "it from defaults",
                path,
                damaged,
            )
        return fresh, True
    try:
        _refresh_dynamic_fields(config, gated_off=gated_off)
    except (AttributeError, TypeError, RuntimeError) as exc:
        fresh = build_agent_config(gated_off=gated_off)
        kept = _keep_damaged_copy(path, even_if_it_parses=True, raw=raw)
        if _set_aside_out is not None:
            _set_aside_out.append(True)
        # The refresh may have changed *config* before it raised: start again from
        # the bytes that were read (they parsed as an object above).
        original = loads_user_json(raw.decode("utf-8")) if raw is not None else {}
        # A field whose type is not the one the defaults give it (``"model": [...]``,
        # ``"mcpServers": null``, a ``tools`` list holding an object) takes the default; every other field is kept as
        # the person wrote it, and a field they left out stays out. A spec that
        # still cannot be refreshed -- a malformed always-on Kiro Crew server, say --
        # is rebuilt from defaults, which is what restores that server.
        salvaged = {
            key: fresh[key] if key in fresh and not _same_shape(key, value, fresh[key]) else value
            for key, value in original.items()
        }
        for key in _TOOL_NAME_LISTS:
            # The refresh and the shared-server sync treat these as lists of names: a
            # kept ``"*"`` becomes ``["*"]``, and an item that is not a name is dropped
            # rather than trading the person's narrowed list for the default.
            names = salvaged.get(key)
            if names == "*":
                salvaged[key] = ["*"]
            elif isinstance(names, list):
                salvaged[key] = [item for item in names if isinstance(item, str)]
        try:
            _refresh_dynamic_fields(salvaged, gated_off=gated_off)
        except (AttributeError, TypeError, RuntimeError):
            logger.error(
                "Refresh failed, rebuilding from defaults: %s; the old file is kept as %s",
                exc,
                kept,
            )
            # Built again: the refresh above may have changed what *fresh* holds.
            return build_agent_config(gated_off=gated_off), True
        logger.error(
            "Refresh failed: %s; reset the wrongly typed fields of %s to their defaults "
            "and kept the old file as %s",
            exc,
            path,
            kept,
        )
        return salvaged, False
    return config, False


#: The fields whose items are tool names, so every item must be a string. Other lists
#: hold mixed items by design (``resources`` takes URI strings and ``knowledgeBase``
#: objects), so only their outer type is compared.
_TOOL_NAME_LISTS = frozenset({"tools", "allowedTools"})


def _same_shape(key: str, value: object, default: object) -> bool:
    """Whether *value* is a form its field takes: *default*'s type, or for a tool-name
    field a list (its non-string items are dropped by the caller) whatever *default* is,
    and for ``tools`` the scalar ``"*"`` (every tool).
    """
    if key in _TOOL_NAME_LISTS:
        return isinstance(value, list) or (key == "tools" and value == "*")
    return type(value) is type(default)


def _keep_damaged_copy(path: Path, *, even_if_it_parses: bool, raw: bytes | None = None) -> Path:
    """Copy the main spec at *path* aside before the rebuild writes over it.

    A symlink (a dotfiles link) is copied from its target like a plain spec, and
    only when its target still holds *raw*, the bytes the rebuild read
    (:func:`_set_aside_damaged_main_spec`). What the link held is then carried
    into the new spec as a plain file's would be, as every refresh of a linked
    spec that parses already does.

    Raises :class:`_AgentSpecUnreadable` when no copy can be made (a spec that is
    not a plain file in the agents directory, one the hardened reader refuses):
    the rebuild then holds and leaves the file as it is, because writing over a
    file nobody kept would lose it.
    """
    try:
        kept = _set_aside_damaged_main_spec(
            # A link can be repointed between reads; a plain file is checked later
            # (``_carry_concurrent_spec_edits``).
            path,
            even_if_it_parses=even_if_it_parses,
            expected=raw if path.is_symlink() else None,
        )
    except OSError as exc:
        raise _AgentSpecUnreadable(f"no copy of {path} could be written: {exc}") from exc
    if kept is None:
        raise _AgentSpecUnreadable(f"no copy of {path} could be kept before rebuilding it")
    return kept


def migrate_agent_specs() -> int:
    """Strip Kiro Crew bookkeeping keys from kiro agent specs into the sidecar.

    kiro-cli validates ``~/.kiro/agents/*.json`` with ``deny_unknown_fields``
    and rejects the entire spec on any unknown field (``model_managed`` /
    ``cc_model``), then silently falls back to the default agent. This lifts
    those values into ``agent_state`` and removes them from each spec so every
    agent loads. Idempotent and cheap (a handful of small JSON files); safe to
    run on every gateway start. Returns the number of spec files cleaned.
    """
    from kiro_crew import spec_rebuild_memo  # noqa: PLC0415 - rebuild path
    from kiro_crew.gate_walk import one_walk  # noqa: PLC0415 - not a facade name

    agents_dir = kiro_agents_dir_path()
    if not agents_dir.is_dir():
        return 0
    cleaned = 0
    bookkeeping = ("model_managed", "cc_model")

    def screened_spec(spec_path: Path) -> dict | None:
        # This read is followed by a rewrite, so the hardened reader's
        # sensitive-target refusal is not sufficient on its own: refuse every
        # symlink, escape and sensitive path before reading to prevent copy-out.
        if not _spec_path_is_safe(spec_path, agents_dir):
            return None
        # Taken before the read, so a write landing during it is not kept under it.
        read_as = spec_rebuild_memo.file_identity(spec_path)
        # The hardened reader (size cap, AppleDouble/sensitive-symlink and
        # non-object refusal). This pass also WRITES below, and a spec the reader
        # refuses is skipped, never rewritten.
        data = _read_agent_spec(
            spec_path,
            operation="migrate_agent_specs",
            source="unknown",
        )
        if data is None:
            return None
        # For migrate_relocated_skill_uris, which asks every spec next.
        spec_rebuild_memo.note_skill_uris(spec_path, read_as, data)
        return data if any(key in data for key in bookkeeping) else None

    # JSON only, deliberately: this is a rewrite pass, and a markdown spec is
    # never rewritten by Kiro Crew. A bookkeeping key in a markdown
    # frontmatter is the author's to remove.
    specs = sorted(agents_dir.glob("*.json"))
    # The walk only reads. A spec to rewrite, none on an ordinary start, is screened and
    # read again outside it, right before its write.
    with one_walk():
        to_clean = [
            spec_path
            for spec_path in specs
            if not spec_rebuild_memo.holds_none_of(spec_path, bookkeeping)
            and screened_spec(spec_path) is not None
        ]
    for spec_path in to_clean:
        data = screened_spec(spec_path)
        if data is None:
            continue
        name = data.get("name") or spec_path.stem
        agent_state.lift_and_strip_bookkeeping(data, name)
        try:
            _atomic_json_write(spec_path, data)
            cleaned += 1
        except OSError as exc:
            logger.warning("Could not rewrite cleaned agent spec %s: %s", spec_path, exc)
    if cleaned:
        logger.info(
            "Cleaned %d kiro agent spec(s) of KiroCrew bookkeeping keys", cleaned  # brand-ok
        )
    return cleaned


def _relocated_skill_uri(uri: str, moves: dict[Path, Path]) -> str | None:
    """The new ``skill://`` URI for *uri* when it names a relocated skill, else ``None``.

    Only a ``~/`` or absolute URI is matched: a workspace-relative one points into
    a project tree, never at the builtin skills home. The rewrite keeps the URI's
    form, so a ``~/`` mapping stays portable across machines.
    """
    if not uri.startswith(SKILL_URI_PREFIX):
        return None
    raw = uri[len(SKILL_URI_PREFIX) :]
    home_form = raw.startswith("~/")
    if home_form:
        path = Path.home() / raw[2:]
    elif Path(raw).is_absolute():
        path = Path(raw)
    else:
        return None
    new = moves.get(Path(os.path.normpath(path)))
    if new is None:
        return None
    if home_form:
        try:
            return f"{SKILL_URI_PREFIX}~/{new.relative_to(Path.home()).as_posix()}"
        except ValueError:
            pass
    return f"{SKILL_URI_PREFIX}{new.as_posix()}"


def migrate_relocated_skill_uris() -> int:
    """Point agent specs that map a relocated builtin skill at its new path.

    A builtin skill that moves (``skills._RELOCATED_SKILLS``) leaves its old
    ``SKILL.md`` quarantined, so an agent spec that maps the old path by
    ``skill://`` would silently load nothing. This rewrites each such resource to
    the new path, in place and in order, and drops it instead when the spec
    already maps the new path. A move counts only once the new ``SKILL.md`` is
    installed and the old one is gone, so a mapping is never pointed at a file
    that does not exist, and a skill still loadable at its old path keeps its
    mapping. Idempotent and safe to run on every rebuild. Inside a rebuild, a spec
    :func:`migrate_agent_specs` just read is skipped without a second read when none of
    the skills it maps has moved and the file is still that one; every spec this pass
    rewrites is read here, under the lock. Returns the number of spec files rewritten.
    """
    from kiro_crew import spec_rebuild_memo  # noqa: PLC0415 - rebuild path
    from kiro_crew.skills import _RELOCATED_SKILLS, skills_dir  # noqa: PLC0415

    agents_dir = kiro_agents_dir_path()
    if not agents_dir.is_dir():
        return 0
    base = skills_dir()
    moves: dict[Path, Path] = {}
    for old_name, new_name in _RELOCATED_SKILLS.items():
        old_md = base / old_name / "SKILL.md"
        new_md = base / new_name / "SKILL.md"
        if new_md.is_file() and not old_md.exists():
            moves[Path(os.path.normpath(old_md))] = new_md
    if not moves:
        return 0
    rewritten = 0
    # The dashboard's spec PATCH holds this lock too, and the read sits INSIDE it:
    # a snapshot taken before a concurrent PATCH saved would otherwise be
    # written back over that edit.
    try:
        with agents_spec_lock(agents_dir):
            # JSON only, for the same reason as migrate_agent_specs: a markdown spec is
            # never rewritten by Kiro Crew.
            for spec_path in sorted(agents_dir.glob("*.json")):
                known = spec_rebuild_memo.known_skill_uris(spec_path)
                if known is not None and not any(_relocated_skill_uri(u, moves) for u in known):
                    continue
                if not _spec_path_is_safe(spec_path, agents_dir):
                    continue
                data = _read_agent_spec(
                    spec_path,
                    operation="migrate_relocated_skill_uris",
                    source="unknown",
                )
                if data is None:
                    continue
                name = data.get("name") or spec_path.stem
                resources = data.get("resources")
                if not isinstance(resources, list):
                    continue
                present = {r for r in resources if isinstance(r, str)}
                updated: list[object] = []
                changed = False
                for resource in resources:
                    new_uri = (
                        _relocated_skill_uri(resource, moves) if isinstance(resource, str) else None
                    )
                    if new_uri is None:
                        updated.append(resource)
                        continue
                    changed = True
                    if new_uri not in present:
                        updated.append(new_uri)
                        present.add(new_uri)
                if not changed:
                    continue
                # Asked only for a spec this pass would rewrite: each answer reads
                # the whole capability sidecar, and a spec with nothing to move is
                # left alone either way.
                try:
                    enrolled = agent_state.get_capabilities(str(name)) is not None
                except (ValueError, OSError):
                    enrolled = True
                if enrolled:
                    # An enrolled member's spec is a saved generation whose
                    # digest its capability intent records; rewriting it in
                    # place would make reconcile refuse new sessions. It is
                    # left for a re-save in Capabilities.
                    continue
                # The skill-URI migration is a managed WRITER of this spec. For the
                # dashboard-author stem, decide ownership from the PRE-rewrite bytes and renew
                # the digest after the write only when they were our confirmed managed write
                # -- otherwise the installer would read its own migrated spec as foreign and
                # stop re-filtering its grants against a tightened ceiling. A user file (no
                # recorded digest) is never stamped. ``worker_agent`` is the module global
                # bound by the core's tail import, resolved at call time.
                pre_migration_confirmed = (
                    str(name) == worker_agent._MANAGED_OWNED_NAME
                    and spec_path.stem == (worker_agent._MANAGED_OWNED_NAME)
                    and worker_agent._is_confirmed_managed_dashboard_author(data)
                )
                pre_migration_digest = (
                    worker_agent.dashboard_author_ownership_digest(data)
                    if pre_migration_confirmed
                    else None
                )
                data["resources"] = updated
                try:
                    if pre_migration_confirmed:
                        # Two-phase: keep the current on-disk digest in the finalized slot,
                        # record the migrated bytes' digest as pending, write, finalize -- so
                        # an interruption leaves the file matching a recorded slot.
                        agent_state.begin_managed_write(
                            spec_path.stem,
                            worker_agent.dashboard_author_ownership_digest(data),
                            current=pre_migration_digest,
                        )
                        _atomic_json_write(spec_path, data)
                        agent_state.finalize_managed_write(spec_path.stem)
                    else:
                        _atomic_json_write(spec_path, data)
                    rewritten += 1
                except OSError as exc:
                    logger.warning(
                        "Could not rewrite relocated skill mapping in %s: %s", spec_path, exc
                    )
    except OSError:
        # The lock already logged why it could not be taken; try again on
        # the next rebuild rather than write unserialized.
        return rewritten
    if rewritten:
        logger.info("Pointed %d agent spec(s) at relocated builtin skills", rewritten)
    return rewritten


def clear_model_pin(config: MutableMapping[str, object], name: str) -> None:
    """Drop *config*'s ``model`` pin and resume tracking the shipped default.

    The in-place half of "return this agent to the default model", shared by
    every caller that offers it, so the dashboard's Agent Templates editor and
    the CLI cannot drift on what clearing a model means (the same reason
    :func:`agent_state.lift_and_strip_bookkeeping` is one helper the spec writers share).
    The caller persists *config* itself.

    Deliberately the ONLY way a spec's ``model`` becomes managed after install:
    ownership cannot be inferred from a spec's value, because a model an older
    build's propagation wrote and one the user typed in by hand are identical on
    disk. So this is driven by an explicit user action -- clearing the model in
    the editor, or ``kirocrew agent reset-model`` -- and never by a heuristic
    running behind the user's back on refresh.

    Ordering is benign in both directions: if the sidecar write lands and the
    caller's spec write does not, the next refresh resolves the still-pinned
    spec to the shipped default, which is what the user asked for; if the spec
    write lands and the sidecar write does not, the pin is gone and the resolver
    falls through to the global.
    """
    config.pop("model", None)
    agent_state.set_model_managed(name, True)


def reset_agent_model(name: str) -> tuple[Path, str]:
    """Clear *name*'s spec model pin on disk; return (spec path, previous model).

    The explicit, narrow counterpart to ``kirocrew setup --clean``, which also
    resumes default-model tracking but regenerates the whole spec and discards
    every user customization with it. Raises ``FileNotFoundError`` when the
    agent has no user-level spec.
    """
    spec_path = agent_spec_path(name)
    if spec_path is None:
        raise FileNotFoundError(f"no kiro agent spec for {name!r} in {kiro_agents_dir_path()}")
    if is_markdown_spec(spec_path):
        # A markdown spec is one hand-authored document; serializing a JSON
        # object over it would destroy the prompt and every field this
        # writer does not model. The pin is edited in the frontmatter.
        raise ValueError(
            f"agent {name!r} is defined in markdown ({spec_path}); edit its frontmatter "
            f"'model' field directly -- Kiro Crew does not rewrite markdown agent specs"
        )
    conflict = _conflicting_spec_for(name, spec_path, kiro_agents_dir_path())
    if conflict is not None:
        raise ValueError(
            f"two specs claim {name!r}: {str(spec_path)!r} declares it, and {str(conflict)!r} "
            f"carries the filename. The runtime accepts either, in unordered directory order, "
            f"so which one is live is undefined -- rename or remove one before resetting."
        )
    # The COMPLETE read-modify-write sits under the shared spec lock, and the
    # spec is read INSIDE it: a pre-lock snapshot can go stale against a
    # concurrent fork refresh, and writing it back would re-persist the very
    # allowedTools/autoApprove grants the refresh's governance pass just
    # stripped — while the refresh reports success.
    with agents_spec_lock(kiro_agents_dir_path()):
        from kiro_crew.agent_capabilities import require_unmanaged_template

        require_unmanaged_template(name)
        try:
            data = _read_spec_capped(spec_path)
        except (OSError, ValueError) as exc:
            raise FileNotFoundError(f"could not read agent spec {spec_path}: {exc}") from exc
        if not isinstance(data, dict):
            raise FileNotFoundError(f"agent spec {spec_path} is not readable as a JSON object")
        # Snapshot the PRE-edit bytes to decide ownership BEFORE this writer mutates them:
        # the digest is renewed below only when the file WAS already our confirmed managed
        # write, never for a user file at the once-user-creatable stem.
        pre_write_confirmed = name == worker_agent._MANAGED_OWNED_NAME and (
            worker_agent._is_confirmed_managed_dashboard_author(data)
        )
        # Digest of the CURRENT on-disk bytes (pre-edit), captured before mutation so
        # ``begin_managed_write`` can keep the file confirmable if this write is interrupted.
        pre_write_digest = (
            worker_agent.dashboard_author_ownership_digest(data) if pre_write_confirmed else None
        )
        previous = data.get("model") or ""
        clear_model_pin(data, name)
        # Same strip every spec writer runs: kiro-cli validates with
        # deny_unknown_fields and drops the whole agent on an unknown key.
        agent_state.lift_and_strip_bookkeeping(data, name)
        # An authorized reset of the managed dashboard-author spec legitimately rewrites its
        # bytes. Ownership is the installer-recorded DIGEST, renewed ONLY when the PRE-edit
        # content was already our confirmed managed write (``pre_write_confirmed``) -- a user
        # file at the stem is never stamped. Two-phase so a crash cannot leave bytes and
        # record out of step: record the new bytes' digest as pending, write, finalize.
        if pre_write_confirmed:
            agent_state.begin_managed_write(
                name, worker_agent.dashboard_author_ownership_digest(data), current=pre_write_digest
            )
            _atomic_json_write(spec_path, data)
            agent_state.finalize_managed_write(name)
        else:
            _atomic_json_write(spec_path, data)
    return spec_path, str(previous)


def repair_agent_configs() -> None:
    """Remove legacy Kiro Crew hook keys from agent configs owned by Kiro Crew."""
    _sanitize_agent_hooks()


_hooks_sanitized_mtimes: dict[str, float] = {}


def _sanitize_agent_hooks() -> None:
    """Remove legacy Kiro Crew hook keys from agent configs owned by Kiro Crew.

    Kiro-cli rejects unknown variants in the ``hooks`` field (e.g.
    ``auto_approve_tools``), causing it to silently fall back to the
    default agent — losing kirocrew-core, kirocrew-cron.

    Auto-repairs configs carrying keys Kiro Crew wrote in prior versions. Files
    outside :data:`OWNED_KIRO_AGENT_FILES` and unrecognized hook keys are left
    untouched because Kiro Crew does not own their schema or contents.
    """
    agents_dir = kiro_agents_dir_path()
    for filename in OWNED_KIRO_AGENT_FILES:
        f = agents_dir / filename
        # Refuse a symlink or out-of-dir resolution BEFORE touching the file: the sweep
        # reads every owned name, and following a link at an owned stem (e.g. one planted at
        # kirocrew-dashboard-author.json pointing at ~/.docker/config.json) would read a
        # file outside the agents dir. ``_spec_path_is_safe`` is the same no-follow fence the
        # install and reset paths use; an absent file simply is not safe-and-present, so it
        # is skipped here as before.
        if not os.path.lexists(f) or not _spec_path_is_safe(f, agents_dir):
            continue
        try:
            mtime = f.stat().st_mtime
        except OSError:
            continue
        if _hooks_sanitized_mtimes.get(str(f)) == mtime:
            continue
        # Capped, no-follow read (the hardened spec reader) rather than ``_load_json``,
        # which follows symlinks and is uncapped: a sweep over owned names must never slurp
        # or launder a file the reader may not open.
        data = _read_spec_capped(f)
        if not data:
            continue
        hooks = data.get("hooks")
        if not isinstance(hooks, dict):
            _hooks_sanitized_mtimes[str(f)] = mtime
            continue
        removed_keys = [key for key in hooks if key in kiro_hooks._LEGACY_KIROCREW_HOOK_KEYS]
        if not removed_keys:
            _hooks_sanitized_mtimes[str(f)] = mtime
            continue
        # Decide ownership from the PRE-sweep bytes: the digest is renewed below only when
        # the file as READ already reproduced the recorded digest, i.e. it was our confirmed
        # managed write. Keying on "a digest exists" (a stale record from a managed install
        # the user later replaced at the stem) would stamp the user's swept bytes as managed
        # and let the next rebuild overwrite them. ``worker_agent`` is a module global bound
        # by ``kiro_crew.agent``'s tail import (like ``kiro_hooks`` above), resolved at
        # call time.
        stem = filename.removesuffix(".json")
        pre_sweep_confirmed = stem == worker_agent._MANAGED_OWNED_NAME and (
            worker_agent._is_confirmed_managed_dashboard_author(data)
        )
        pre_sweep_digest = (
            worker_agent.dashboard_author_ownership_digest(data) if pre_sweep_confirmed else None
        )
        data["hooks"] = {
            key: value
            for key, value in hooks.items()
            if key not in kiro_hooks._LEGACY_KIROCREW_HOOK_KEYS
        }
        # The sweep changes the bytes the ownership digest was recorded against. Renew it to
        # match -- but ONLY when the pre-sweep file was already our confirmed managed write
        # (``pre_sweep_confirmed``); a user file is never stamped. Two-phase so a crash leaves
        # bytes and record in step: record the swept bytes' digest as pending, write, finalize.
        if pre_sweep_confirmed:
            agent_state.begin_managed_write(
                stem, worker_agent.dashboard_author_ownership_digest(data), current=pre_sweep_digest
            )
            _atomic_json_write(f, data)
            agent_state.finalize_managed_write(stem)
        else:
            _atomic_json_write(f, data)
        _hooks_sanitized_mtimes[str(f)] = f.stat().st_mtime
        logger.info("Removed legacy Kiro Crew hook keys %s from %s", removed_keys, f.name)
        sel().log_api_access(
            caller="system",
            operation="sanitize_agent_hooks",
            outcome="ok",
            source="agent",
            resources=f"{f.name}: removed {removed_keys}",
        )
