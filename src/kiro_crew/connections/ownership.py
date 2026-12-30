"""The Disconnect ownership oracle: who owns an MCP entry and its grant.

Kept apart from ``kiro_crew.dashboard.handlers.connections`` so the
destructive-decision logic — the spec census, the entry/grant identity
judgement, and the single-lock purge-and-revoke transaction — is owned and
evolved apart from the HTTP layer. The handler keeps the route-facing concerns
(auth, body parsing, mint teardown, reading the open project directories off
dashboard slot state, audit, response shape) and calls
:func:`remove_provider_entry` with that snapshot, so nothing in this module
touches dashboard state.

The public names are deliberately NOT re-exported from
``kiro_crew.connections.__init__``: a package-level re-export would put this
module on the import path of every ``from kiro_crew.connections import …``,
and the census helpers are collaborators of one destructive endpoint, not
package API. Import them from this module directly.

The docstrings and comments below carry the safety reasoning behind this code.
The behavior is pinned by ``test/test_connections_disconnect.py``: the census
helpers directly, the judge and transaction through the disconnect endpoint.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from kiro_crew import agent as agent_mod
from kiro_crew.agent import SharedAgentHomeRefused
from kiro_crew.agent_files import AGENT_FILENAME, WORKER_AGENT_FILENAME
from kiro_crew.agent_spec_format import (
    NATIVE_SKILL_ALIAS_PREFIX,
    is_agent_spec_name,
    is_markdown_spec,
    opens_frontmatter_fence,
    parse_agent_spec_text,
)
from kiro_crew.platform import PlatformCompositionError

logger = logging.getLogger(__name__)

_MIRROR_PREFIX = "mirror:"
_DEFAULT_AGENT = Path(AGENT_FILENAME).stem
_WORKER_AGENT = Path(WORKER_AGENT_FILENAME).stem


def _is_crew_worker_spec(path: Path) -> bool:
    """Whether the worker spec at *path* is one its installer wrote and would rewrite."""
    spec = json.loads(path.read_text(encoding="utf-8"))
    return isinstance(spec, dict) and agent_mod._foreign_worker_spec_reason(spec) is None


def _is_mirror_spec(path: Path) -> bool:
    """Whether the agent spec at *path* reflects only what this Disconnect clears.

    A mirror is an entry the transaction removes or re-derives from the purged
    default agent, so it can never keep a grant alive on its own:

    * ``kirocrew.json``, which ``_purge_server_config`` strips and
      ``rebuild_agent_config`` writes again;
    * the worker spec, which that rebuild derives from the default agent again, and
      only when its installer would accept it (``_foreign_worker_spec_reason``): a
      file at the name that the installer did not write survives untouched;
    * a ``kirocrew-skill-view-*.json`` view whose ownership record binds the file
      as it is now and names the default agent, re-projected from it by the next
      session. A record that outlived its file proves nothing about a spec someone
      wrote at the same name later, so that spec is a sharer;
    * such a view whose record names the worker, while the worker spec beside it is
      one its installer wrote (the same ``_foreign_worker_spec_reason`` test): the
      worker is re-derived from the default agent, and its view from the worker.

    Every other spec is a sharer, the other ``OWNED_KIRO_AGENT_FILES`` included:
    their installers keep an entry from an ``agent.json`` override or a customized
    copy that the purge never edits. Anything that cannot be confirmed (an
    unreadable file, no recorded source, a check that raises) is a sharer, the
    census's fail-closed reading.
    """
    name = path.name
    try:
        if name == AGENT_FILENAME:
            return True
        if name == WORKER_AGENT_FILENAME:
            return _is_crew_worker_spec(path)
        if name.startswith(NATIVE_SKILL_ALIAS_PREFIX):
            from kiro_crew.agent_sdk.drivers.acp_skill_views import skill_view_owned_source

            source = skill_view_owned_source(path)
            if source == _WORKER_AGENT:
                return _is_crew_worker_spec(path.parent / WORKER_AGENT_FILENAME)
            return source == _DEFAULT_AGENT
    except Exception:
        logger.debug("could not confirm %s is a Kiro Crew render", path, exc_info=True)
    return False


# Never a sha256 hexdigest and never None, so the comparisons that read it cannot
# confuse it with either real answer of :func:`_module_artifact_key`.
_UNPROVABLE = "\x00unprovable-url"
_PROVABLE_HOST = re.compile(r"[a-z0-9._-]+")
_PROVABLE_PATH = re.compile(r"[\x21-\x7e]*")
# A backslash anywhere, or "." / ".." as a whole path segment -- shapes WHATWG
# rewrites before hashing while urlsplit keeps them verbatim. See
# :func:`_module_artifact_key`.
_URL_DOT_SEGMENT_RE = re.compile(r"\\|(?:\A|/)\.\.?(?:/|\Z)")


def _module_artifact_key(url: object) -> str | None:
    """``grant_key`` of a validated URL, ``None`` when the pair provably is not
    ours, or ``_UNPROVABLE`` when equality can be neither proven nor refuted.

    The module-level home of the Disconnect judge's own ``_artifact_key`` (which
    delegates here), so the destructive revoke and the read-only
    :func:`grant_sharers_map` share ONE definition of grant identity rather than two
    that can drift. Pure and byte-for-byte identical to the closure it replaced:
    the string screened is the string hashed, equality is asserted only inside
    the PROVABLE set (lowercase-ASCII LDH host, printable-ASCII path free of
    ``%``, backslashes and dot-segments, no scheme-default port spelled out)
    where urlsplit and kiro-cli's WHATWG parser serialize identically, and
    outside it the answer is ``_UNPROVABLE`` so the caller fails closed.
    """
    from kiro_crew.connections.tool_aliases import normalized_endpoint
    from kiro_crew.mcp_grant import grant_key

    if not isinstance(url, str):
        return None
    candidate = url.strip()
    if normalized_endpoint(candidate) is None:
        return None
    parts = urlsplit(candidate)
    host = (parts.hostname or "").lower()
    path = parts.path or "/"
    provable = (
        _PROVABLE_HOST.fullmatch(host) is not None
        and _PROVABLE_PATH.fullmatch(path) is not None
        and "%" not in path
        and _URL_DOT_SEGMENT_RE.search(path) is None
        and not (parts.scheme.lower() == "http" and parts.port == 80)
    )
    if not provable:
        return _UNPROVABLE
    try:
        return grant_key(candidate)
    except ValueError:
        # UnicodeError (IDNA) is a ValueError; nothing else in grant_key
        # raises it for a screened provable-charset string.
        return None


def is_scope_label(label: str) -> bool:
    """Whether ``label`` names an mcp.json scope the purge can be restricted to.

    Agent specs (``agent:``) are the user's own files and mirrors (``mirror:``)
    are stripped by the purge unconditionally, so neither is a scope name.
    """
    return not label.startswith(("agent:", _MIRROR_PREFIX))


def _census_source_name(label: str) -> str:
    """A census label as something to SHOW the user.

    Only the ``agent:`` prefix comes off: what remains is a spec filename or, for a
    project source, its full path -- a place the user can go and look. Scope names
    (``kirocrew``, the edition's extra scopes) and ``mirror:`` labels are left
    verbatim, because they name a Kiro Crew-managed source rather than a file the
    user wrote, and stripping their prefix would make them read like one.
    """
    return label[len("agent:") :] if label.startswith("agent:") else label


@dataclass(frozen=True)
class DisconnectScope:
    """What one Disconnect did, decided and acted on inside a single lock."""

    # Whether the configured entry is actually GONE. False when no scope configured
    # it and false when the purge was refused, because both end with the file in the
    # state the caller asked to change -- and the dashboard renders this as "removed".
    entry_removed: bool
    grant_shared_with: tuple[str, ...]
    grant_removed: tuple[str, ...]
    census_incomplete: bool
    # The sources the census could not READ, ready to show. ``census_incomplete``
    # is the same fact as a boolean, but a card that says "fix the unreadable file"
    # while naming no file asks for a repair the user cannot locate. Only the
    # unreadable SOURCES land here: the other half of ``census_incomplete`` is an
    # entry whose URL could not be safely compared, which names no file at all, so
    # this stays empty there rather than pointing at something innocent.
    census_unreadable: tuple[str, ...]
    # The owned pairs this Disconnect actually TRIED to unlink -- the only ones
    # worth re-stat'ing. A pair deliberately kept (a sharer, or a census gap) is
    # still on disk BY DESIGN, so re-stat'ing it would report a correct refusal as
    # a surviving artifact. Restricting the re-stat to attempts is what makes a
    # survivor unambiguously a FAILED unlink.
    attempted_urls: tuple[str, ...]
    # Whether the agent-spec rebuild after the purge confirmed a write. False when it
    # declined (this instance may not write the shared agent home) or raised: new
    # sessions may still load the entry this Disconnect removed from the config.
    agent_spec_rewritten: bool
    # The owned urls whose sign-in saved for KAS chats (Crew's grant vault) the
    # caller may remove: those no surviving entry reads it at, by the engine's own
    # identity (:func:`_kas_sign_in_split`). Not ``attempted_urls``: kiro-cli's
    # sharing proves nothing about the vault's in either direction.
    kas_sign_in_urls: tuple[str, ...]
    # What deleting those sign-ins did, done INSIDE the lock the census was taken
    # under: after release, a holder added at once would have its shared sign-in
    # deleted from a census that stopped describing the config.
    # ``kas_sign_ins_removed`` counts the urls whose entries were removed;
    # ``kas_sign_ins_unproven`` names those that may still be in the vault.
    kas_sign_ins_removed: int = 0
    kas_sign_ins_unproven: tuple[str, ...] = ()


def _json_spec_names(spec_dir: Path) -> list[str] | None:
    """The spec names (``*.json`` and ``*.md``) in ``spec_dir``; ``None`` when unreadable.

    Both forms: a markdown spec's ``mcpServers`` holds a grant exactly like a
    JSON spec's, and reading only ``*.json`` would count that sharer as absent
    and let a Disconnect revoke a grant it is still using.

    ``os.listdir``, not ``Path.glob``: glob SUPPRESSES scan errors (an
    executable-but-unlistable directory yields zero entries with no raise), which
    reads a hidden sharer as absent. listdir raises, and a MISSING directory is
    genuine absence -- a fresh machine has no user-level agents dir and most
    checkouts have no ``.kiro/agents`` at all, so that case must not fail closed
    or no one could ever disconnect anything.
    """
    try:
        return sorted(n for n in os.listdir(spec_dir) if is_agent_spec_name(n))
    except FileNotFoundError:
        return []
    except OSError:
        return None


def agent_spec_sources(project_dirs: tuple[Path, ...] = ()) -> list[tuple[str, Path]]:
    """Every agent spec file that can define an MCP server, each labelled.

    Custom agent configs are the census gap that let a Disconnect delete a grant
    another agent was still using. Discovery merges exactly ONE agent spec --
    ``kirocrew.json``, see :func:`mcp_discovery._load_agent_config` -- so a spec
    the user wrote by hand, or one an app materialized, is invisible to the scope
    sweep even though kiro-cli authorizes from it like any other. Its server's
    grant is the SAME artifact pair, named by the endpoint rather than by who
    configured it, so deleting ours deauthorizes theirs.

    TWO read scopes, because kiro-cli has two. ``kiro_agents_dir`` is the
    user-level one; ``project_agents_dir`` is ``<project>/.kiro/agents``, which
    kiro-cli resolves FIRST for a session launched in that checkout. A spec
    committed in the user's repo therefore holds a grant exactly like a
    hand-written user-level one, and reading only the user-level directory
    revoked it. Project specs are ordinary ``agent:`` sources: sharers that can
    block a revoke, never purge targets (nothing in Kiro Crew writes a
    version-controlled file) and never mirrors (nothing here reflects them).
    Their labels carry the full path, because two checkouts can both hold a
    ``dev.json`` and one label per file is what keeps their entries in separate
    census buckets instead of letting the first one read hide the second.

    The whole directory is globbed rather than an allowlist consulted: the point
    is the specs Kiro Crew does NOT own. Provider agent sidecars
    (``scope.agent_mcp_file``) are included for the same reason -- the purge
    strips them, so they must be able to speak for their own entries.

    The Bot folder (``mate_agents_dir``) is read too: a Bot's own file adds MCP
    servers to its workers (``mate_worker.ADDITION_KEYS``), and a worker on KAS
    reads the same saved sign-in by url as any chat. Its specs are ``agent:``
    sharers, labelled by full path so a Bot and a user-level agent of one name
    stay in separate buckets, and never purge targets: the Bot's file is the
    user's, edited on the Bot's page.
    """
    from kiro_crew.config.paths import kiro_agents_dir, mate_agents_dir, project_agents_dir
    from kiro_crew.dashboard.handlers.mcp import _extra_mcp_scopes

    sources: list[tuple[str, Path]] = []
    agents_dir = kiro_agents_dir()
    names = _json_spec_names(agents_dir)
    if names is None:
        # The directory itself is unreadable, so nothing under it can be
        # enumerated. Reported as one unreadable source rather than as "no custom
        # agents", which is the reading that deletes a grant. Returning early is
        # safe precisely because this answer already fails the whole census
        # closed: no project source could change the decision.
        return [(f"agent:{agents_dir.name}/", agents_dir)]
    # MIRROR vs USER SPEC. ``_purge_server_config`` strips the entry from the
    # rendered ``kirocrew.json`` and from every ``scope.agent_mcp_file`` itself,
    # so those entries are REFLECTIONS of the scopes this transaction is purging,
    # not independent grant holders. A hand-written agent spec is the opposite:
    # Kiro Crew never writes it, so its entry keeps its own grant and must be
    # able to block a revoke. Labelling both ``agent:`` made an ordinary
    # Disconnect count its own reflection as a sharer and never revoke anything.
    sources.extend(
        (
            f"{_MIRROR_PREFIX}{name}" if _is_mirror_spec(agents_dir / name) else f"agent:{name}",
            agents_dir / name,
        )
        for name in names
    )
    for scope in _extra_mcp_scopes():
        if scope.agent_mcp_file is not None:
            sources.append((f"{_MIRROR_PREFIX}{scope.id}", scope.agent_mcp_file))
    # The Bot folder, then each open project. Deduped against the user-level dir
    # and against each other: a project whose checkout IS the kiro home would
    # otherwise be read twice, and a repeated read under one label merges two
    # buckets, where first-definition-wins can drop the entry that would have kept
    # a grant alive.
    enumerated = {agents_dir}
    for spec_dir in (mate_agents_dir(), *(project_agents_dir(p) for p in project_dirs)):
        if spec_dir in enumerated:
            continue
        enumerated.add(spec_dir)
        spec_names = _json_spec_names(spec_dir)
        if spec_names is None:
            sources.append((f"agent:{spec_dir}/", spec_dir))
            continue
        sources.extend((f"agent:{spec_dir / name}", spec_dir / name) for name in spec_names)
    return sources


def spec_census(
    project_dirs: tuple[Path, ...] = (),
) -> tuple[dict[str, dict[str, Any]], tuple[str, ...]]:
    """Read every source that can define an MCP server: ``(specs, unreadable)``.

    ``specs`` is ``{source label: {name: spec}}`` -- the mcp.json scopes keyed by
    :func:`mcp_discovery._load_mcp_json_by_source`'s own scope names (so a caller
    can hand a subset straight back to the purge), plus one entry per agent spec
    file. ``unreadable`` names the sources that could not be read.

    ``project_dirs`` are the open projects whose ``<project>/.kiro/agents`` specs
    kiro-cli resolves ahead of the user-level directory; the default of no
    projects is honest absence, not a shortcut, because a caller with no dashboard
    state has no open checkout to read.

    Deliberately NOT ``_load_mcp_json_by_source``: that function's documented
    behaviour on an unreadable source is to warn and SKIP it, which is right for
    a view and wrong for a destructive decision -- a missing source reads as "no
    entry there", and the one entry that would have kept a grant alive is exactly
    what a skip hides. The path seam is still shared (``_mcp_sources`` plus the
    edition's ``_extra_scope_sources``), so the files scanned cannot drift from
    the ones apply and uninstall manage; only the failure handling differs.
    """
    from kiro_crew.hooks import safe_read_file
    from kiro_crew.mcp_discovery import SCOPE_KIROCREW, _extra_scope_sources, _mcp_sources
    from kiro_crew.mcp_file_save import read_settled

    specs: dict[str, dict[str, Any]] = {}
    unreadable: list[str] = []
    scope_sources = [(scope, path) for path, scope in _mcp_sources()]
    scope_sources += [(scope, path) for path, scope in _extra_scope_sources()]
    for label, path in scope_sources + agent_spec_sources(project_dirs):
        bucket = specs.setdefault(label, {})
        try:
            if label.endswith("/"):
                # An unenumerable-DIRECTORY sentinel from agent_spec_sources,
                # screened by its label rather than by a stat. A stat test is the wrong
                # screen here: a plain file sitting where the
                # agents directory belongs is ``is_file()``, so the sentinel would
                # be parsed as a document and a source whose entries are unknown
                # would read as a source that declares none.
                unreadable.append(label)
                continue
            if path.is_dir():
                # A directory sitting where a spec file should be: this source's
                # entries are unknown, and skipping it as "not a file" is exactly
                # the reading the sentinel above exists to prevent.
                unreadable.append(label)
                continue
            if not path.is_file():
                continue  # genuinely absent: no entries here, nothing hidden
            text = read_settled(path, lambda: safe_read_file(str(path)))
            if is_markdown_spec(path) and not opens_frontmatter_fence(text):
                # A markdown file with no frontmatter fence (a README, notes) is
                # not a spec: it declares nothing and hides nothing. Only a
                # FENCED document that fails to parse -- an unclosed fence
                # included -- is unknown, below.
                continue
            data = parse_agent_spec_text(text, path)
        except (OSError, ValueError):
            # PermissionError (an OSError) is what safe_read_file raises for a
            # sensitive path or a symlink race; a stalled mount and malformed
            # JSON land here too -- ``json.JSONDecodeError`` IS a ``ValueError``,
            # so naming it as well would catch nothing extra. Every one of them
            # means this source's entries are unknown, not absent.
            unreadable.append(label)
            continue
        if not isinstance(data, dict):
            # Valid JSON with the wrong shape ("[]", "null") can hide a sharer
            # just as well as unparseable bytes: entries unknown, not absent.
            unreadable.append(label)
            continue
        servers = data.get("mcpServers")
        if "mcpServers" not in data:
            continue  # a document that declares no entries
        if not isinstance(servers, dict):
            # An explicit null or non-object map is corruption, not a
            # declaration: entries unknown.
            unreadable.append(label)
            continue
        # First definition wins within a label, matching the merge semantics
        # of the shared loader for two paths mapped to one scope.
        for name, spec in servers.items():
            if isinstance(name, str):
                bucket.setdefault(name, spec)
    specs.setdefault(SCOPE_KIROCREW, {})
    return specs, tuple(sorted(set(unreadable)))


def _kas_sign_in_split(
    owned: tuple[str, ...], holders: tuple[tuple[str, object], ...]
) -> tuple[tuple[str, ...], dict[str, set[str]]]:
    """``(owned urls whose KAS saved sign-in no holder reads, holder names per kept url)``.

    The engine keys a saved sign-in by ``mcp_grant_kas.kas_connection_hash``: the
    whole url trimmed and lowercased, query kept. kiro-cli keys its pair by
    ``grant_key``: path case kept, query dropped. So an entry at ``/MCP`` holds no
    kiro-cli pair of ours yet reads our saved sign-in, and one at ``?workspace=x``
    shares our pair yet reads a sign-in of its own. *holders* are ``(name, url)``
    of the entries that survive this Disconnect. A url that is not an ASCII string
    is one the engine's hash is not mirrored for, so that holder holds every owned
    url; an entry with no url holds none. Pure.
    """
    from kiro_crew.mcp_grant_kas import kas_connection_hash

    def _identity(url: object) -> str | None:
        return kas_connection_hash(url) if isinstance(url, str) and url.isascii() else None

    every: set[str] = set()
    held: dict[str, set[str]] = {}
    for name, url in holders:
        identity = _identity(url)
        if identity is not None:
            held.setdefault(identity, set()).add(name)
        elif url is not None:
            every.add(name)
    forget: list[str] = []
    kept: dict[str, set[str]] = {}
    seen: set[str] = set()
    for url in owned:
        # A non-ASCII owned url is passed on as itself: the caller's forget then
        # answers that it cannot tell, which is reported, not kept silently.
        identity = _identity(url) or url
        if identity in seen:
            continue
        seen.add(identity)
        names = held.get(identity, set()) | every
        if names:
            kept[url] = names
        else:
            forget.append(url)
    return tuple(forget), kept


async def remove_provider_entry(
    slug: str, mcp_url: str, project_dirs: tuple[Path, ...]
) -> DisconnectScope:
    """Decide what this Disconnect owns and act on it, all under ONE lock.

    Three destructive acts share one judgement, so they share one read and one
    lock hold: which scopes' ``slug`` entry is actually this provider's, whether
    any OTHER entry shares the provider's grant ARTIFACTS, and -- only if nothing
    does -- unlinking the artifacts. Splitting them is what produced three
    separate data-loss paths:

    * a census that missed custom agent configs revoked a grant an agent outside
      Kiro Crew was authorized by (see :func:`agent_spec_sources`);
    * a purge that removed the name from EVERY scope while ownership was judged
      from the merged winner deleted a same-named entry in another scope that
      pointed somewhere else -- so the purge now names the scopes it matched
      (``_purge_server_config(scopes=...)``) and no other scope is touched;
    * a revoke that ran after the lock released deleted the grant of an entry
      added in between. Holding the MCP lock across the unlinks is the accepted
      cost of closing that: a config writer waits as long as two ``unlink`` calls
      against the user's home take, which is the same exposure every other writer
      under this lock already has.

    The two questions use DIFFERENT identity functions, because they protect
    different things. Entry identity is ``normalized_endpoint`` on name AND url --
    the pair the card matches on and the rule :mod:`kiro_crew.connections.l1_smoke`
    keeps -- so a user's same-named server at another endpoint is never purged.
    Grant identity is ``grant_key`` equality, because the artifacts being protected
    are FILES NAMED BY ``grant_key``, and the two functions disagree in both
    directions: ``normalized_endpoint`` keeps the query string and strips a
    trailing slash, ``grant_key`` drops the query and keeps the path verbatim. A
    ``?workspace=`` variant shares our artifact pair but is a different endpoint;
    a trailing-slash variant is the same endpoint but a different artifact pair.
    Testing the credential with the endpoint comparator would delete a shared
    grant in the first case and strand a live one (reported as a deliberate keep)
    in the second. The sign-in a KAS chat saved in Crew's grant vault is a third
    identity again (:func:`_kas_sign_in_split`), judged over the same holders and
    returned as ``kas_sign_in_urls`` for the caller to remove.

    The sweep reads the RAW specs, not the probe view: ``list_servers`` is a
    MERGED read that loses each row's provenance, and a user's switched-off
    server still owns its grant -- deleting it because its entry is disabled
    would force a fresh consent the moment they re-enable it. The probe view is
    unioned in so a row this census cannot parse still counts.

    FAIL CLOSED, asymmetrically, because the two acts need opposite evidence. The
    revoke needs the ABSENCE of a sharer, which an unreadable source can hide, so
    one unreadable source keeps the grant. The purge acts only on POSITIVE
    evidence -- a scope whose entry it read and matched -- so an unreadable scope
    simply is not purged, and refusing the whole request would leave the user
    unable to disconnect at all because of a file that has nothing to do with this
    provider.

    Reuses the apply path's own config-side uninstall so a Disconnect and an
    ``uninstall`` apply remove byte-identical config rather than drifting into two
    definitions of "removed". A failed agent-config rebuild is logged, not raised:
    the config write has already landed by then, so failing the request would report
    a Disconnect that did not happen.

    ``project_dirs`` is REQUIRED rather than defaulted: the census reads it to
    reach ``<project>/.kiro/agents``, and a default of "no projects" on the one
    destructive caller would let a forgotten argument narrow the census back to
    the gap this parameter exists to close, silently and only for users who have
    a project-local spec.

    One non-destructive act follows, after the lock: the warm pool is asked to
    re-arm this provider's premint, because an invalidated grant is what makes it
    warmable again and nothing else would ask. It is scheduled, never awaited --
    see :func:`kiro_crew.connections.warm.rearm_invalidated_provider` -- and only
    when NO owned artifact survived, because a half-removed pair reads as a
    definitive absence and would have the pool initiate consent over residue.
    """
    from kiro_crew.connections.endpoint_migration import retired_urls
    from kiro_crew.connections.tool_aliases import normalized_endpoint
    from kiro_crew.dashboard.handlers.mcp import (
        _get_mcp_lock,
        _offload_config_write,
        _purge_server_config,
    )
    from kiro_crew.mcp_discovery import list_servers
    from kiro_crew.mcp_grant import grant_key, revoke_local_grant, surviving_grant_artifacts
    from kiro_crew.mcp_grant_kas import kas_grant_presence

    wanted = normalized_endpoint(mcp_url)
    wanted_key = grant_key(mcp_url)

    # Module-level constants (``_UNPROVABLE``) and the artifact-key derivation now
    # live at module scope so the read-only ``grant_sharers_map`` shares this exact
    # identity rule; the local name is kept so ``_judge`` reads unchanged.
    _artifact_key = _module_artifact_key

    def _judge(configured: list, specs: dict) -> tuple[
        tuple[str, ...],
        dict[str, set[str]],
        tuple[str, ...],
        dict[str, str],
        dict[str, set[str]],
        tuple[str, ...],
        tuple[str, ...],
        tuple[tuple[str, object], ...],
        tuple[tuple[str, object], ...],
    ]:
        """``(owned scopes, sharers PER KEY, unprovable names, owned url per key,
        mirrored-slug sharers PER KEY, mirrored-slug unprovable names, every owned
        url as spelled, holders, mirrored-slug holders)``.

        The two mirrored-slug elements name the mirrored ``slug`` entries left out
        of the sharer set because the purge is expected to remove them; the caller
        folds them back in (as sharers, and as unprovable holders) when the purge is
        refused and they survive. The last three feed :func:`_kas_sign_in_split`:
        a holder is ``(name, raw url)`` of every entry the sharer test reads, and
        the mirrored-slug holders are folded in on the same refusal.

        All answers come out of the same walk over the same census, so they
        cannot be taken from two different readings of the store. Only mcp.json
        scope labels can be purged, so an agent spec contributes sharers but never
        a purge target -- Kiro Crew does not own a user's agent file.

        TWO passes, because ownership is endpoint-keyed (slash-insensitive) while
        grants are artifact-keyed (slash-sensitive): an owned entry at ``<url>/``
        holds a pair under a DIFFERENT key than the registry URL's, and revoking
        only the registry key would purge the entry while its real pair survives
        -- "Disconnected locally" over a live credential. So pass one collects
        every owned entry's provable key into ``owned_urls`` (registry key
        included), and pass two sharer-tests every non-owned entry against the
        COMPLETE owned-key set. An owned or non-owned URL outside the provable
        set lands in ``unprovable`` and the caller fails closed.

        Sharers are returned PER KEY rather than as one flag: a sharer of the
        registry pair says nothing about an owned trailing-slash pair nobody else
        uses, and collapsing them let one sharer suppress every revoke while the
        purge still removed the entries. Mirrors of the scopes being purged are
        excluded from the sharer test when the purge will run (see
        :func:`agent_spec_sources`), because the same transaction removes them.
        """
        owned: list[str] = []
        owned_urls: dict[str, str] = {wanted_key: mcp_url}
        # Raw, not keyed: spellings ``grant_key`` folds into one pair can still be
        # different KAS identities (an explicit default port, say).
        owned_spellings: list[str] = [mcp_url]
        # A URL the registry retired for this provider: its pair is this card's
        # leftover sign-in, which the startup migration leaves on disk. It takes
        # the same per-key sharer test below, so an entry that still names it --
        # in any source, an open project's spec included -- keeps it.
        for retired in retired_urls(slug):
            retired_key = _artifact_key(retired)
            if isinstance(retired_key, str) and retired_key != _UNPROVABLE:
                owned_urls.setdefault(retired_key, retired)
                owned_spellings.append(retired)
        unprovable: set[str] = set()
        others: list[tuple[str, str, object]] = []
        mirrored_slug: list[tuple[str, str, object]] = []
        # Every (name, url) the RAW census carries, with provenance. The probe view
        # is a MERGED read whose sources include the rendered agent config, so a
        # mirrored entry reappears there as a plain row with its provenance lost --
        # and judged again it can vote as an independent sharer against the very
        # pair the purge is removing. The census is authoritative; a row it already
        # represents is already judged.
        census_entries: set[tuple[str, str]] = set()

        def _collect_owned(url: object, holder: str) -> None:
            key = _artifact_key(url)
            if key == _UNPROVABLE:
                unprovable.add(holder)
            elif key is not None and isinstance(url, str):
                owned_urls.setdefault(key, url.strip())
                owned_spellings.append(url)

        for label, entries in specs.items():
            for name, spec in entries.items():
                if not isinstance(spec, dict):
                    continue
                url = spec.get("url")
                if isinstance(url, str):
                    census_entries.add((name, url.strip()))
                # Ownership FIRST, then the sharer test for everything that is
                # not ours -- including entries that carry OUR name. A `notion`
                # entry at a query variant holds the same artifact pair
                # (grant_key drops the query) while failing the endpoint test,
                # and a same-named agent-spec entry is never a purge target but
                # holds a grant like any other; an if/elif keyed on the name let
                # both fall through the census entirely.
                #
                # Only mcp.json SCOPE labels can be purge targets: an agent spec
                # is the user's file, so a same-named entry there is a SHARER and
                # falls through to `others`.
                if name == slug and is_scope_label(label):
                    candidate = url.strip() if isinstance(url, str) else url
                    if normalized_endpoint(candidate) == wanted:
                        owned.append(label)
                        _collect_owned(url, f"{label}/{name}")
                        continue
                if name == slug and label.startswith(_MIRROR_PREFIX):
                    # Deferred: whether this is a holder depends on whether the
                    # purge runs at all, which is only known after this walk.
                    mirrored_slug.append((label, name, url))
                    continue
                others.append((label, name, url))
        for server in configured:
            if server.name == slug:
                candidate = server.url.strip() if isinstance(server.url, str) else server.url
                if normalized_endpoint(candidate) == wanted:
                    _collect_owned(server.url, server.name)
                    continue  # ours; owned scopes come from the raw specs walk
            if isinstance(server.url, str) and (server.name, server.url.strip()) in census_entries:
                continue  # already judged WITH provenance in the walk above
            others.append(("probe", server.name, server.url))

        # The purge strips the entry named ``slug`` from every rendered mirror
        # (``_remove_from_agent_file(<mirror>, slug)``) -- and ONLY that name. So
        # the exclusion is per ENTRY, never per file: a mirrored ``slug`` entry is
        # not a holder once the purge runs, while a mirrored entry under any OTHER
        # name survives this transaction and must take the ordinary sharer test
        # (which is why no blanket mirror skip exists below). A mirrored ``slug``
        # entry still has to contribute its artifact key first: ownership is
        # slash-insensitive while the pair is not, so a mirrored variant spelling
        # owns a pair that would otherwise be purged and never revoked.
        purge_will_run = bool(owned)
        # Mirrored ``slug`` entries that the purge is EXPECTED to remove, keyed by
        # the artifact pair they hold. They are left out of the sharer set below
        # on the assumption the purge removes them -- but a purge REFUSED by a
        # foreign-owned agents dir leaves them on disk still holding the grant, so
        # the caller folds these back into the sharer set when the purge refused.
        #
        # The artifact key is taken for EVERY mirrored entry, not only one whose
        # endpoint equals ``wanted``: ``grant_key`` drops the query string, so a
        # mirror at ``?workspace=other`` fails the query-sensitive endpoint test
        # yet holds the SAME artifact pair -- and if the purge is refused it is a
        # surviving holder of that pair, so a revoke that skipped it would delete a
        # token the survivor still needs. ``_UNPROVABLE`` mirrors are tracked too,
        # so a refusal keeps every owned pair the census could not clear them from.
        mirror_sharers_by_key: dict[str, set[str]] = {}
        mirror_unprovable: set[str] = set()
        mirror_holders: list[tuple[str, object]] = []
        for label, name, url in mirrored_slug:
            if not purge_will_run:
                others.append((label, name, url))  # nothing purges it; a real holder
                continue
            holder = f"{label}/{name}"
            mirror_holders.append((holder, url))
            candidate = url.strip() if isinstance(url, str) else url
            if normalized_endpoint(candidate) == wanted:
                _collect_owned(url, holder)
            key = _artifact_key(url)
            if key == _UNPROVABLE:
                mirror_unprovable.add(holder)
            elif key is not None:
                # A would-be survivor of this pair if the purge is refused. Recorded
                # regardless of the endpoint test above, since the pair is keyed
                # query-insensitively.
                mirror_sharers_by_key.setdefault(key, set()).add(holder)

        sharers_by_key: dict[str, set[str]] = {}
        for label, name, url in others:
            key = _artifact_key(url)
            if key == _UNPROVABLE:
                unprovable.add(name)
            elif key is not None and key in owned_urls:
                # PER KEY, not one flat flag: a sharer of the registry pair says
                # nothing about an owned trailing-slash pair nobody else uses,
                # and one flag skipped that pair's revoke while purging its entry.
                sharers_by_key.setdefault(key, set()).add(name)
        return (
            tuple(sorted(set(owned))),
            sharers_by_key,
            tuple(sorted(unprovable)),
            owned_urls,
            mirror_sharers_by_key,
            tuple(sorted(mirror_unprovable)),
            tuple(owned_spellings),
            tuple((name, url) for _label, name, url in others),
            tuple(mirror_holders),
        )

    async with _get_mcp_lock():
        configured = await asyncio.to_thread(list_servers)
        specs, unreadable = await asyncio.to_thread(spec_census, project_dirs)
        (
            owned_scopes,
            sharers_by_key,
            unprovable,
            owned_urls,
            mirror_sharers_by_key,
            mirror_unprovable,
            owned_spellings,
            kas_holders,
            mirror_kas_holders,
        ) = _judge(configured, specs)
        census_gap = bool(unreadable or unprovable)
        shared = tuple(sorted({name for names in sharers_by_key.values() for name in names}))
        # Whether the config purge was REFUSED. The revoke below proceeds either way
        # -- a live credential is worse than a stale entry -- but a refusal means the
        # entry is still mounted, and ``entry_removed`` is what the dashboard renders
        # as "removed". Reporting the removal this transaction was not allowed to make
        # tells the operator to stop looking at the one thing still needing a fix.
        purge_refused = False
        if owned_scopes:
            # Shielded, not a bare to_thread: a cancelled request task would release
            # the MCP lock while the worker is still rewriting the store, letting a
            # concurrent purge interleave with this stale snapshot. mcp_config_files.py
            # ships this helper for exactly that, and its docstring names the hazard.
            try:
                await _offload_config_write(_purge_server_config, slug, scopes=owned_scopes)
            except SharedAgentHomeRefused:
                # The config purge is cleanup; the grant revoke below is the
                # security half of a disconnect, and it is local to this data
                # home. Letting the refusal propagate would skip the revoke and
                # leave the credential live, which is strictly worse than a
                # config entry this instance was never allowed to rewrite.
                purge_refused = True
                logger.warning(
                    "Disconnect could not purge the %r entry: another data home owns the "
                    "shared agent specs, so that entry stays until its owner rewrites it; "
                    "revoking the grant anyway",
                    slug,
                )
                # The purge was assumed to remove the mirrored ``slug`` entries, so
                # _judge left them out of the sharer set. The refusal leaves them on
                # disk still holding their grant, so a revoke that ignored them would
                # unlink the OAuth artifacts the surviving owner's server still needs
                # and deauthorize a server this disconnect was never asked to touch.
                # Fold them back in as sharers of their pairs so those pairs are kept.
                # A surviving mirror whose pair could not be proven is folded into the
                # unprovable set instead, which makes census_gap keep EVERY owned pair
                # -- the fail-safe reading when we cannot say the survivor is not a
                # holder.
                for key, holders in mirror_sharers_by_key.items():
                    sharers_by_key.setdefault(key, set()).update(holders)
                kas_holders += mirror_kas_holders
                if mirror_unprovable:
                    unprovable = tuple(sorted(set(unprovable) | set(mirror_unprovable)))
                    census_gap = True
                shared = tuple(
                    sorted({name for names in sharers_by_key.values() for name in names})
                )
        else:
            logger.info(
                "Disconnect left the %r entry alone: no scope configures it at this endpoint",
                slug,
            )
        # The KAS saved sign-in, by the engine's identity over the same holders and
        # snapshot. A census gap keeps all of it, as it keeps every native pair. A
        # holder is named only while the vault may hold what it keeps, so a machine
        # whose chats never saved one is not told a sign-in was kept for it.
        kas_urls: tuple[str, ...] = ()
        kas_kept: dict[str, set[str]] = {}
        if not census_gap:
            kas_urls, kas_kept = _kas_sign_in_split(owned_spellings, kas_holders)
        for kept_url, holders in kas_kept.items():
            if await asyncio.to_thread(kas_grant_presence, kept_url) is not False:
                shared = tuple(sorted(set(shared) | holders))
        removed: list[str] = []
        attempted: list[str] = []
        # Whether any artifact this transaction OWNS is still on disk when it ends. The
        # re-arm's gate: a partial unlink leaves an incomplete pair, and ``grant_presence``
        # answers False on either artifact being definitively absent -- a DEFINITIVE absence,
        # which is exactly what the warm scan initiates consent on. So the half-removed grant
        # would start OAuth against a provider whose residue is still there. Derived from what
        # each branch actually did rather than one sweep at the end: a branch that KEPT the
        # grant knows it without a stat, and only an attempted pair is re-read.
        residue = False
        if census_gap:
            # The gap is about the census as a whole -- an unreadable source or an
            # uncomparable URL could hide a sharer of ANY owned pair -- so every
            # pair is kept, not just the one a named sharer covers.
            logger.warning(
                "Disconnect kept %r's stored grant: no one can say it is ours alone "
                "(unreadable sources: %s; entries whose URL could not be safely "
                "compared: %s)",
                slug,
                ", ".join(unreadable) or "none",
                ", ".join(unprovable) or "none",
            )
            residue = bool(owned_urls)
        else:
            # Per owned KEY: ownership is slash-insensitive while the artifact pair
            # is not, so an owned trailing-slash variant holds its own pair, and a
            # sharer of one pair must not suppress another pair's revoke.
            for key, owned_url in owned_urls.items():
                key_sharers = sharers_by_key.get(key)
                if key_sharers:
                    # Endpoint-keyed grant, more than one entry using it. Deleting
                    # it would deauthorize a server this Disconnect was never asked
                    # to touch, and the refresh token is not recoverable locally.
                    # Silent when kiro-cli holds no pair there: nothing was kept.
                    if await asyncio.to_thread(surviving_grant_artifacts, owned_url):
                        logger.info(
                            "Disconnect kept kiro-cli's native grant for %r at %s: "
                            "%s still use it",
                            slug,
                            owned_url,
                            ", ".join(sorted(key_sharers)),
                        )
                    residue = True
                    continue
                # Shielded for the same reason the purge is, and for one more: a
                # cancellation that released the lock mid-unlink would reopen the
                # very window this transaction exists to close.
                attempted.append(owned_url)
                for label in await _offload_config_write(revoke_local_grant, owned_url):
                    if label not in removed:
                        removed.append(label)
                # STILL INSIDE the lock, unlike the handler's own survivor read: this one
                # decides whether to start an authorization, so it must not be able to
                # disagree with the unlink it is judging. A survivor here is a failed
                # unlink -- ``revoke_local_grant`` already logged it -- and the re-arm is
                # withheld until a later full revoke, or the next activation's re-stat,
                # sees a clean pair.
                if await asyncio.to_thread(surviving_grant_artifacts, owned_url):
                    residue = True

        # The KAS sign-in deletion rides the same census, so it runs here, shielded,
        # before the lock is released.
        kas_removed = 0
        kas_unproven: list[str] = []
        if kas_urls:
            from kiro_crew.connections.mint_kas import forget_kas_sign_in

            for kas_url in kas_urls:
                forgotten = await _offload_config_write(forget_kas_sign_in, kas_url)
                if forgotten is True:
                    kas_removed += 1
                elif forgotten is None:
                    kas_unproven.append(kas_url)

        # INSIDE the lock, and shielded. A post-lock rebuild snapshots the config
        # before another Disconnect's purge and can write last, resurrecting an
        # entry whose grant that other transaction just deleted -- a configured
        # provider with a dead credential, reachable with two dashboard tabs.
        # Safe to nest: this takes the ``~/.kiro/settings/mcp.lock`` sidecar while
        # rebuild_agent_config's internal lock defaults to
        # ``~/.kiro/agents/kirocrew.lock`` (apps/bridges._mcp_lock), so they are
        # different flocks and reentrancy never arises.
        try:
            from kiro_crew.agent import rebuild_agent_config_reporting
            from kiro_crew.dashboard.handlers._shared import COMPOSITION_REFUSED_LOG

            _spec_path, spec_rewritten = await _offload_config_write(rebuild_agent_config_reporting)
        except PlatformCompositionError:
            logger.error(COMPOSITION_REFUSED_LOG, f"disconnect of {slug}", exc_info=True)
            spec_rewritten = False
        except Exception:  # noqa: BLE001 — the config write already landed
            logger.warning("agent config rebuild failed after disconnect", exc_info=True)
            spec_rewritten = False
        else:
            if not spec_rewritten:
                logger.warning(
                    "agent spec was not rewritten after disconnect of %s: this instance may "
                    "not write the shared agent home",
                    slug,
                )

    # OUTSIDE the lock and awaited by nobody. This provider is warmable again precisely
    # because its stored grant is gone, and the pool only premints ahead of need -- so
    # without this its next Authorize pays a full cold mint. Scheduling is all that happens
    # here: an activation spawns a helper and negotiates OAuth, which must neither hold the
    # config lock this transaction just released nor delay the caller's answer.
    #
    # ONLY on a grant that is completely gone. A kept grant is safe on its own -- both
    # artifacts present reads as present, and the scan skips it -- but a PARTIAL unlink is
    # not: one surviving artifact reads as a definitive absence, so the scan would warm a
    # provider whose residue is still on disk and initiate consent it cannot honour. There is
    # no rush to be wrong about it either, since the next activation re-stats the pair anyway.
    if not residue:
        from kiro_crew.connections.warm import rearm_invalidated_provider

        rearm_invalidated_provider(slug)

    return DisconnectScope(
        entry_removed=bool(owned_scopes) and not purge_refused,
        grant_shared_with=shared,
        grant_removed=tuple(removed),
        census_incomplete=census_gap,
        census_unreadable=tuple(_census_source_name(label) for label in unreadable),
        attempted_urls=tuple(attempted),
        agent_spec_rewritten=spec_rewritten,
        kas_sign_in_urls=kas_urls,
        kas_sign_ins_removed=kas_removed,
        kas_sign_ins_unproven=tuple(kas_unproven),
    )


@dataclass(frozen=True)
class GrantSharing:
    """Whether a provider's stored grant is also configured by another entry.

    A READ-ONLY view of the same ownership question :func:`remove_provider_entry`
    answers destructively, so the Connections status feed can say *proactively*
    that a connection is backed by a shared OAuth grant -- without the user having
    to attempt a Disconnect to learn it from the refusal.

    ``shared_with`` names the OTHER entries that configure the same grant
    artifacts (``grant_key`` equality, the artifact-pair identity, not the
    endpoint identity -- a ``?workspace=`` variant shares the pair). Empty means
    the grant is this provider's alone, *as far as the census could see*.

    ``census_incomplete`` is why an empty ``shared_with`` must not be read as
    "definitely not shared": a source the census could not read, or an entry
    whose URL could not be safely compared, could hide a sharer. The caller is
    told so it can soften the copy ("could not confirm") rather than assert sole
    ownership on a partial read -- the same fail-closed stance the destructive
    path takes, minus the act.
    """

    shared_with: tuple[str, ...]
    census_incomplete: bool


async def grant_sharers_map(
    providers: list[tuple[str, str]], project_dirs: tuple[Path, ...] = ()
) -> dict[str, GrantSharing]:
    """Who else configures each provider's grant artifacts -- read-only, no lock, no purge.

    Reuses :func:`spec_census` and the SAME provable-key discipline
    (:func:`_module_artifact_key`, which the Disconnect judge also calls) so the
    "shared" verdict the status feed shows and the keep decision a later
    Disconnect makes come from one definition of grant identity rather than two
    that can drift. It asks the narrower question the feed needs -- is the
    REGISTRY pair shared -- not the full per-owned-key purge analysis, because
    nothing here deletes anything.

    Network-free and off the loop: the census stats the user's MCP config and
    agent spec files, either of which can sit on a network mount, matching the
    status module's invariant that no filesystem op runs on the event loop. No
    MCP lock is taken: a read cannot corrupt the store, and the honest answer for
    a config that changes mid-read is simply the snapshot it saw.

    The census reads the SAME sources no matter which provider is asked, so this
    runs it ONCE and walks the result per slug -- the status feed answers for
    every visible provider at once and must not pay N identical file scans.
    ``providers`` is ``(slug, mcp_url)`` pairs; the result is keyed by slug.
    """
    if not providers:
        return {}
    specs, unreadable = await asyncio.to_thread(spec_census, project_dirs)
    unreadable_sources = bool(unreadable)
    return {
        slug: _sharers_from_specs(slug, mcp_url, specs, unreadable_sources)
        for slug, mcp_url in providers
    }


def _sharers_from_specs(
    slug: str, mcp_url: str, specs: dict[str, dict[str, Any]], unreadable_sources: bool
) -> GrantSharing:
    """One provider's sharers from an already-read census. Pure, no I/O.

    Mirrors the destructive judge's ownership-first/sharer-second shape so the two
    cannot disagree: an entry that IS this provider at this endpoint owns the pair
    and is never its own sharer, a mirrored ``slug`` row is the owner's reflection
    the Disconnect strips in the same transaction, and every other entry whose
    provable key equals the registry key is a sharer. An entry whose URL cannot be
    safely compared sets ``census_incomplete`` -- the fail-closed stance, so an
    empty sharer set never reads as proven sole ownership.

    If THIS provider's own registry URL cannot be keyed (``grant_key`` raises on
    a malformed URL), that is this provider's problem alone: hedge it with
    ``census_incomplete`` rather than letting the exception escape and drop the
    hint for every other provider in the same feed.
    """
    from kiro_crew.connections.tool_aliases import normalized_endpoint
    from kiro_crew.mcp_grant import grant_key

    wanted = normalized_endpoint(mcp_url)
    try:
        wanted_key = grant_key(mcp_url)
    except ValueError:
        # A URL this registry entry cannot be keyed: we cannot prove who shares
        # it, so hedge THIS entry (census_incomplete) and leave the rest of the
        # feed's hints intact.
        return GrantSharing(shared_with=(), census_incomplete=True)

    sharers: set[str] = set()
    unprovable = False
    for label, entries in specs.items():
        for name, spec in entries.items():
            if not isinstance(spec, dict):
                continue
            url = spec.get("url")
            if name == slug and is_scope_label(label):
                candidate = url.strip() if isinstance(url, str) else url
                if normalized_endpoint(candidate) == wanted:
                    continue  # ours: the owner, not a sharer
            if name == slug and label.startswith(_MIRROR_PREFIX):
                # The rendered agent file / provider sidecars REFLECT the scope
                # entries above; a Disconnect strips the ``slug`` name from them in
                # the same transaction. So a mirrored ``slug`` row is the owner's
                # reflection, not an independent holder, and counting it would
                # report the grant "shared with" its own mirror.
                continue
            key = _module_artifact_key(url)
            if key == _UNPROVABLE:
                unprovable = True
            elif key is not None and key == wanted_key:
                sharers.add(name)

    return GrantSharing(
        shared_with=tuple(sorted(sharers)),
        census_incomplete=unreadable_sources or unprovable,
    )
