"""Rewrite kiro agent specs so MCP servers route through the broker.

The rewriter reads ``~/.kiro/agents/*.json`` and ``*.md`` (the markdown form,
see :mod:`kiro_crew.agent_spec_format`) and writes modified JSON copies into
the overlay directory (``<config_dir>/mcp-gateway/agents/``). The overlay is
always ``<stem>.json`` whatever the source's form: ``session_servers.py`` looks
an agent's overlay up by ``<agent>.json``, and a markdown spec's servers must
be stubbed exactly like a JSON spec's or they would spawn direct, outside the
tool gate. The host
filesystem remains untouched — the broker stubs in these specs are injected
into each kiro-cli session over ACP ``session/new``, which outranks the
same-named entry in the agent spec (see ``session_servers.py``).

Servers in :data:`UNPOOLABLE_SERVERS` are left unwrapped. The set lists only
the credential vendors; the first-party servers that bind
``KIROCREW_SESSION_KEY`` stay unwrapped only because nothing lists them in the
stub allowlist.

The rewrite is fingerprint-cached: a content-signature snapshot of every input is
kept at ``<overlay_dir>/.rewrite-fingerprint``, and a boot whose inputs all
match serves the previous run's overlays (and its cached ``target_env``)
instead of re-parsing, re-resolving and re-writing everything. The prune
pass runs on both paths. Any doubt — torn file, missing output, unresolved
command — falls through to the full rewrite.
"""

from __future__ import annotations

import contextlib
import hashlib
import importlib as _importlib
import json
import logging
import os
import shutil
import sys
import sys as _sys
import tempfile
import threading
from pathlib import Path
from typing import TYPE_CHECKING, Any, Collection, Mapping

from kiro_crew import __version__, _facade_mirror, platform_compat
from kiro_crew.agent_spec_format import iter_agent_spec_files, iter_agent_spec_files_strict
from kiro_crew.atomic_write import atomic_write, replace_with_retry
from kiro_crew.env import mcp_search_path, resolved_command_casing
from kiro_crew.mcp_gateway.launch_approval import LaunchApprovals, filter_target_env
from kiro_crew.mcp_gateway.mate_overlays import (
    MATE_IDENTITY_PREFIX,
    MATE_OVERLAY_SUBDIR,
    MatePass,
    MateSources,
    drop_mate_overlays,
    establish_mate_sources,
    kept_identities,
    mate_dir_refused,
    mate_overlay_dir,
    rewrite_mate_overlays,
    with_conductor_source,
)
from kiro_crew.mcp_gateway.overlay_prune import prune_stale_json
from kiro_crew.mcp_gateway.read_limits import config_read_buffer_limit
from kiro_crew.mcp_gateway.rewriter_env import (
    _collect_target_env,
    _SidecarLedger,
    forward_declared_env_enabled,
    pool_identity_env_keys,
)
from kiro_crew.mcp_gateway.rewriter_launch import (
    _WHICH_KEY_SEP,
    _WRAPPER_MARKER,
    _WRAPPER_MARKER_LEGACY,
    _cmd_safe_command,
    _managed_control_plane_signature,
    _RewritePassNotes,
)
from kiro_crew.mcp_gateway.rewriter_overlay import (
    _kept_artifacts_vouched,
    _kept_overlay_vouched,
    _overlay_inputs_unchanged,
    _source_sig,
    _stat_sig,
    env_sidecar_dir_for_stubs,
)
from kiro_crew.mcp_gateway.rewriter_spec import (
    CREW_ADDED_KEY,
    _injectable_settings_servers,
    _note_declared,
    _rewrite_single_spec,
    crew_added_stubs,
)
from kiro_crew.user_json import loads_user_json

logger = logging.getLogger(__name__)


# Fingerprint of the last completed rewrite, stored inside the overlay dir so
# an unchanged boot can skip re-parsing every agent spec, re-resolving every
# command through ``shutil.which`` and re-writing every overlay file. The name
# deliberately has NO ``.json`` suffix: ``pathlib``'s ``glob("*.json")``
# matches dotfiles, so a ``.json``-suffixed name would be deleted by the
# stale-overlay prune pass and would make ``overlay_ready()`` report an empty
# overlay dir as ready.
_FINGERPRINT_NAME = ".rewrite-fingerprint"

# Bump when the rewrite's OUTPUT shape changes for identical inputs, so a kept
# overlay built by older logic is regenerated. The package version is in the
# fingerprint too; this is the knob for in-development changes.
# 5: stub flags ride in one STUB_FLAGS_FLAG envelope (raw metadata hidden from
# cmd.exe). The retained legacy settings overlay needs no bump: per-agent bytes
# do not depend on it, and a bump would defeat the transient-keep gate.
# 6: target commands and probes carry their on-disk Windows casing.
# 7: the wrapped command uses a cmd.exe-safe spelling (8.3 short form).
# 8: a registry-governed or muted entry passes through unwrapped, not stubbed.
# 9: a reserved kirocrew-* entry launches the managed invocation, which is
# fingerprinted as ``managed_control_plane``.
# 10: ``includeMcpJson: false`` gets no injected settings stubs.
# 11: credential vendors joined ``UNPOOLABLE_SERVERS`` (not a fingerprint input).
# 12: a reserved ``crewmate:`` agent gets no overlay; a keep that skips this
# check is refused by name after the loop.
# 13: a server a config scope mutes is not wrapped (``scope_muted``).
# 14: a settings server is injected only into an agent whose ``tools`` names it
# (one with a ``secret://`` reference gets a refusing stub in any other agent),
# and ``useLegacyMcpJson: false`` (kiro-cli's alias) also gets none.
# 15: an agent's own server is wrapped only when its ``tools`` names it.
# 16: unchanged launches inherit their pre-fold approval instead of a cached refusal.
# 17: roots-requesting servers with vault references keep their gateway stubs.
# 18: a routed name's own folder decision wins over its alias twin's.
# 19: a server that opts into the per-session label is not wrapped.
# 20: a stub for a server ``tools`` grants one tool at a time carries
# ``--granted-tools``.
# 21: a custom agent's overlay stubs the servers Crew adds to it at spawn, under
# ``CREW_ADDED_KEY``.
# 22: a source file's ``CREW_ADDED_KEY`` is dropped; each pass records the maps it
# wrote in ``_CREW_PROVENANCE_NAME``.
_FINGERPRINT_SCHEMA = 22

# The fingerprint inputs of the latest pass into each overlay directory, kept so
# a caller can read the settings a pass was built from without a second scan.
_PASS_INPUTS: dict[str, dict[str, Any]] = {}
_PASS_INPUTS_LOCK = threading.Lock()
# Bounded: scratch passes nobody reads back (launch resolution) must not pile up.
_PASS_INPUTS_MAX = 16


def take_pass_inputs(overlay_dir: Path) -> dict[str, Any] | None:
    """Pop the fingerprint inputs the latest pass into *overlay_dir* computed."""
    with _PASS_INPUTS_LOCK:
        return _PASS_INPUTS.pop(str(overlay_dir), None)


def _rewrite_inputs_fingerprint(
    *,
    source_dir: Path,
    settings_path: Path,
    overlay_dir: Path,
    socket_path: Path,
    work_dir: Path,
    sandbox_mode: str,
    approval_mode: str,
    stub_set: frozenset[str],
    pooling_enabled: bool,
    forward_env: bool,
    identity_keys: Collection[str],
    read_buffer_limit: int,
    mate_sources: dict[str, Any] | None = None,
    scope_muted: frozenset[str] = frozenset(),
    mate_source_dir: Path | None = None,
) -> dict[str, Any]:
    """Return a JSON-serializable snapshot of every input that can change
    :func:`rewrite_agents`'s output.

    Enumerated against the code, not guessed:

    * ``sources`` / ``settings`` — the parsed spec files (size+mtime+digest),
      the crewmate conductor's from *mate_source_dir* included
      (:func:`~kiro_crew.mcp_gateway.mate_overlays.with_conductor_source`).
    * ``scope_muted`` — the servers a config scope mutes, which are never
      wrapped. The crew store is not otherwise signed, so without this a mute
      saved there kept serving the stub an earlier pass wrote.
    * ``socket_path`` / ``work_dir`` — baked into stub argv and the PoolKey.
    * ``sandbox_mode`` / ``approval_mode`` / ``stub_servers`` /
      ``pooling_enabled`` — decide stub flags and which entries are shareable.
    * ``python`` records ``sys.executable``, which is baked into every overlay
      ``command``. ``python_isolation_flags`` records the effective option prefix
      the stub argv carries (``-P`` plus the optional ``-s`` derived by
      :func:`platform_compat.isolated_python_argv`), so an interpreter move, a
      user-site policy change, or a change to the stub's own interpreter
      options regenerates the overlays.
    * ``python_cmd_safe`` — the cmd.exe-safe spelling written as ``command`` on
      Windows. Toggling 8.3 name generation changes it without touching
      ``python``, and a kept overlay would launch a path that does not resolve.
    * ``path_env`` / ``pathext`` / ``path_augment`` — feed ``shutil.which`` for
      bare command names. ``path_augment`` is
      :func:`kiro_crew.env.mcp_search_path` over an empty spec PATH, which
      reads ambient state (``MISE_DATA_DIR``, ``mcp.extra_path_dirs``) that
      ``path_env`` cannot see. Directory CONTENTS are covered by the stored
      per-probe results the cache-hit path re-runs (see
      :class:`_RewritePassNotes`).
    * ``forward_declared_env`` — decides whether an env-declaring server is
      pooled at all.
    * ``pool_identity_env`` — which secret-prefixed keys are hashed into the
      PoolKey and stub argv. A stale overlay would hash the old set while
      gatewayd hashes the new one, and the coherence gate would refuse.
    * ``read_buffer_limit`` — stamped into every stub's ``--read-limit``.
    * ``schema`` / ``package`` — invalidate on rewriter logic changes.
    * ``mate_sources`` — present only on a pass that also rewrites the crewmate
      files (:mod:`kiro_crew.mcp_gateway.mate_overlays`): their folder, the
      accepted files' signatures, and whether that set was fully established.
    """
    sources: dict[str, list[Any] | None] = {
        p.name: _source_sig(p)
        for p in with_conductor_source(iter_agent_spec_files(source_dir), mate_source_dir)
    }
    extra: dict[str, Any] = {} if mate_sources is None else {"mate_sources": mate_sources}
    return {
        **extra,
        "schema": _FINGERPRINT_SCHEMA,
        "package": __version__,
        "python": sys.executable,
        # The stub argv's option prefix, ``-P`` included (see _build_stub_entry).
        "python_isolation_flags": platform_compat.isolated_python_argv("-P")[1:],
        "python_cmd_safe": _cmd_safe_command(sys.executable),
        "path_env": os.environ.get("PATH", ""),
        "pathext": os.environ.get("PATHEXT", ""),
        "path_augment": mcp_search_path(""),
        "forward_declared_env": bool(forward_env),
        "pool_identity_env": sorted(frozenset(identity_keys)),
        # Written onto every stub's argv as ``--read-limit``, so raising
        # ``mcp_gateway.read_buffer_limit_bytes`` has to regenerate the overlays.
        # Without it a kept overlay keeps handing stubs the previous ceiling and
        # the new setting silently does nothing until some unrelated input
        # changes -- the same failure mode ``pool_identity_env`` above records.
        "read_buffer_limit": int(read_buffer_limit),
        "source_dir": str(source_dir),
        "overlay_dir": str(overlay_dir),
        "socket_path": str(socket_path),
        "work_dir": str(work_dir),
        "sandbox_mode": sandbox_mode,
        "approval_mode": approval_mode,
        "stub_servers": sorted(stub_set),
        "pooling_enabled": bool(pooling_enabled),
        # The launch a stubbed reserved name is rewritten TO (schema 9). A
        # kirocrew upgrade moves it while every spec file stays byte-identical;
        # ``package`` catches the version bump, this catches a same-version
        # relocation (a reinstall to another prefix, a payload moved) as well.
        "managed_control_plane": _managed_control_plane_signature(stub_set),
        "sources": sources,
        "settings": _stat_sig(settings_path),
        "scope_muted": sorted(scope_muted),
    }


