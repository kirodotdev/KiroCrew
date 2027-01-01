"""What one agent-spec rebuild asks once, however many specs it derives.

A rebuild derives about a dozen specs from the same base, and each derivation asks
the same questions again: may this grant skip the gate, how is a managed server
launched, what does the crew config say. :func:`one_rebuild` keeps the answers to
:data:`QUESTIONS` for that one rebuild, and nothing outlives it.

The grant answers are permission decisions, so they are kept only while what they
are derived from stands still: :func:`grant_inputs` is read when the rebuild begins
and again before each spec asks its first question
(:func:`kiro_crew.build_reuse.drop_if_moved`), and a moved ceiling, governance
profile or crew config drops every kept answer. Every spec is still filtered in
full before it is written; a repeated question is only answered from memory.

``drop_if_moved`` is called where a spec's derivation begins and where its last
governance pass begins: ``spec_build.build_agent_config``,
``auto_approve.govern_spec``, ``auto_approve.final_ceiling_pass``,
``fork_refresh._apply_governance_passes``,
``default_spec_commit.write_default_spec`` and, once for an app's agents,
``apps.bridges_agents._register_agents``; and at each read of the kept config
(``build_reuse.rebuild_config``), which some specs make before anything else. A new
spec writer that does not go through one of them calls it too.
"""

from __future__ import annotations

from collections.abc import Collection, Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path

from kiro_crew import build_reuse
from kiro_crew.agent_discovery import SKILL_URI_PREFIX
from kiro_crew.build_reuse import file_identity

#: The questions kept, by the first item of their ``build_reuse`` key. A question
#: belongs here only when :func:`grant_inputs` covers what its answer depends on, or
#: when it reads the installed Kiro Crew itself (its launcher, its engine's version),
#: which a rebuild already names in every spec it writes, or when its key carries the
#: identity of every file it was read from.
QUESTIONS = frozenset(
    {
        "governance.may_skip_gate_now",
        "managed_mcp.registry_mode",
        build_reuse.REBUILD_CONFIG,
        build_reuse.APP_RECORD,
        build_reuse.APP_MANIFEST,
        build_reuse.APP_MCP_OWNERS,
        build_reuse.AGENTS_LISTING,
        build_reuse.SHARED_MCP_NAMES,
        build_reuse.BUILTIN_SOURCES,
        "agent.mcp_invocation",
        "agent.spec_permissions_accepted",
        "agent.spec_skill_uris",
    }
)


def grant_inputs() -> object:
    """A value that changes when an answer in :data:`QUESTIONS` may have changed.

    The config files' fingerprint and the loader cache's generation, the config the
    gateway's watcher has adopted, and the governance answer generation (the ceiling
    and the profiles, the profile folder re-read first). MAY BLOCK on a few stats, as
    the rebuild that calls it does. When it cannot be read it equals nothing, so no
    answer is kept past the next check.
    """
    try:
        from kiro_crew.config import live
        from kiro_crew.config.load_memo import config_signature
        from kiro_crew.platform.governance_profiles import (
            governance_answer_generation,
            poll_profiles_fresh,
        )

        poll_profiles_fresh()
        return (config_signature(), live.snapshot(), governance_answer_generation())
    except Exception:  # noqa: BLE001 -- unknown inputs keep nothing
        return object()


@contextmanager
def one_rebuild() -> Iterator[None]:
    """Keep the answers to :data:`QUESTIONS` until this rebuild ends."""
    with build_reuse.one_rebuild(grant_inputs, QUESTIONS):
        yield


def note_skill_uris(path: Path, identity: tuple[int, ...] | None, spec: Mapping) -> None:
    """Keep the ``skill://`` resources of *spec*, read from *path* as *identity*."""
    if identity is None:
        return
    resources = spec.get("resources")
    uris = tuple(
        r
        for r in (resources if isinstance(resources, list) else ())
        if isinstance(r, str) and r.startswith(SKILL_URI_PREFIX)
    )
    build_reuse.reuse(
        ("agent.spec_skill_uris", str(path), identity),
        lambda: uris,
        weight=lambda kept: len(str(path)) + sum(map(len, kept)),
    )


def holds_none_of(path: Path, keys: Collection[str]) -> bool:
    """Whether the regular file at *path* parses to a spec with none of *keys*.

    A pass that rewrites the specs holding one of *keys* asks this first: on an ordinary
    start every spec answers yes, and the path gate is most of what looking at one costs.
    The gate decides what may be rewritten, and so copied out of the place it lies. This
    rewrites nothing, tells nobody what it read, opens no link, and keeps only the
    ``skill://`` names (:func:`note_skill_uris`). Any doubt, a link and a failed read or
    parse included, is ``False``: the pass's own full screen decides then.
    """
    from kiro_crew import hooks
    from kiro_crew.jsonl_util import open_regular_nofollow
    from kiro_crew.user_json import loads_user_json

    # Taken before the read, so a write landing during it is not kept under it.
    read_as = file_identity(path)
    try:
        with open_regular_nofollow(path, max_bytes=hooks.MAX_FILE_BYTES) as handle:
            spec = loads_user_json(handle.read().decode("utf-8"))
    except (OSError, ValueError, RecursionError):
        return False
    if not isinstance(spec, dict) or any(key in spec for key in keys):
        return False
    note_skill_uris(path, read_as, spec)
    return True


def known_skill_uris(path: Path) -> tuple[str, ...] | None:
    """What :func:`note_skill_uris` kept for *path* while it is still that file."""
    return build_reuse.kept(("agent.spec_skill_uris", str(path), file_identity(path)))