def _load_fingerprint(path: Path) -> dict[str, Any] | None:
    """Load and validate a stored fingerprint. NEVER raises: a missing,
    unreadable, torn, or malformed file returns ``None``, which callers treat
    as "do the full rewrite" — unreadable must never mean "match"."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None
    if not isinstance(data, dict):
        return None
    inputs = data.get("inputs")
    outputs = data.get("outputs")
    which = data.get("which")
    if not (isinstance(inputs, dict) and isinstance(outputs, dict) and isinstance(which, dict)):
        return None
    overlays = outputs.get("overlays")
    sidecars = outputs.get("sidecars")
    mate_overlays = outputs.get("mate_overlays", {})
    if not (
        isinstance(overlays, dict)
        and isinstance(sidecars, dict)
        and isinstance(mate_overlays, dict)
    ):
        return None

    def _valid_sig(sig: Any) -> bool:
        return (
            isinstance(sig, list)
            and len(sig) == 3
            and isinstance(sig[0], int)
            and isinstance(sig[1], int)
            and isinstance(sig[2], str)
        )

    for name, sig in (*overlays.items(), *sidecars.items(), *mate_overlays.items()):
        # Names are joined onto the overlay/sidecar dirs below; refuse
        # anything that could escape them, so a corrupted or tampered file
        # degrades to a full rewrite instead of probing arbitrary paths.
        if not isinstance(name, str) or "/" in name or "\\" in name or name in (".", ".."):
            return None
        if not _valid_sig(sig):
            return None
    if not all(
        isinstance(k, str) and _WHICH_KEY_SEP in k and isinstance(v, str) for k, v in which.items()
    ):
        return None
    return data


#: Beside the overlays: ``{agent name: digest of its CREW_ADDED_KEY map}``, written
#: by every pass (cacheable or not) and by no older release. No ``.json`` suffix,
#: so the stale-overlay prune does not take it for an overlay.
_CREW_PROVENANCE_NAME = ".crew-added-stubs"


def _crew_digest(stubs: Mapping[str, Any]) -> str:
    """A digest of *stubs* that does not depend on how the overlay file is laid out."""
    return hashlib.sha256(json.dumps(stubs, sort_keys=True).encode("utf-8")).hexdigest()


def _load_crew_provenance(overlay_dir: Path) -> dict[str, str]:
    """The stored ``{agent: digest}`` map, or ``{}`` when absent or unreadable."""
    try:
        data = json.loads((Path(overlay_dir) / _CREW_PROVENANCE_NAME).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    return {k: v for k, v in data.items() if isinstance(k, str) and isinstance(v, str)}


def vouched_crew_stubs(overlay_dir: Path, spec: Any) -> dict[str, Any]:
    """*spec*'s ``CREW_ADDED_KEY`` stubs, only when Crew's own rewrite wrote them.

    *spec* is a parsed overlay. Each pass records the digest of every agent's
    Crew-added map in :data:`_CREW_PROVENANCE_NAME`; a release older than this
    one copied unknown source keys into overlays unchanged and never wrote that
    file. So a map whose digest is not recorded for this agent (copied from an
    agent file, kept from an older pass, edited by hand) is ignored and logged,
    and the session launches those servers from its spec, as with no stub.
    """
    crew = spec.get(CREW_ADDED_KEY) if isinstance(spec, dict) else None
    if not isinstance(crew, dict) or not crew:
        return {}
    name = str(spec.get("name") or "")
    digest = _crew_digest(crew)
    if _load_crew_provenance(overlay_dir).get(name) == digest:
        return crew
    logger.warning(
        "mcp-gateway: ignoring %s in the overlay of %r: Crew's rewrite did not "
        "write it; the session launches those servers itself",
        CREW_ADDED_KEY,
        name,
    )
    return {}


def _cached_rewrite_result(
    stored: dict[str, Any],
    *,
    overlay_dir: Path,
    stubs_dir: Path,
) -> tuple[dict[str, int], dict[str, str]] | None:
    """Serve the previous rewrite's result without redoing the work.

    Returns ``None`` (caller falls through to the full rewrite) unless every
    output the previous run produced still exists WITH the size+mtime+digest it
    was recorded with — a deleted or edited overlay/sidecar must be
    regenerated, not skipped over (an edited overlay would diverge from the
    cached ``target_env``: the stub's PoolKey would hash the edited command
    while gatewayd spawns the recorded one). The previous run's
    ``shutil.which`` probes are also re-run and compared: directory contents
    are which() input the stat fingerprint cannot see, so a target binary
    removed, moved between PATH prefixes, or newly shadowed forces the full
    rewrite instead of serving a dead absolute path forever.

    On success the prune passes still run (stat-only), so a stray file in the
    overlay tree is removed exactly as on the full path.
    """
    outputs = stored["outputs"]
    overlay_sigs: dict[str, Any] = outputs["overlays"]
    sidecar_sigs: dict[str, Any] = outputs["sidecars"]
    # Crewmate overlays (``mate_overlays``): held to the same checks as the rest.
    mate_sigs: dict[str, Any] = outputs.get("mate_overlays", {})
    mate_dir = mate_overlay_dir(overlay_dir)
    if mate_dir_refused(mate_dir):
        # A linked ``mates/`` is neither stat'ed, served nor pruned through: the
        # full pass refuses it the same way and stays uncached.
        return None
    env_dir = env_sidecar_dir_for_stubs(stubs_dir)
    try:
        for name, sig in overlay_sigs.items():
            if _stat_sig(overlay_dir / name) != sig:
                return None
        for name, sig in mate_sigs.items():
            if _stat_sig(mate_dir / name) != sig:
                return None
        for name, sig in sidecar_sigs.items():
            if _stat_sig(env_dir / name) != sig:
                return None
    except OSError:
        return None

    # Re-run the recorded which() probes: a few directory stats per bare
    # command, no spec parsing. Closes the staleness gap in both directions
    # (resolved -> gone/different AND unresolved -> now-resolves).
    for key, recorded in stored["which"].items():
        bare, _, search_path = key.partition(_WHICH_KEY_SEP)
        try:
            current = resolved_command_casing(shutil.which(bare, path=search_path))
        except OSError:
            return None
        if current != recorded:
            return None

    # Re-assert owner-only protection on EVERY artifact the cached result
    # serves — a chmod / DACL edit changes no stat-or-digest signature, and
    # on Windows the file DACL (not the containing directory) is what carries
    # access. The invariant is FAIL-LOUD end to end: every call in this block
    # raises on failure, and any failure falls through to the full rewrite —
    # a lockdown that cannot be re-asserted must never be served from cache.
    # That is why ``restrict_to_owner`` (raises on both platforms) is used for
    # files rather than ``chmod_safe`` (logs-and-continues on POSIX), and why
    # the POSIX directory modes are re-applied with a raw ``os.chmod`` after
    # ``make_owner_only_dir`` (which warns-and-continues). Windows directory
    # DACLs stay best-effort inside ``make_owner_only_dir``: there the file
    # DACL is the carrier of access, and every file is fail-loud below.
    try:
        if env_dir.is_dir():
            platform_compat.make_owner_only_dir(env_dir)
            if platform_compat.IS_POSIX:
                # nosemgrep: python.lang.security.audit.insecure-file-permissions.insecure-file-permissions -- 0o700 is OWNER-ONLY, the tightest traversable mode for this credential-sidecar directory; the rule's suggested 0o644 would grant world-read and drop the execute bit a directory needs. Raw os.chmod (not make_owner_only_dir alone) because this path must FAIL LOUD into the full rewrite.  # noqa: E501
                os.chmod(env_dir, 0o700)
        protected: list[Path] = [
            *(overlay_dir / n for n in overlay_sigs),
            *(mate_dir / n for n in mate_sigs),
            *(env_dir / n for n in sidecar_sigs),
            overlay_dir / _FINGERPRINT_NAME,
        ]
        for artifact in protected:
            platform_compat.restrict_to_owner(artifact)
    except OSError:
        # The full rewrite re-creates each artifact through its own
        # protect-before-content writers, whose failure handling marks the
        # pass uncacheable.
        return None

    # The prune pass runs even when the rewrite is skipped: a deleted agent
    # spec changes the fingerprint (its file leaves the stat set) and takes the
    # full path, but a foreign file in the overlay tree does not, and must
    # still be swept.
    prune_stale_json(overlay_dir, overlay_sigs.__contains__)
    prune_stale_json(mate_dir, mate_sigs.__contains__)
    prune_stale_json(env_dir, sidecar_sigs.__contains__)

    # Reconstruct the result from the just-validated OVERLAYS rather than
    # trusting a payload stored in the fingerprint. The overlays are the
    # executable authority either way — kiro-cli sessions receive their stub
    # argv directly — so rebuilding ``target_env`` from them means the
    # fingerprint carries no command material at all: tampering with it can
    # at worst skip a rewrite, never inject a command that is not already in
    # the overlay files. Iteration is sorted by name to match the full path's
    # sorted source glob, so ``setdefault`` first-wins resolution is
    # byte-identical to a fresh rewrite.
    results: dict[str, int] = {}
    target_env: dict[str, str] = {}
    target_key_owners: dict[str, str] = {}
    # The agents first, then the crewmates, the full pass's order.
    served = [(n, overlay_dir / n) for n in sorted(overlay_sigs)] + [
        (f"{MATE_OVERLAY_SUBDIR}/{n}", mate_dir / n) for n in sorted(mate_sigs)
    ]
    try:
        for name, overlay_path in served:
            spec = json.loads(overlay_path.read_text(encoding="utf-8"))
            servers = spec.get("mcpServers", {}) if isinstance(spec, dict) else {}
            if not isinstance(servers, dict):
                servers = {}
            wrapped = sum(
                1
                for entry in servers.values()
                if isinstance(entry, dict)
                and (
                    entry.get(_WRAPPER_MARKER) is True or entry.get(_WRAPPER_MARKER_LEGACY) is True
                )
            )
            # In the full pass's order: the declared servers, then Crew's added ones.
            crew = spec.get(CREW_ADDED_KEY) if isinstance(spec, dict) else None
            # Served from the cache: the stored fingerprint already vouches for this file.
            crew = crew if isinstance(crew, dict) else {}
            wrapped += len(crew)
            if wrapped:
                results[name] = wrapped
            _collect_target_env(servers, target_env, target_key_owners)
            _collect_target_env(crew, target_env, target_key_owners)
    except (OSError, json.JSONDecodeError, UnicodeDecodeError):
        return None

    logger.info(
        "mcp-gateway rewriter: inputs unchanged since last rewrite — "
        "serving cached overlays (%d agent file(s), %d target env var(s), overlay=%s)",
        len(overlay_sigs),
        len(target_env),
        overlay_dir,
    )
    return results, target_env


def _store_fingerprint(
    path: Path,
    *,
    inputs: dict[str, Any],
    outputs: dict[str, Any],
    which: dict[str, str],
) -> None:
    """Persist the rewrite fingerprint atomically, protection BEFORE content.

    The payload holds only input/output signatures and which-probe results —
    never the ``target_env`` command material, which the cache-hit path
    reconstructs from the validated overlays — but it follows the env-sidecar
    protect-before-content pattern rather than plain ``atomic_write`` anyway
    (``atomic_write``'s ``mode=`` is applied pre-write on POSIX but is inert
    on Windows, where the DACL is the only carrier of access). A torn or
    failed write must be unreadable-as-JSON (→ full rewrite), never readable
    as a match; any failure is logged and swallowed — the only consequence is
    a full rewrite on the next boot.
    """
    payload = {
        "inputs": inputs,
        "outputs": outputs,
        "which": which,
    }
    wrote = False
    try:
        fd, tmp = tempfile.mkstemp(prefix=f".{path.name}-", suffix=".tmp", dir=str(path.parent))
        fd_owned = True
        try:
            platform_compat.fchmod_safe(fd, 0o600)
            if not platform_compat.IS_POSIX:
                platform_compat.restrict_to_owner(tmp)
            with os.fdopen(fd, "w") as fh:
                fd_owned = False  # fdopen owns the descriptor now
                fh.write(json.dumps(payload, sort_keys=True))
            replace_with_retry(tmp, path)
            wrote = True
        finally:
            if fd_owned:
                with contextlib.suppress(OSError):
                    os.close(fd)
            if not wrote:
                with contextlib.suppress(OSError):
                    os.unlink(tmp)
    except OSError:
        logger.debug(
            "rewriter: could not persist rewrite fingerprint at %s "
            "(next boot does a full rewrite)",
            path,
            exc_info=True,
        )


def _relock_legacy_settings_overlay(overlay_dir: Path, stored: dict[str, Any] | None) -> None:
    """Re-assert owner-only protection on the leftover legacy settings
    overlay — the ONE guard this pass keeps for that file.

    The pass never writes, reads, or deletes the leftover, but its ACL is
    re-tightened on every boot (a chmod / DACL edit changes no content
    signature) because the file carries the passed-through env (tokens / API
    keys) of non-poolable global servers. Dropping that repair would let a
    once-loosened ACL stay loosened forever.

    Provenance-gated: only a file whose live ``_stat_sig`` matches the
    fingerprint's recorded ``settings_overlay`` signature is touched —
    tightening, never deleting, and never a file the recorded signature cannot
    vouch for.

    Best-effort rather than fail-loud: nothing re-creates this file, so
    refusing the cache would force full rewrites forever without repairing
    anything; log and retry next pass instead.
    """
    if stored is None:
        return
    outputs = stored.get("outputs")
    sig = outputs.get("settings_overlay") if isinstance(outputs, dict) else None
    if sig is None:
        return
    legacy = overlay_dir.parent / "settings" / "mcp.json"
    try:
        if _stat_sig(legacy) != sig:
            return
        platform_compat.make_owner_only_dir(legacy.parent)
        if platform_compat.IS_POSIX:
            # nosemgrep: python.lang.security.audit.insecure-file-permissions.insecure-file-permissions -- 0o700 is OWNER-ONLY, the tightest traversable mode for a directory holding a credential-bearing file; the rule's suggested 0o644 would grant world-read and drop the execute bit a directory needs.  # noqa: E501
            os.chmod(legacy.parent, 0o700)
        platform_compat.restrict_to_owner(legacy)
    except OSError:
        logger.debug(
            "could not re-lock the legacy settings overlay; retrying next pass",
            exc_info=True,
        )


def _kept_overlay_name(path: Path) -> str | None:
    """The ``name`` of the overlay at *path*, or ``None`` when it cannot be read."""
    try:
        spec = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    name = spec.get("name") if isinstance(spec, dict) else None
    return name if isinstance(name, str) else None


def _overlay_names_collide(overlay_dir: Path, first: str, second: str) -> bool:
    """Whether overlay names *first* and *second* are one file in *overlay_dir*.

    The two differ only by case, so they are one entry exactly when that
    directory folds case. Asked of the directory itself rather than of the
    platform: a same-file probe on the two spellings answers for the
    destination filesystem, and answers ``False`` on a case-sensitive one even
    when a stale overlay under the second spelling is present.
    """
    a, b = overlay_dir / first, overlay_dir / second
    try:
        return a.exists() and b.exists() and os.path.samefile(a, b)
    except OSError:
        return False


def rewrite_agents(
    *,
    source_dir: Path,
    overlay_dir: Path,
    socket_path: Path,
    work_dir: Path,
    sandbox_mode: str = "auto",
    approval_mode: str = "interactive",
    stub_servers: frozenset[str] | None = None,
    pooling_enabled: bool = True,
    approvals: LaunchApprovals | None = None,
    mate_source_dir: Path | None = None,
    cwd_answers: Mapping[str, str] | None = None,
    cwd_bindings: Mapping[str, str] | None = None,
    folder_free: frozenset[str] = frozenset(),
    per_chat: frozenset[str] = frozenset(),
) -> tuple[dict[str, int], dict[str, str]]:
    """Populate ``overlay_dir`` with rewritten copies of ``source_dir/*.json``.

    With *mate_source_dir* (``~/.kiro/mates/agents``) the same pass also writes
    one overlay per crewmate file to ``<overlay_dir>/mates/`` under the stub
    identity ``crewmate:<id>`` (see :mod:`kiro_crew.mcp_gateway.mate_overlays`),
    handled like agent overlays but with no settings injection. An exception in
    that crewmate half drops its outputs and leaves the pass uncached with
    ``live_incomplete`` set; the agent half still runs. The agents half also
    rewrites that folder's conductor spec under its own name
    (:func:`~kiro_crew.mcp_gateway.mate_overlays.with_conductor_source`).

    Never modifies ``source_dir``. Idempotent. When no input changed since the
    last completed run (see :func:`_rewrite_inputs_fingerprint`) the cached
    ``(results, target_env)`` is returned; the stale-file prune still runs.

    Args:
        source_dir: Usually ``~/.kiro/agents/``.
        overlay_dir: Usually ``<config_dir>/mcp-gateway/agents/``. Created
            if missing. Cleared of stale files not in ``source_dir``.
        socket_path: Absolute path to the gateway unix socket.
        work_dir: Default cwd passed to the stub (and used in PoolKey
            hashing). Created if missing; gatewayd sets it as the backend
            process's ``current_dir``.
        sandbox_mode: Value from ``config.agent.sandbox`` — fed through
            so the stub's PoolKey matches KiroCrew's sandbox policy.
        approval_mode: Value from ``config.agent.approval_mode`` — same.
        stub_servers: Server names from ``config.mcp_gateway.stub_servers``.
            A stdio server gets a stub only when its name is in this set. A
            per-spec ``poolable: true`` is ignored (both real gates read the
            config list), stripped before kiro-cli, and reported as
            ``entry_poolable`` for information only. ``None`` means nothing is
            rewritten.
        pooling_enabled: ``config.mcp_gateway.enabled``. Sharing is global over
            the stub set: when ``False`` no stub is marked shareable, so each
            connection gets its own backend while the stubs stay in place — the
            state that lets a stubbed server render UI without co-tenancy.
        approvals: The operator's approved launch fingerprints
            (:mod:`kiro_crew.mcp_gateway.launch_approval`). When given, only an
            approved launch is wrapped, a cache-served result that names an
            unapproved target is discarded for a full pass, and the object
            records what the pass captured and refused for the caller to
            persist. ``None`` enforces nothing.
        per_chat: Names the edition keeps in each chat
            (``folder_use.edition_per_chat``): never wrapped, whatever
            *stub_servers* says.

    Returns:
        A ``(results, target_env)`` tuple:

        * ``results``: mapping ``{agent_filename: wrapped_server_count}``.
          Agents with no MCP servers are omitted.
        * ``target_env``: mapping ``{KIROCREW_MCP_TARGET_<SERVER>: "cmd arg arg"}``
          suitable for ``GatewaySpec.mcp_target_env``. Gatewayd consults
          these when a stub registers, to find the real backend command
          to spawn for a new pool key.
    """
    # Deferred: ``agent_discovery`` reaches ``config.loader`` through ``hooks``,
    # and ``config.loader`` imports this module's path helpers at import time.
    from kiro_crew.agent_discovery import read_agent_spec_strict

    # Local, so the facade's public names stay main's.
    from kiro_crew.edition_locks import runtime_fabric_on

    # Compute the name-wide outcome before either wrapping site or the cache.
    # Probes still resolve every launch, regardless of the folder decision or
    # the edition's per-chat list.
    from kiro_crew.mcp_gateway.folder_use import read_declarations, roots_requesting

    configured_stub_set = stub_servers or frozenset()
    probe = getattr(approvals, "probe", False)
    observed_roots = frozenset() if probe else roots_requesting(socket_path)
    roots_excluded = (
        read_declarations(source_dir, mate_source_dir).per_chat(
            configured_stub_set,
            observed_roots,
            folder_free,
            cwd_answers or {},
            cwd_bindings or {},
        )
        if observed_roots
        else frozenset()
    ) | (frozenset() if probe else per_chat)
    if runtime_fabric_on():
        from kiro_crew.mcp_gateway import rewriter_fabric  # noqa: PLC0415 -- on only

        # A server a roots request withdrew keeps its daemon target, so a session
        # already on its stub outlives a broker restart.
        attached = rewriter_fabric.AttachedTargets(roots_excluded - per_chat)
    # The gateway start's pass records every launch with no review, so on that
    # pass a launch that names the chat's folder stays per chat on every start,
    # not only when it is first shared: only a ``not_used`` answer given for this
    # launch routes it. That reads the declarations, so it runs only on a cache
    # miss below; the specs are already in the cache key, and the answers it
    # reads are added to it on every wrapping pass. The app refresh's probe and
    # rewrite carry the start's ``auto`` policy (``_refresh_mcp_overlays``), so
    # the live refresh wraps exactly what the start wrapped.
    folder_pass = bool(configured_stub_set) and not probe
    folder_census = folder_pass and getattr(approvals, "auto", False)

    # An install upgraded from an older release can still carry a settings
    # overlay at ``<overlay_dir>/../settings/mcp.json``; this pass never
    # writes, reads, or DELETES it. Deliberately not swept: that leftover was
    # written owner-only via ``atomic_write(..., restrict_to_owner=True)``
    # into a 0o700 directory, its content is a subset copy of
    # the user's real ``~/.kiro/settings/mcp.json`` (same secrets, same disk,
    # same protection), and nothing reads it — so it is inert, not exposed.
    # An automated deleter, by contrast, is an attack surface: it must prove
    # the path is not the real settings file, not someone else's file under a
    # custom ``overlay_dir``, and not a symlink-redirected parent, and carry
    # deletion provenance across fingerprint rewrites. Leaving the file alone
    # has none of those failure modes; a user who wants it gone deletes it
    # once by hand. ONE guard is kept — the per-boot owner-only ACL relock
    # (see ``_relock_legacy_settings_overlay``, called below once the stored
    # fingerprint is loaded), because a loosened ACL is the one way the
    # leftover could stop being inert.

    if not source_dir.is_dir():
        logger.warning("agent source dir missing: %s", source_dir)
        return {}, {}

    platform_compat.make_owner_only_dir(overlay_dir)
    try:
        work_dir.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        logger.warning("failed to create work_dir %s: %s", work_dir, exc)

    # Per-agent stub scaffolding lives here: the env sidecars written by
    # _build_stub_entry. There is no launcher script -- the overlay entry runs
    # the interpreter directly (see _STUB_MODULE), and channel_id, the one value
    # that would otherwise require a launcher, is injected per session over ACP
    # instead.
    stubs_dir = overlay_dir.parent / "stubs"
    platform_compat.make_owner_only_dir(stubs_dir)

    # Skip the whole rewrite when nothing that feeds it changed since the last
    # completed run. The fingerprint stats and digests only the small JSON
    # inputs (no JSON parsing, no per-server ``shutil.which``, no writes), so
    # an unchanged warm boot pays a few reads instead of the full
    # parse+resolve+write pass. Any read/validation failure
    # falls through to the full rewrite — unreadable never means "match".
    kiro_settings_json = source_dir.parent / "settings" / "mcp.json"
    fingerprint_path = overlay_dir / _FINGERPRINT_NAME
    # Read the forwarding flag ONCE per pass: it now decides whether an
    # env-declaring server is pooled at all (not just warning text), so every
    # consumer in this pass must see the same value, and the fingerprint must
    # record it (a flip regenerates the overlays).
    forward_env = forward_declared_env_enabled()
    # Same contract for the identity set: ONE resolved value per pass, recorded in
    # the fingerprint, handed to every consumer in it. gatewayd re-reads the same
    # helper at spawn rather than taking the stub's word for it.
    identity_keys = pool_identity_env_keys()
    # And for the read ceiling: ONE resolved value per pass, recorded in the
    # fingerprint and written onto every stub's argv. Resolving it per entry
    # would let a config edit mid-pass write two different ceilings, and leaving
    # it out of the fingerprint would let a kept overlay keep launching stubs
    # with the previous one after the operator raised the key.
    read_buffer_limit = config_read_buffer_limit()
    # ONE listing of the crewmate files per pass: the fingerprint signs exactly
    # the set the loop below rewrites.
    mate_sources, mate_fingerprint = (
        (MateSources(), None)
        if mate_source_dir is None
        else establish_mate_sources(mate_source_dir)
    )
    # ONE reading of the config scopes' mutes per pass, recorded in the
    # fingerprint and handed to every wrap decision in it. Imported here so the
    # facade's public names stay those of the unsplit module.
    from kiro_crew.mcp_cleanup import mcp_scope_muted_aliases

    scope_muted = mcp_scope_muted_aliases()
    current_inputs = _rewrite_inputs_fingerprint(
        source_dir=source_dir,
        settings_path=kiro_settings_json,
        overlay_dir=overlay_dir,
        socket_path=socket_path,
        work_dir=work_dir,
        sandbox_mode=sandbox_mode,
        approval_mode=approval_mode,
        stub_set=configured_stub_set,
        pooling_enabled=pooling_enabled,
        forward_env=forward_env,
        identity_keys=identity_keys,
        read_buffer_limit=read_buffer_limit,
        mate_sources=mate_fingerprint,
        scope_muted=scope_muted,
        mate_source_dir=mate_source_dir,
    )
    # Keep the configured roster and its managed launches fixed for live refresh;
    # observed roots only invalidate cached overlays, not the broker's policy.
    current_inputs["roots_excluded"] = sorted(roots_excluded)
    # shortcut: whether an agent is custom (``CREW_ADDED_KEY``) also reads its saved
    # capability state and app ownership, which are not signed here. A stale answer
    # is safe both ways, since the session decides what it mounts from that key
    # (``session_servers.pooled_session_servers``): a key it does not ask for is
    # ignored, and a missing one leaves the spec to launch the server, as before.
    # Sign them if a custom agent's sessions are seen launching their own copies.
    if folder_pass:
        # JSON-native (lists, not tuples): compared with the stored copy.
        current_inputs["folder_answers"] = [
            [list(pair) for pair in sorted((cwd_answers or {}).items())],
            [list(pair) for pair in sorted((cwd_bindings or {}).items())],
            sorted(folder_free or ()),
        ]
    if approvals is not None:
        current_inputs["launch_approvals"] = approvals.digest()
    with _PASS_INPUTS_LOCK:
        _PASS_INPUTS.pop(str(overlay_dir), None)
        _PASS_INPUTS[str(overlay_dir)] = current_inputs
        while len(_PASS_INPUTS) > _PASS_INPUTS_MAX:
            _PASS_INPUTS.pop(next(iter(_PASS_INPUTS)))
    stored = _load_fingerprint(fingerprint_path)
    # One call covers both paths below (cache hit returns early; the full
    # rewrite continues): re-tighten the leftover legacy settings overlay's
    # ACL when the stored fingerprint vouches for it.
    _relock_legacy_settings_overlay(overlay_dir, stored)
    if stored is not None and stored.get("inputs") == current_inputs:
        cached = _cached_rewrite_result(stored, overlay_dir=overlay_dir, stubs_dir=stubs_dir)
        if cached is not None and approvals is not None:
            # The overlays and sidecars behind the cache are files an agent can
            # edit along with the fingerprint that vouches for them, so the
            # cached targets are held to the same approval as a fresh pass.
            _kept, dropped = filter_target_env(cached[1], approvals)
            if dropped:
                logger.warning(
                    "mcp launch approvals: %d cached overlay target(s) are not "
                    "approved; regenerating the overlays",
                    len(dropped),
                )
                # Reset the whole refusal state this abandoned attempt left
                # behind, not the reasons alone: a stem still held in
                # ``refused_commands`` or ``incomplete_identities`` makes
                # ``refused_identities`` answer ``None`` for the full pass below,
                # and that record is stored without an ``expected_launch`` --
                # a server the operator can see refused and cannot approve.
                approvals.refused.clear()
                approvals.refused_commands.clear()
                approvals.incomplete_identities.clear()
                cached = None
        if runtime_fabric_on() and attached.names:
            # An overlay names no stub of a withdrawn server to read a target from.
            cached = None
        if cached is not None:
            return cached
    if approvals is not None:
        approvals.full_pass = True
    if folder_census:
        census = read_declarations(source_dir, mate_source_dir)
        # A server that opted into the per-session label stays per chat on
        # every start as well: a ``stub_overrides`` on recorded before the
        # opt-in was declared must not pool a backend no chat's label can reach.
        roots_excluded = (
            roots_excluded
            | census.folder_users(
                configured_stub_set, folder_free, cwd_answers or {}, cwd_bindings or {}
            )
            | census.labelled_among(configured_stub_set)
        )
        if runtime_fabric_on():
            attached.leave_out(
                census.folder_users(
                    configured_stub_set, folder_free, cwd_answers or {}, cwd_bindings or {}
                )
                | census.labelled_among(configured_stub_set)
            )

    written: set[str] = set()
    # This pass's Crew-added maps, and the last pass's for the overlays it keeps.
    crew_provenance: dict[str, str] = {}
    prior_provenance = _load_crew_provenance(overlay_dir)
    # The ``name`` of every agent overlay this pass published: a crewmate whose
    # stub identity equals one gets no overlay (``mate_overlays``).
    agent_identities: set[str] = set()
    written_sidecars = _SidecarLedger()
    results: dict[str, int] = {}
    target_env: dict[str, str] = {}
    target_key_owners: dict[str, str] = {}
    notes = _RewritePassNotes()
    overlay_write_failed = False

    # Read the GLOBAL ~/.kiro/settings/mcp.json FIRST. kiro-cli merges this
    # file into every agent at runtime — any bare-name server declared here
    # bypasses the gateway unless wrapped (the "kirocrew-lite bypass" class of
    # bug: agents with empty mcpServers inherit the global's unwrapped entries).
    #
    # The fix is per-agent injection: each poolable settings server is added to
    # every agent's own overlay, wrapped with THAT agent's name, and the stub is
    # injected at ACP ``session/new``, where it takes precedence over the raw
    # same-named global entry kiro-cli merges (see ``session_servers.py``).
    # An agent whose spec sets ``includeMcpJson: false``, or its deprecated
    # alias ``useLegacyMcpJson: false``, is skipped, since kiro-cli merges
    # nothing into it, and any other agent gets a stub only for the servers its
    # ``tools`` names, plus a refusing one for each other server whose env holds
    # a ``secret://`` reference (see ``_rewrite_single_spec``).
    # Empty-``mcpServers`` agents get pooled coverage with the right identity,
    # and the duplicate / empty-``--agent`` collision never arises. The real
    # settings file is never modified, and no settings overlay is written:
    # non-poolable and HTTP/SSE servers keep merging from the real file exactly
    # as before pooling existed.
    settings_poolable: dict[str, Any] = {}
    settings_read_transient = False
    if kiro_settings_json.is_file():
        try:
            loaded = loads_user_json(kiro_settings_json.read_text(encoding="utf-8"))
            _note_declared(
                approvals, loaded.get("mcpServers", {}) if isinstance(loaded, dict) else None
            )
            if isinstance(loaded, dict):
                settings_poolable = _injectable_settings_servers(
                    loaded,
                    configured_stub_set,
                    roots_excluded=roots_excluded,
                    pooling_enabled=pooling_enabled,
                    forward_env=forward_env,
                    identity_keys=identity_keys,
                    notes=notes,
                    scope_muted=scope_muted,
                )
                if runtime_fabric_on():
                    attached.note_settings(
                        loaded,
                        configured_stub_set,
                        pooling_enabled=pooling_enabled,
                        forward_env=forward_env,
                        identity_keys=identity_keys,
                        notes=notes,
                        scope_muted=scope_muted,
                    )
            # Valid JSON but not a dict: deterministic bad content, cacheable
            # (fixing it changes the stat signature); nothing to inject.
        except OSError as exc:
            # Transient read failure: same reasoning as the per-agent site —
            # do not cache a pass that treated an existing settings file as
            # absent, and keep the previous per-agent overlays.
            notes.source_read_failed = True
            settings_read_transient = True
            logger.warning("failed to read global mcp.json: %s", exc)
            _mark_declared_incomplete(approvals)
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            # Content problem — cacheable; a fix changes the stat signature.
            logger.warning("failed to read global mcp.json: %s", exc)
            _mark_declared_incomplete(approvals)
    else:
        # ``is_file()`` answers False for a missing file AND for a stat fault
        # whose errno pathlib chooses to swallow, so it cannot be read as
        # "absent" on its own. Only SOME faults are swallowed: measured on
        # CPython 3.12, EACCES/EIO/EPERM propagate (the caller's ``except
        # Exception`` then abandons the pass without touching an overlay), while
        # ENOENT/EBADF/ENOTDIR/ELOOP return False. ENOTDIR and ELOOP are
        # reachable without the file being gone -- a directory component
        # momentarily replaced, an atomic directory swap, a symlink being
        # re-pointed -- and reading those as absent rewrote every overlay with an
        # empty injection set — the same degradation through the stat path
        # rather than the read path.
        #
        # So classify explicitly: only ``FileNotFoundError`` may mean absent
        # (deterministic, cacheable, nothing to inject); every other OSError
        # means unknown, which must stay uncacheable and keep the previous
        # per-agent overlays.
        try:
            kiro_settings_json.stat()
        except FileNotFoundError:
            pass  # confirmed absent: nothing to inject, cacheable
        except OSError as exc:
            notes.source_read_failed = True  # unknown: keep and retry
            settings_read_transient = True
            logger.warning("failed to stat global mcp.json: %s", exc)
            _mark_declared_incomplete(approvals)
        else:
            _mark_declared_incomplete(approvals)
        # A path that stats fine but is not a regular file (e.g. a directory
        # in its place) is a permanent misconfiguration, deterministic like
        # bad content: cacheable, nothing to inject.

    # Names of agents whose overlay could not be refreshed THIS PASS for a
    # TRANSIENT reason (source read failure, overlay write failure). The prune
    # keep-set is ``written | transient_keep``: a transient victim keeps its
    # previous, healthy overlay (stale-but-working beats no overlay at all),
    # while a deterministic skip (bad JSON, non-dict spec) prunes
    # exactly as a deleted source does — those passes are cacheable, and the
    # cached path's prune would sweep a kept-stale overlay one boot later
    # anyway, so keeping it here would make two boots over identical inputs
    # behave differently.
    transient_keep: set[str] = set()

    # A settings read that FAILED is not a settings file that declared nothing.
    # Rewriting from the empty ``settings_poolable`` would unpool every global
    # poolable server for the whole gateway lifetime. So an agent with a
    # previous overlay keeps it (it already carries the injected globals); an
    # agent with none is still written, since refusing would unpool its OWN
    # servers too.
    #
    # A keep is honest only when nothing else the overlay encodes changed (the
    # agent's spec, the stub argv knobs _build_stub_entry bakes in), so it is
    # gated on _overlay_inputs_unchanged: every fingerprinted input except the
    # unreadable settings entry must match. With an empty stub set a keep and a
    # rewrite produce identical bytes, so no extra gate is needed.
    injection_unknown = settings_read_transient
    # A keep SERVES artifacts this pass did not write, so it must carry the same
    # guarantees the other serve-without-writing path does. Vouch for the shared
    # set once: if the recorded sidecars cannot be validated and re-protected, no
    # keep is allowed at all and every agent goes through the
    # protect-before-content writers instead.
    if injection_unknown and not _kept_artifacts_vouched(
        stored, env_dir=env_sidecar_dir_for_stubs(stubs_dir)
    ):
        injection_unknown = False
        logger.warning(
            "global mcp.json unreadable this pass, but the recorded env sidecars "
            "could not be validated and re-protected: rewriting every agent "
            "overlay rather than serving artifacts this pass cannot vouch for"
        )
    if injection_unknown:
        logger.warning(
            "global mcp.json unreadable this pass: keeping the previous overlay "
            "of each agent whose other inputs are unchanged, instead of "
            "rewriting it without the servers that file declares (kept overlays "
            "stay in effect until a later pass succeeds)"
        )

    # Overlay destinations this pass has claimed, folded to one case. Two live
    # sources whose stems differ only by case (``Foo.json`` and ``foo.md`` on a
    # case-sensitive source directory) take two overlay files there -- but if
    # the overlay directory is case-insensitive they are ONE file, and the
    # second write would hand one agent the other's MCP servers. The listing
    # already sets a twin aside when the SOURCE directory folds case; this
    # guards the destination, which may sit on a different filesystem. A
    # destination is claimed only by a source that is kept or parsed: a source
    # skipped for bad content claims nothing, so it cannot cost its valid twin
    # the overlay (and the pruning of the twin's stale one) below.
    overlay_keys_claimed: dict[str, str] = {}
    sources = iter_agent_spec_files(source_dir)
    if approvals is not None:
        try:
            # The ordinary glob can silently treat an unreadable folder as empty.
            sources = iter_agent_spec_files_strict(source_dir)
        except FileNotFoundError:
            pass  # confirmed deletion does not make the census incomplete
        except OSError:
            _mark_declared_incomplete(approvals)
    for path in with_conductor_source(sources, mate_source_dir):
        # The overlay is JSON whatever the source: ``session_servers`` resolves
        # ``<agent>.json``. The fingerprint's ``sources`` stays keyed by the
        # SOURCE name, so a markdown edit invalidates its overlay.
        overlay_name = f"{path.stem}.json"
        overlay_key = overlay_name.casefold()
        first_claim = overlay_keys_claimed.get(overlay_key)
        if first_claim is not None and _overlay_names_collide(
            overlay_dir, first_claim, overlay_name
        ):
            logger.warning(
                "skipping agent %s: its overlay %s is the same file as overlay %s on "
                "this case-insensitive overlay directory; rename one of the two agents",
                path.name,
                overlay_name,
                first_claim,
            )
            _mark_declared_incomplete(approvals)
            continue
        if (
            injection_unknown
            and (overlay_dir / overlay_name).is_file()
            and _overlay_inputs_unchanged(stored, current_inputs, source_name=path.name)
            and _kept_overlay_vouched(stored, overlay_dir=overlay_dir, name=overlay_name)
        ):
            # Keep without classifying: the spec is not read on this path, so a
            # source whose CONTENT is deterministically bad is kept too, unlike
            # the read below which prunes it. The pass is uncacheable, so the
            # next boot reads that source and prunes its overlay then.
            overlay_keys_claimed.setdefault(overlay_key, overlay_name)
            transient_keep.add(overlay_name)
            _mark_declared_incomplete(approvals)
            continue
        try:
            # The hardened reader keeps the transient/deterministic split the
            # two handlers below depend on, and refuses what a bare read would
            # follow: a symlink in this user-writable directory pointing at a
            # sensitive file, whose content would otherwise land in an overlay.
            spec = read_agent_spec_strict(path, operation="mcp_overlay_rewrite", source="unknown")
        except FileNotFoundError as exc:
            # Gone, not faulty: prune exactly as a source already absent when the
            # listing ran does. Ahead of the OSError arm, which would keep the
            # deleted agent's overlay for one more pass.
            notes.source_deleted_mid_pass = True  # signatures predate the deletion
            logger.warning("skipping agent %s: %s (deleted: overlay pruned)", path.name, exc)
            continue
        except OSError as exc:
            # Transient: the file stat'ed fine for the fingerprint but could
            # not be read. Readability can return without size/mtime changing,
            # so caching this incomplete pass would serve overlays missing
            # this agent forever. Mark the pass uncacheable, and keep the
            # agent's previous overlay.
            notes.source_read_failed = True
            overlay_keys_claimed.setdefault(overlay_key, overlay_name)
            transient_keep.add(overlay_name)
            logger.warning(
                "skipping agent %s: %s (previous overlay, if any, stays in "
                "effect until a later pass succeeds)",
                path.name,
                exc,
            )
            _mark_declared_incomplete(approvals)
            continue
        except ValueError as exc:
            # Deterministic: the CONTENT is bad (JSON, frontmatter, encoding, a
            # sensitive or oversized target), and fixing it changes the file's
            # stat signature, which invalidates the fingerprint — so this skip
            # is safe to cache.
            logger.warning("skipping agent %s: %s", path.name, exc)
            _mark_declared_incomplete(approvals)
            continue
        if not isinstance(spec, dict):
            _mark_declared_incomplete(approvals)
            continue
        # Guarantee a non-empty agent identity. The rewriter reads
        # ``~/.kiro/agents/*.json`` directly, and a user- or tool-dropped file
        # may omit ``name``. Without a name, ``_rewrite_single_spec`` derives
        # ``agent_name = ""`` and every wrapped stub carries ``--agent ""`` —
        # collapsing PoolKey identity across all such agents (cross-agent
        # backend-bucket sharing / isolation loss). Fall back to the file stem,
        # mirroring ``agent_parts/spec_upgrades.py`` (``data.get("name") or spec_path.stem``); any
        # stable non-empty identifier prevents the collapse.
        if not spec.get("name") or path.parent == mate_source_dir:
            # The crewmate conductor's folder is outside the sandbox's read-only
            # seal, so its file's own ``name`` is not trusted for the identity.
            spec["name"] = path.stem
        if str(spec["name"]).startswith(MATE_IDENTITY_PREFIX):
            # ``crewmate:`` is the crewmate stubs' identity, and app-callback
            # governance resolves it under the worker's profile
            # (``mate_overlays.governance_agents``). An agent declaring it gets
            # no overlay, so no stub of an ordinary session carries it; the
            # session declares its servers itself. Deterministic: renaming the
            # agent changes its source signature. The name still counts as taken,
            # so the crewmate it names keeps getting no overlay either.
            agent_identities.add(str(spec["name"]))
            logger.warning(
                "skipping agent %s: its name %r uses the reserved %r prefix",
                path.name,
                spec["name"],
                MATE_IDENTITY_PREFIX,
            )
            _mark_declared_incomplete(approvals)
            continue
        # Parsed and taken: this source owns the destination for the rest of
        # the pass. A source skipped above claims nothing, like one skipped for
        # bad content.
        overlay_keys_claimed.setdefault(overlay_key, overlay_name)
        if path.parent == mate_source_dir:
            from kiro_crew.mcp_gateway.folder_use import withhold_vault_launches

            # The crewmate service specs: a session can write that folder.
            withhold_vault_launches(approvals, spec)
        try:
            wrap_kwargs: dict[str, Any] = {
                "stubs_dir": stubs_dir,
                "socket_path": socket_path,
                "work_dir": work_dir,
                "sandbox_mode": sandbox_mode,
                "approval_mode": approval_mode,
                "stub_servers": configured_stub_set,
                "roots_excluded": roots_excluded,
                "pooling_enabled": pooling_enabled,
                "forward_env": forward_env,
                "identity_keys": identity_keys,
                "read_buffer_limit": read_buffer_limit,
                "target_env": target_env,
                "sidecars_written": written_sidecars,
                "notes": notes,
                "approvals": approvals,
                "scope_muted": scope_muted,
            }
            new_spec, wrapped = _rewrite_single_spec(
                spec, **wrap_kwargs, inject_servers=settings_poolable, spec_path=path
            )
            _collect_target_env(new_spec.get("mcpServers", {}), target_env, target_key_owners)
            # A custom agent's session gets Crew's own servers added at spawn, which
            # its file does not declare: stubbed apart, under its own identity, for
            # the hosts that add them (``crew_added_stubs``). A Bot's file is not one.
            crew_stubs = (
                {} if path.parent == mate_source_dir else crew_added_stubs(spec, wrap_kwargs)
            )
            # Only this pass sets the key: one the source file carries is dropped,
            # so no unchecked launch reaches a session as a Crew stub. A new dict:
            # ``new_spec`` may be the parsed source itself.
            new_spec = {k: v for k, v in new_spec.items() if k != CREW_ADDED_KEY}
            if crew_stubs:
                new_spec[CREW_ADDED_KEY] = crew_stubs
                crew_provenance[str(new_spec.get("name") or "")] = _crew_digest(crew_stubs)
                wrapped += len(crew_stubs)
                _collect_target_env(crew_stubs, target_env, target_key_owners)
            if runtime_fabric_on():
                _collect_target_env(
                    attached.stubs(spec, wrap_kwargs, spec_path=path),
                    target_env,
                    target_key_owners,
                )
            target = overlay_dir / overlay_name
            try:
                # Atomic + owner-only: temp-file + os.replace (via atomic_write) so a
                # concurrent reader — the per-session stub injection resolves this
                # overlay at ACP ``session/new`` (see ``session_servers.py``; there
                # is no bind mount), and the cache-validation pass digests it —
                # never sees a truncated spec (which would make the agent's MCP
                # servers vanish mid-run). ``restrict_to_owner=True`` locks the temp
                # file down BEFORE the passed-through non-poolable / HTTP-SSE env
                # blocks (tokens / API keys) reach it — POSIX mode bits are a no-op
                # against NTFS ACLs, and a Windows-only post-rename lockdown would
                # leave them readable under the inherited DACL for the write
                # window. It implies 0o600 on POSIX. A lockdown
                # failure happens before the rename, so the OSError handler
                # below skips the overlay without ever publishing an unprotected
                # copy. Matches the env sidecar.
                atomic_write(target, json.dumps(new_spec, indent=2) + "\n", restrict_to_owner=True)
            except OSError as exc:
                logger.warning(
                    "failed to write overlay %s: %s (previous overlay, if any, "
                    "stays in effect until a later pass succeeds)",
                    target,
                    exc,
                )
                overlay_write_failed = True
                transient_keep.add(overlay_name)
                # The kept overlay carries the older argv, so drop this agent's
                # staged sidecars and leave it beside the env it was built
                # against. Their names stay in the ledger, so the sidecar prune
                # never sweeps the published files.
                written_sidecars.discard()
                continue
            if not written_sidecars.commit():
                # A staged sidecar could not be renamed into place. Same class as
                # a failed sidecar write: make the pass uncacheable so the next
                # one retries.
                notes.sidecar_write_failed = True
        finally:
            # Any exit from this iteration, a raise included, must reclaim staged
            # temps: their names start with a dot and pathlib's ``*.json`` glob
            # skips dotfiles, so no prune would ever see them. A discard after a
            # commit is a no-op.
            written_sidecars.discard()
        written.add(overlay_name)
        agent_identities.add(str(spec["name"]))
        if wrapped:
            results[overlay_name] = wrapped

    # A kept overlay is not re-read for its name, so one written before the
    # ``crewmate:`` prefix was reserved could still carry it. Such a keep is
    # refused: the overlay is pruned below and its session declares its
    # servers itself. An unreadable kept overlay stays kept, as before. Whether
    # any keep happened is read first: a refused keep's source was still not
    # read this pass, so its launches are still missing from the live set.
    any_keep = bool(transient_keep)
    for name in sorted(transient_keep):
        kept_name = _kept_overlay_name(overlay_dir / name)
        if kept_name is not None and kept_name.startswith(MATE_IDENTITY_PREFIX):
            agent_identities.add(kept_name)
            transient_keep.discard(name)
            logger.warning(
                "dropping kept overlay %s: its name %r uses the reserved %r prefix",
                name,
                kept_name,
                MATE_IDENTITY_PREFIX,
            )

    def _mate_half() -> MatePass:
        # The crewmate half of the pass (``mate_overlays``), after the agent
        # overlays and before their prune, sidecar prune and fingerprint. Run
        # only under the guard below, which a fault in here never gets past.
        kept_names = kept_identities(overlay_dir, transient_keep)

        def _publish_mate(spec: dict[str, Any], target: Path, source: Path) -> int | None:
            # The agent loop's rewrite and publish, for one crewmate file. No
            # settings injection and no keep: a failure leaves no overlay, and
            # no sidecar of this crewmate either.
            from kiro_crew.mcp_gateway.folder_use import withhold_vault_launches

            ledgered = set(written_sidecars.names)
            # A crewmate file is agent-writable: read its vault servers from the
            # very content this rewrite admits.
            withhold_vault_launches(approvals, spec)
            try:
                new_spec, wrapped = _rewrite_single_spec(
                    spec,
                    stubs_dir=stubs_dir,
                    socket_path=socket_path,
                    work_dir=work_dir,
                    sandbox_mode=sandbox_mode,
                    approval_mode=approval_mode,
                    stub_servers=configured_stub_set,
                    roots_excluded=roots_excluded,
                    pooling_enabled=pooling_enabled,
                    forward_env=forward_env,
                    identity_keys=identity_keys,
                    read_buffer_limit=read_buffer_limit,
                    inject_servers={},
                    target_env=target_env,
                    sidecars_written=written_sidecars,
                    notes=notes,
                    approvals=approvals,
                    scope_muted=scope_muted,
                    spec_path=source,
                )
                # A crewmate gets no Crew-added stubs; a key its file carries is dropped.
                new_spec = {k: v for k, v in new_spec.items() if k != CREW_ADDED_KEY}
                try:
                    atomic_write(
                        target, json.dumps(new_spec, indent=2) + "\n", restrict_to_owner=True
                    )
                except OSError as exc:
                    logger.warning("failed to write crewmate overlay %s: %s", target, exc)
                    with contextlib.suppress(OSError):
                        target.unlink()
                    # No stub names this crewmate's sidecars any more, so none of
                    # them may outlive the overlay: unledgered, so no later prune
                    # keeps one, and removed now, since a pass that skips the
                    # sidecar prune would otherwise leave the credentials behind.
                    written_sidecars.discard()
                    sidecar_dir = env_sidecar_dir_for_stubs(stubs_dir)
                    for orphan in written_sidecars.names - ledgered:
                        written_sidecars.names.discard(orphan)
                        with contextlib.suppress(OSError):
                            (sidecar_dir / orphan).unlink()
                    return None
                _collect_target_env(new_spec.get("mcpServers", {}), target_env, target_key_owners)
                if runtime_fabric_on():
                    mate_kwargs = {
                        "stubs_dir": stubs_dir,
                        "socket_path": socket_path,
                        "work_dir": work_dir,
                        "sandbox_mode": sandbox_mode,
                        "approval_mode": approval_mode,
                        "stub_servers": configured_stub_set,
                        "roots_excluded": roots_excluded,
                        "pooling_enabled": pooling_enabled,
                        "forward_env": forward_env,
                        "identity_keys": identity_keys,
                        "read_buffer_limit": read_buffer_limit,
                        "target_env": target_env,
                        "sidecars_written": written_sidecars,
                        "notes": notes,
                        "approvals": approvals,
                        "scope_muted": scope_muted,
                    }
                    _collect_target_env(
                        attached.stubs(spec, mate_kwargs, spec_path=source, settings=False),
                        target_env,
                        target_key_owners,
                    )
                if not written_sidecars.commit():
                    notes.sidecar_write_failed = True
                return wrapped
            finally:
                written_sidecars.discard()

        return rewrite_mate_overlays(
            mate_sources,
            overlay_dir=overlay_dir,
            taken_identities=None if kept_names is None else agent_identities | kept_names,
            publish=_publish_mate,
            agents_dir=source_dir,
        )

    mate_pass = MatePass()
    # What the crewmate half may add to, so a fault inside it can take it all back.
    mate_ledger_before = set(written_sidecars.names)
    mate_target_env_before = dict(target_env)
    try:
        if mate_source_dir is not None:
            mate_pass = _mate_half()
    except Exception:  # noqa: BLE001 - a crewmate fault never costs the agents half
        # Fail closed for the crewmates only: no crewmate overlay, sidecar or target
        # survives, the pass stays uncached, and the agents half below runs on.
        logger.warning(
            "crewmate overlays failed this pass; no crewmate stubs until the next one",
            exc_info=True,
        )
        written_sidecars.discard()
        sidecar_dir = env_sidecar_dir_for_stubs(stubs_dir)
        for orphan in written_sidecars.names - mate_ledger_before:
            written_sidecars.names.discard(orphan)
            with contextlib.suppress(OSError):
                (sidecar_dir / orphan).unlink()
        target_env.clear()
        target_env.update(mate_target_env_before)
        drop_mate_overlays(overlay_dir)
        mate_pass = MatePass(incomplete=True)
    if mate_source_dir is not None:
        results.update(mate_pass.results)
        if mate_pass.incomplete or mate_pass.declared_incomplete:
            _mark_declared_incomplete(approvals)
        if approvals is not None and mate_pass.incomplete:
            # A crewmate this pass could not establish was never admitted, so the
            # live set is missing its launches: none may be retired as unseen.
            approvals.live_incomplete = True
    else:
        # Not covering crewmates this pass: none of an earlier pass's overlays stays.
        drop_mate_overlays(overlay_dir)

    if approvals is not None and notes.sidecar_write_failed:
        approvals.rebind_incomplete = True

    if approvals is not None and any_keep:
        # A kept overlay's launches were never admitted this pass -- the keep
        # paths above skip the spec read, or abandon the agent after it -- so
        # the approval snapshot's live set is missing them. Say so, or a
        # ``${VAR}`` rebind by another agent declaring the same command would
        # retire the kept agent's own approved pair as unseen, and its kept
        # sidecar would fail the approval check at spawn time.
        approvals.live_incomplete = True

    # Prune stale overlay entries (user deleted or renamed an agent). The
    # keep-set answers "does this overlay's source still exist and did we
    # either refresh it or fail TRANSIENTLY?" — never bare write success,
    # which would conflate a transient failure with a deleted source and unlink
    # the previous, healthy overlay. Deterministic skips (bad JSON,
    # non-dict) stay OUT of the keep-set: their pass is cacheable, and the
    # cached-path prune keys on the stored outputs, so keeping them here
    # would let two boots over identical inputs disagree.
    prune_stale_json(overlay_dir, lambda name: name in written or name in transient_keep)

    # Every overlay that SURVIVES the prune must have its target mappings
    # published, or a kept overlay's stub resolves through the bare
    # server-name fallback — which, when two agents declare the same server
    # name with different args, is another agent's command. Harvest the kept
    # overlays' wrapped entries into ``target_env`` exactly as the cached
    # path does (``_cached_rewrite_result`` reconstructs from overlay files),
    # via ``setdefault`` inside ``_collect_target_env`` so entries from the
    # freshly-rewritten specs always win and the kept overlay only fills the
    # hash-keyed slots nothing else claimed. Unreadable/corrupt kept overlays
    # are skipped — the stub then degrades to the same fallback as before.
    for name in sorted(transient_keep):
        kept = overlay_dir / name
        try:
            kept_spec = json.loads(kept.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError, UnicodeDecodeError):
            continue
        if isinstance(kept_spec, dict):
            servers = kept_spec.get("mcpServers", {})
            if isinstance(servers, dict):
                _collect_target_env(servers, target_env, target_key_owners)
            kept_crew = kept_spec.get(CREW_ADDED_KEY)
            kept_name = str(kept_spec.get("name") or "")
            if (
                isinstance(kept_crew, dict)
                and kept_crew
                and (prior_provenance.get(kept_name) == _crew_digest(kept_crew))
            ):
                crew_provenance[kept_name] = prior_provenance[kept_name]
                _collect_target_env(kept_crew, target_env, target_key_owners)

    # Prune stale env sidecars (server removed / renamed / flipped
    # non-poolable) so old credential files don't accumulate on disk.
    # ``written_sidecars`` is enumeration-keyed, not write-success-keyed:
    # ``_build_stub_entry`` adds the sidecar name BEFORE attempting the write,
    # so a transient sidecar write failure keeps the previous sidecar on disk
    # (and ``notes.sidecar_write_failed`` makes the pass uncacheable). But on
    # any pass that KEPT a previous overlay (source read failure — the
    # victim's sidecar names are unknowable; overlay write failure — the kept
    # overlay may reference sidecars of servers the new spec renamed away),
    # the kept overlay still points ``--env-file`` at old names, and pruning
    # them would spawn its backends credential-less for the rest of this
    # gateway's lifetime. Skip the sidecar prune on such a pass: it is
    # already uncacheable, so the next boot re-enumerates and sweeps.
    env_dir = env_sidecar_dir_for_stubs(stubs_dir)
    if not (notes.source_read_failed or overlay_write_failed):
        prune_stale_json(env_dir, written_sidecars.names.__contains__)

    total_wrapped = sum(results.values())

    logger.info(
        "mcp-gateway rewriter: %d agent file(s), %d MCP server(s) wrapped total, "
        "%d target env var(s) (overlay=%s)",
        len(written),
        total_wrapped,
        len(target_env),
        overlay_dir,
    )
    # Persist the fingerprint so the next unchanged boot skips this pass.
    # ``current_inputs`` was stat'ed BEFORE the files were read: if a file
    # changed in between, the stored stats are older than the content the
    # overlays reflect, the next boot's stat mismatches, and the rewrite runs
    # again — an extra rewrite, never a stale overlay. Not cached when any
    # transient fault left the output set incomplete (a later boot must retry
    # even though no fingerprinted input changed).
    # The record goes down before the fingerprint: a cache hit never rewrites it,
    # so a pass whose record did not land must not be served from the cache.
    record_written = True
    try:
        atomic_write(
            overlay_dir / _CREW_PROVENANCE_NAME,
            json.dumps(crew_provenance, sort_keys=True) + "\n",
            restrict_to_owner=True,
        )
    except OSError as exc:
        # Unvouched is the safe side: those sessions launch the servers themselves.
        logger.warning("failed to write %s: %s", _CREW_PROVENANCE_NAME, exc)
        record_written = False
    uncacheable = ""
    if not record_written:
        uncacheable = "crew stub record write failure"
    elif notes.source_read_failed:
        uncacheable = "transient source read failure(s)"
    elif notes.source_deleted_mid_pass:
        uncacheable = "source(s) deleted between listing and read"
    elif notes.sidecar_write_failed:
        uncacheable = "env sidecar write failure(s)"
    elif overlay_write_failed:
        uncacheable = "overlay write failure(s)"
    elif mate_pass.incomplete:
        uncacheable = "crewmate overlay(s) not established"
    elif notes.env_placeholder_seen:
        # Not a fault: a declared env carried a ${VAR}/${env:VAR} reference, so
        # a sidecar's contents depend on the ENVIRONMENT as well as the spec
        # files. The environment is not a fingerprinted input, so caching this
        # pass would serve a sidecar expanded against a since-changed variable
        # (a rotated credential silently kept flowing the old value). Re-resolve
        # on every boot instead; specs with no placeholder still cache normally.
        uncacheable = "declared env contains ${VAR} placeholder(s)"
    # While the leftover legacy settings overlay survives, the provenance
    # that licenses its per-boot ACL relock lives ONLY in the stored
    # fingerprint's ``settings_overlay`` signature. Both fingerprint-
    # replacement paths below carry that signature forward while the file
    # exists — dropping it would silently end the relock guard for the rest of
    # the install's life. Never re-derived from the live file: a file edited
    # since that signature was recorded loses its vouching exactly as
    # it should.
    legacy_sig = None
    _stored_outputs = (stored or {}).get("outputs")
    if isinstance(_stored_outputs, dict):
        legacy_sig = _stored_outputs.get("settings_overlay")
    if legacy_sig is not None:
        try:
            if not (overlay_dir.parent / "settings" / "mcp.json").is_file():
                legacy_sig = None  # file gone: nothing left to vouch for
        except OSError:
            pass  # unknown: keep the signature, losing it is the worse error

    if uncacheable:
        logger.debug("rewriter: %s; not caching this rewrite", uncacheable)
        # Remove any fingerprint from an earlier successful run: it could
        # still match the current inputs (this rewrite may have been forced by
        # a missing output, not an input change) and would freeze the
        # degraded state instead of retrying.
        if legacy_sig is not None:
            # Replace rather than unlink: empty ``inputs`` can never match a
            # real pass (so no degraded state is served from cache), while the
            # relock provenance survives for the next pass.
            _store_fingerprint(
                fingerprint_path,
                inputs={},
                outputs={
                    "overlays": {},
                    "sidecars": {},
                    "settings_overlay": legacy_sig,
                },
                which={},
            )
        else:
            with contextlib.suppress(OSError):
                fingerprint_path.unlink(missing_ok=True)
    else:
        output_sigs: dict[str, Any] = {
            "overlays": {n: _stat_sig(overlay_dir / n) for n in sorted(written)},
            "sidecars": {n: _stat_sig(env_dir / n) for n in sorted(written_sidecars.names)},
        }
        if mate_source_dir is not None:
            output_sigs["mate_overlays"] = {
                n: _stat_sig(mate_overlay_dir(overlay_dir) / n) for n in sorted(mate_pass.written)
            }
        if legacy_sig is not None:
            output_sigs["settings_overlay"] = legacy_sig
        # A None signature means an output vanished between write and stat —
        # storing it would produce a fingerprint the loader rejects anyway;
        # skip storing so the next boot simply rewrites.
        if (
            all(output_sigs["overlays"].values())
            and all(output_sigs["sidecars"].values())
            and all(output_sigs.get("mate_overlays", {}).values())
        ):
            _store_fingerprint(
                fingerprint_path,
                inputs=current_inputs,
                outputs=output_sigs,
                which=notes.which_results,
            )

    return results, target_env


# --------------------------------------------------------------------------- #
# Compatibility facade. The rewriter's helpers live in the ``rewriter_*`` owner
# modules listed below, one responsibility each; this module keeps the pass
# (:func:`rewrite_agents`) and the fingerprint that decides whether a pass may be
# skipped. Every name stays readable as ``kiro_crew.mcp_gateway.rewriter.<name>``:
# this module answers a name it does not bind from the owner that defines it, and a
# write or delete through this module reaches every owner binding the same object
# (``kiro_crew._facade_mirror``), so a patch of
# ``kiro_crew.mcp_gateway.rewriter.<name>`` reaches every reader it reached when this
# was one module. Owners never import this module and log under its logger.
# --------------------------------------------------------------------------- #
#: The owner modules, lowest layer first: an owner imports only owners listed before
#: it, and the first holder of a name answers a read of it.
_REWRITER_OWNERS: tuple[str, ...] = (
    "kiro_crew.mcp_gateway.rewriter_launch",
    "kiro_crew.mcp_gateway.rewriter_env",
    "kiro_crew.mcp_gateway.rewriter_overlay",
    "kiro_crew.mcp_gateway.rewriter_spec",
)
for _owner in _REWRITER_OWNERS:
    _importlib.import_module(_owner)
#: Name this module serves but does not bind -> the owner that answers a read of it.
_EXPORTS: dict[str, str] = {}
_EXPORTS.update(
    _facade_mirror.install(_sys.modules[__name__], _REWRITER_OWNERS, excluded=()).served
)
# Installed last, so the forwarding is live for every caller but never runs while this
# module is still binding its own names.
_sys.modules[__name__].__class__ = _facade_mirror.MirroredModule
#: What a star import binds: every public name of the unsplit module's namespace.
__all__ = sorted(
    name
    for name in set(globals()) | set(_EXPORTS)
    if not name.startswith("_") and name != "TYPE_CHECKING"
)

if TYPE_CHECKING:  # every owner-defined name in _EXPORTS, for type checkers and IDEs
    # The names the unsplit module imported from the rest of kiro_crew and that only
    # an owner reads now, from their home modules.
    from kiro_crew.agent_sdk.mcp_refs import parse_tools_refs, per_tool_grants  # noqa: F401
    from kiro_crew.config.paths import config_dir  # noqa: F401
    from kiro_crew.env import saved_command_casing, spec_path_key  # noqa: F401
    from kiro_crew.mcp_cleanup import (  # noqa: F401
        KIROCREW_BIN_MCP_SERVERS,
        include_mcp_json,
        mcp_entry_is_muted,
        mcp_entry_is_registry_governed,
        mcp_entry_is_remote,
    )
    from kiro_crew.mcp_gateway import STUB_MODULE  # noqa: F401
    from kiro_crew.mcp_gateway.folder_use import roots_observed  # noqa: F401
    from kiro_crew.mcp_gateway.hashing import (  # noqa: F401
        STUB_FLAGS_FLAG,
        decode_target_args,
        encode_target_args,
        expand_stub_flags,
        hash_command,
        is_secret_env_key,
    )
    from kiro_crew.mcp_gateway.launch_approval import (  # noqa: F401
        _MAX_SERVER_LAUNCHES,
        REFUSED_TOO_MANY,
        env_fingerprint,
        launch_fingerprint,
        target_stem,
    )
    from kiro_crew.mcp_gateway.launch_approval_heal import prefold_digests  # noqa: F401
    from kiro_crew.mcp_gateway.manager import is_credential_env_key  # noqa: F401
    from kiro_crew.mcp_gateway.rewriter_env import (  # noqa: F401
        _ENV_NAMES_CASE_INSENSITIVE,
        _ENV_VAR_PLACEHOLDER,
        _collision_warn_lock,
        _collision_warned_keys,
        _configured_agent_env,
        _expand_env_map,
        _expand_env_placeholders,
        _must_stay_wrapped,
        _needs_private_backend,
        _normalized_env,
        _placeholder_key,
        _placeholder_source_env,
        _placeholder_value,
        _reset_collision_warnings,
        _withheld_env_count,
    )
    from kiro_crew.mcp_gateway.rewriter_launch import (  # noqa: F401
        _CMD_UNSAFE,
        _RESERVED_ENTRY_SPEC_KEYS,
        _STUB_MODULE,
        _TARGET_ARGS_FLAG,
        _TARGET_ARGS_FLAG_LEGACY,
        _TARGET_ARGS_SEP,
        _cmd_unsafe_warn_lock,
        _cmd_unsafe_warned_elements,
        _is_managed_launch,
        _managed_invocation,
        _owned_control_plane_env,
        _repair_control_plane_entry,
        _reset_cmd_unsafe_warnings,
        _resolve_target_command,
        _spec_args,
        _unwrapped_from_prewrapped,
        _wrapped_target,
    )
    from kiro_crew.mcp_gateway.rewriter_overlay import (  # noqa: F401
        default_overlay_dir,
        default_socket_path,
        env_sidecar_dir,
        env_sidecar_name,
        overlay_ready,
        records_dir,
        resolve_overlay_dir,
        runtime_dir,
    )
    from kiro_crew.mcp_gateway.rewriter_spec import (  # noqa: F401
        _WINDOWS_CMD_LINE_LIMIT,
        UNPOOLABLE_SERVERS,
        _absolute_command_fault,
        _admit_launch,
        _build_stub_entry,
        _hashable_args,
        _kept_per_chat,
        _named_in_tools,
        _refusing_stub_entry,
        _report_withheld_env,
        is_unpoolable,
    )
    from kiro_crew.mcp_gateway.secret_uri import (  # noqa: F401
        routed_for_secret_reference,
        secret_reference_keys,
    )
    from kiro_crew.mcp_provenance import (  # noqa: F401
        WITHHELD_KEY,
        is_withheld_mute,
    )
    from kiro_crew.mcp_utils import mcp_server_alias  # noqa: F401
    from kiro_crew.sandbox import scrub_agent_denied_env  # noqa: F401
    from kiro_crew.security import is_sensitive_path  # noqa: F401


def _mark_declared_incomplete(approvals: LaunchApprovals | None) -> None:
    """This pass skipped a source, so it cannot tell that a server is gone."""
    if approvals is not None:
        approvals.declared_incomplete = True
