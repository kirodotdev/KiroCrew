"""Write, clear and recover the workspace ``cli.json`` overlay a kiro-family harness reads at spawn.

The effort and Tool Search keys of ``<work_dir>/.kiro/settings/cli.json``: the file
writers and readers, and the ``AcpProvider`` members that apply the session's level and
Tool Search choice to it before every spawn.

Each function here whose first parameter is ``self`` is an ``AcpProvider`` method: the
class binds it by name, so it reads and writes the session's own state on the instance,
and a patch of the method on the class or on an instance reaches every caller.

Instance fields written: ``_effort_overlay_clear_pending``, ``_effort_overlay_recovered``,
``_effort_overlay_too_large``, ``_effort_per_model``.

Instance fields read: ``_client``, ``_tool_search``, ``_tool_search_min_pct``,
``_tool_search_min_tokens``.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING

from kiro_crew import workspace_cli_publish
from kiro_crew.acp.runtime_models import DEFAULT_MODEL
from kiro_crew.acp.types import ACP_BACKENDS_EFFORT_OVERLAY, ACP_BACKENDS_TOOL_SEARCH_OVERLAY
from kiro_crew.agent_sdk.tool_search import (
    TOOL_SEARCH_DEFAULT_MIN_PCT,
    TOOL_SEARCH_DEFAULT_MIN_TOKENS,
    clamp_min_pct,
    clamp_min_tokens,
)
from kiro_crew.atomic_write import atomic_write
from kiro_crew.bounded_read import NotRegularFileError
from kiro_crew.effort import effort_settings_key
from kiro_crew.workspace_cli_settings import (
    CLI_SETTINGS_LOCK_ACTION_TIMEOUT_SECS,
    CLI_SETTINGS_LOCK_TIMEOUT_SECS,
    workspace_cli_settings_lock,
)

if TYPE_CHECKING:
    from kiro_crew.providers.acp import AcpProvider

#: The provider's own logger: this code logged under that name before the split.
logger = logging.getLogger("kiro_crew.providers.acp")


#: Decoding for the workspace ``cli.json``. The file can be a person's own
#: workspace settings, and Windows editors save UTF-8 with a byte-order mark,
#: which ``json.loads`` refuses on decoded text. A refused file takes none of
#: Kiro Crew's keys (:func:`_load_for_merge`), so every reader drops one leading
#: mark. Writers emit plain UTF-8.
_CLI_JSON_ENCODING = "utf-8-sig"

#: What reading a cli.json that is not JSON text raises: bytes that do not decode
#: (a file saved as UTF-16, say) or text that does not parse.
_NOT_JSON_TEXT = (json.JSONDecodeError, UnicodeDecodeError)

#: A settings file is kilobytes. Past this Kiro Crew neither reads it nor
#: rewrites it: the repository can track a ``cli.json`` of any size, and a
#: whole-file read and parse of it holds the shared settings lock for as long as
#: that takes and grows memory with the file. A larger file is left unread and
#: unchanged, so none of Kiro Crew's own keys land in it. The same ceiling bounds
#: the bytes a rewrite would publish, because an indented rewrite of a file just
#: under it can grow past it and the next read would then refuse the file this
#: module wrote.
_CLI_JSON_MAX_BYTES = 1024 * 1024


class _OverlayTooLarge(ValueError):
    """The workspace cli.json, or the document a write would publish, passes the ceiling.

    A ``ValueError`` that is not ``json.JSONDecodeError`` on purpose:
    :func:`_clear_cli_overlay_effort` reads a file that does not parse as naming no
    effort, and an oversized file may still name one.
    """


class _OverlayUnmergeable(ValueError):
    """The workspace cli.json is one a writer leaves as it is, writing none of its keys.

    It does not decode or parse, or is not a JSON object (a person's settings with a
    typo, which a merge into ``{}`` would lose), or it is a link, not a regular file, or
    a file the credential gate refuses.
    """


def _load_for_merge(cli_json: Path) -> dict:
    """The workspace cli.json as the document a writer merges its keys into; ``{}`` if absent.

    Raises :class:`_OverlayUnmergeable`, :class:`_OverlayTooLarge`, and any other
    ``OSError``: a rewrite of a file that was not read would drop the keys it holds.
    """
    try:
        document = _load_cli_json(cli_json)
    except FileNotFoundError:
        return {}
    except workspace_cli_publish.CliJsonRefused as exc:
        raise _OverlayUnmergeable(str(exc)) from exc
    except NotRegularFileError as exc:
        raise _OverlayUnmergeable(
            f"{cli_json} is not a regular file; it is left unchanged"
        ) from exc
    except _NOT_JSON_TEXT as exc:
        raise _OverlayUnmergeable(
            f"{cli_json} does not read as JSON ({exc}); it is left unchanged"
        ) from exc
    if not isinstance(document, dict):
        raise _OverlayUnmergeable(f"{cli_json} is not a JSON object; it is left unchanged")
    return document


def _load_cli_json(cli_json: Path) -> object:
    """Parse *cli_json* after reading at most ``_CLI_JSON_MAX_BYTES`` bytes of it.

    Read through the credential gate and non-blocking
    (:func:`workspace_cli_publish.read_settings`, whose errors it raises). Raises
    :class:`_OverlayTooLarge` for a larger file without reading the rest, and one of
    ``_NOT_JSON_TEXT`` when it does not decode or parse.
    """
    raw = workspace_cli_publish.read_settings(cli_json, _CLI_JSON_MAX_BYTES + 1)
    if len(raw) > _CLI_JSON_MAX_BYTES:
        raise _OverlayTooLarge(f"{cli_json} is larger than {_CLI_JSON_MAX_BYTES} bytes")
    return json.loads(raw.decode(_CLI_JSON_ENCODING))


def _publish_cli_json(
    cli_json: Path, document: dict, *, expected: workspace_cli_publish.Identity | None
) -> None:
    """Atomically replace *cli_json* with *document*, refusing one past the ceiling.

    Through :func:`workspace_cli_publish.publish`, against *expected*, the snapshot
    taken before the read; its refusals to replace raise :class:`_OverlayUnmergeable`.
    """
    text = json.dumps(document, indent=2)
    if len(text) > _CLI_JSON_MAX_BYTES:  # ``json.dumps`` is ASCII, so characters are bytes
        raise _OverlayTooLarge(f"{cli_json} would exceed {_CLI_JSON_MAX_BYTES} bytes")
    try:
        # ``atomic_write`` read at call time, so a patch of this module's name holds.
        workspace_cli_publish.publish(cli_json, text, expected=expected, write=atomic_write)
    except workspace_cli_publish.CliJsonNotReplaceable as exc:
        raise _OverlayUnmergeable(str(exc)) from exc


def _canonical(document: dict) -> str:
    """*document* as text that tells ``1`` from ``True`` and ``5`` from ``5.0``."""
    return json.dumps(document, sort_keys=True)


def _merge_into_cli_json(cli_json: Path, merge: Callable[[dict], None]) -> None:
    """Apply *merge* to the workspace cli.json and publish the result, under the caller's lock.

    Snapshot before the read, so a save made after it is kept: the publish raises
    :class:`workspace_cli_publish.CliJsonChanged`, a write that did not land. A merge
    that changes nothing writes nothing, so a tracked ``cli.json`` stays byte for byte.
    """
    expected = workspace_cli_publish.snapshot(cli_json)
    document = _load_for_merge(cli_json)
    before = _canonical(document)
    merge(document)
    if expected is not None and _canonical(document) == before:
        return
    _publish_cli_json(cli_json, document, expected=expected)


def _write_cli_overlay(
    work_dir: Path,
    model: str,
    effort: str,
    *,
    timeout: float = CLI_SETTINGS_LOCK_TIMEOUT_SECS,
) -> None:
    """Write a workspace cli.json overlay so kiro-cli applies effort at spawn.

    Path: ``<work_dir>/.kiro/settings/cli.json``. Workspace settings override
    the global ``~/.kiro/settings/cli.json``, so nothing here touches the user's
    global kiro settings. The overlay's scope is that WORK DIRECTORY, not a
    session: every session served by one runtime shares the work dir, so the
    file is shared by all of them, and kiro-cli reads it only at spawn. A write
    therefore reaches no session that is already running -- it lands on the next
    respawn, and then for every session that respawn serves. Merge-safe and
    idempotent — safe to call before every spawn.

    Its unit of state is therefore ``(work_dir, model)`` and never
    ``(session, model)``: two sessions on one runtime running the same model have
    one entry between them, and the last write is the one a respawn reads.
    Nothing reaches this writer except :class:`AcpProvider`, which is the object
    that spawns the runtime and so always owns it, which is why a live effort
    change is pushed to the running session separately
    (:meth:`AcpProvider.change_effort`) rather than through this file. A session
    that joins a runtime it did not spawn has no path here at all today; if one
    is added, it needs to say that its write cannot reach the running process.

    The effort sub-key is family-specific (``effort_settings_key``): Claude
    models use ``output_config``, GPT and Ergo models use ``reasoning`` — kiro-cli
    silently ignores the wrong key, so the shape must match the model.

    Format::

        {"chat.modelDefaults": {"<model>": {"<key>": {"effort": "<level>"}}}}

    A file that does not parse, or is not a JSON object, is left as it is
    (:func:`_load_for_merge` raises :class:`_OverlayUnmergeable`).
    """

    def merge(existing: dict) -> None:
        model_defaults = existing.get("chat.modelDefaults")
        if not isinstance(model_defaults, dict):
            model_defaults = {}
        model_cfg = model_defaults.get(model)
        if not isinstance(model_cfg, dict):
            model_cfg = {}
        key = effort_settings_key(model)
        effort_cfg = model_cfg.get(key)
        if not isinstance(effort_cfg, dict):
            effort_cfg = {}
        effort_cfg["effort"] = effort
        model_cfg[key] = effort_cfg
        # Recovery checks output_config first, so leaving effort under both family
        # keys can resurrect a stale value after restart.
        other_key = "reasoning" if key == "output_config" else "output_config"
        other_effort_cfg = model_cfg.get(other_key)
        if isinstance(other_effort_cfg, dict) and "effort" in other_effort_cfg:
            other_effort_cfg.pop("effort")
            if not other_effort_cfg:
                model_cfg.pop(other_key, None)
        model_defaults[model] = model_cfg
        existing["chat.modelDefaults"] = model_defaults

    with workspace_cli_settings_lock(work_dir, timeout=timeout) as cli_json:
        _merge_into_cli_json(cli_json, merge)


# The thresholds and their clamps live in ``agent_sdk.tool_search`` so the
# wire channel (KAS) and the overlay channel (kiro-cli) read one definition; the
# names stay importable here because tests and the config mirror pin them.
_clamp_min_pct = clamp_min_pct
_clamp_min_tokens = clamp_min_tokens


def _write_tool_search_overlay(
    work_dir: Path,
    enabled: bool,
    min_pct: object = TOOL_SEARCH_DEFAULT_MIN_PCT,
    min_tokens: object = TOOL_SEARCH_DEFAULT_MIN_TOKENS,
) -> None:
    """Write kiro Tool Search settings into the workspace cli.json overlay.

    Path: ``<work_dir>/.kiro/settings/cli.json`` — the SAME overlay used for
    effort, with the same scope: the work directory, which every session on a
    runtime shares, read by kiro-cli only at spawn (see
    :func:`_write_cli_overlay`). Workspace settings override the global
    ``~/.kiro/settings/cli.json``, so this never mutates the user's global kiro
    settings.

    This file is the kiro-cli (Rust engine) channel only. KAS never opens it: its
    Tool Search setting rides the ACP ``initialize`` request instead (see
    :mod:`kiro_crew.agent_sdk.tool_search`), which is why the writer is
    scoped to ``ACP_BACKENDS_TOOL_SEARCH_OVERLAY`` and not to every kiro-family
    host.

    Tool Search (https://kiro.dev/docs/cli/mcp/tool-search/) loads MCP tool
    specs on demand ("search-and-call") instead of sending every spec each
    turn. Deferral costs a round-trip: a deferred tool's spec is absent from the
    model's tool list, so the first direct call fails and the model has to load
    it with ``tool_search`` before retrying. That trade only pays once the specs
    are actually large, which is what *min_pct* (percent of the context window)
    and *min_tokens* express — kiro-cli activates deferral when EITHER is
    exceeded. Both are configurable (``agent.tool_search_min_pct`` /
    ``tool_search_min_tokens``) and default to kiro-cli's own thresholds; a
    small install therefore keeps its full tool specs and never pays the
    round-trip, while a heavy one still defers. Setting both to 0 restores
    unconditional deferral.

    The flag is written deterministically for BOTH true and false so the
    Kiro Crew toggle stays authoritative regardless of any value in the user's
    global kiro settings, and the thresholds are written EXPLICITLY rather than
    omitted — an earlier build forced them to 0, and leaving that behind would
    silently keep deferral unconditional on an already-configured machine.

    Merge-safe and idempotent — preserves the effort ``chat.modelDefaults`` keys
    and any other settings already present, and leaves a file that does not parse,
    or is not a JSON object, as it is (:class:`_OverlayUnmergeable`). kiro cli.json
    uses flat dotted keys (e.g. ``"chat.modelDefaults"``), so the Tool Search keys
    are written flat to match.
    """

    def merge(existing: dict) -> None:
        existing["toolSearch.enabled"] = bool(enabled)
        if enabled:
            existing["toolSearch.minPct"] = _clamp_min_pct(min_pct)
            existing["toolSearch.minTokens"] = _clamp_min_tokens(min_tokens)
        else:
            # Drop the thresholds when disabling so nothing is left behind that
            # would take effect if a later build flips the global default on.
            existing.pop("toolSearch.minPct", None)
            existing.pop("toolSearch.minTokens", None)

    with workspace_cli_settings_lock(work_dir) as cli_json:
        _merge_into_cli_json(cli_json, merge)


def _clear_cli_overlay_effort(
    work_dir: Path, model: str, *, timeout: float = CLI_SETTINGS_LOCK_ACTION_TIMEOUT_SECS
) -> bool:
    """Remove the effort entry for *model* from the workspace cli.json overlay.

    Merge-safe: leaves other models' settings intact and drops now-empty
    containers. No-op when the file or entry is absent.

    Returns whether the overlay holds no effort for *model* once this returns.
    False means the shared settings lock could not be taken, which with the
    ACTION ceiling means a stuck holder rather than the routine contention the
    startup ceiling sees -- projection's own critical section is sub-second. That
    distinction is what keeps this answer two-valued: a failure mode that happens
    by design would need a third state, and one that means "something is wrong"
    does not. A start passes the startup *timeout* instead and keeps its own
    retry for the False (:func:`_clear_default_overlay_entry`). BLOCKING on the
    event loop for that ceiling would freeze every session, so every caller must
    reach this off the loop.

    Every other exit is a success: an absent file, an absent entry, a removed
    entry and a malformed file all leave the overlay naming no effort for *model*.
    The file is rewritten only when a level was removed, so one the writers leave
    as it is (a link) answers True when it names no level for *model*. A file saved
    after the read, or one the credential gate refuses, answers False: it is left as
    it is and may still name a level.
    """
    try:
        with workspace_cli_settings_lock(work_dir, timeout=timeout) as cli_json:
            return _clear_once(cli_json, model)
    except (_OverlayTooLarge, _OverlayUnmergeable) as exc:
        # The file is left as it was (too large, or a link or not a regular
        # file) and may still name a level for *model*: the clear did not
        # happen, which is the False this function answers.
        logger.warning("ACP effort overlay clear refused: %s", exc)
        return False
    except OSError:
        logger.debug("ACP effort overlay clear failed", exc_info=True)
        return False
    return True


def _clear_once(cli_json: Path, model: str) -> bool:
    """One read and, when it finds a level for *model*, one publish of the clear, under the lock.

    Answers as :func:`_clear_cli_overlay_effort` does. Raises
    :class:`workspace_cli_publish.CliJsonChanged` when the file was saved after the
    read, and what :func:`_publish_cli_json` raises.
    """
    if not cli_json.exists():
        return True
    expected = workspace_cli_publish.snapshot(cli_json)
    if expected is None:
        return True
    try:
        data = _load_cli_json(cli_json)
    except (*_NOT_JSON_TEXT, NotRegularFileError):
        # A malformed file, or a FIFO or folder at the name, names no
        # effort for any model, and ``_read_cli_overlay`` reads it as
        # ``{}`` too, so a respawn re-seeds nothing. The postcondition
        # already holds.
        return True
    except OSError:
        # The file EXISTS and this call holds the lock, so a read that
        # fails here is transient IO (a Windows sharing violation, say) or
        # the credential gate's refusal, NOT an absent entry: the level may
        # well still be on disk. Reporting success would be the silent stale
        # reload this function's own return value exists to prevent.
        logger.debug("ACP effort overlay read failed", exc_info=True)
        return False
    if not isinstance(data, dict):
        return True
    model_defaults = data.get("chat.modelDefaults")
    if not isinstance(model_defaults, dict):
        return True
    model_cfg = model_defaults.get(model)
    if not isinstance(model_cfg, dict):
        return True
    # Clear whichever sub-key holds effort. Sweep both known shapes so a
    # model whose family key changed (or an overlay written by an older
    # build) is fully cleaned up, not just the current-family key.
    removed = False
    for key in ("output_config", "reasoning"):
        effort_cfg = model_cfg.get(key)
        if isinstance(effort_cfg, dict):
            if "effort" in effort_cfg:
                effort_cfg.pop("effort")
                removed = True
            if not effort_cfg:
                model_cfg.pop(key)
    if not removed:
        # No level to remove: the postcondition holds without a write, so
        # a file the writers leave as it is (a link) does not turn this
        # no-op into a refusal that would keep Default from landing.
        return True
    if not model_cfg:
        model_defaults.pop(model)
    _publish_cli_json(cli_json, data, expected=expected)
    return True


def _read_cli_overlay(work_dir: Path) -> dict[str, str]:
    """Recover ``{model: level}`` from an existing workspace cli.json overlay.

    Called on provider init so a server restart (which loses in-memory slot
    state) still reflects the effort kiro-cli will actually use. Returns ``{}``
    when the file is missing, malformed, or has no effort entries.
    """
    cli_json = work_dir / ".kiro" / "settings" / "cli.json"
    if not cli_json.exists():
        return {}
    try:
        data = _load_cli_json(cli_json)
    except (*_NOT_JSON_TEXT, OSError, _OverlayTooLarge):
        return {}
    if not isinstance(data, dict):
        return {}
    model_defaults = data.get("chat.modelDefaults")
    if not isinstance(model_defaults, dict):
        return {}
    out: dict[str, str] = {}
    for model, cfg in model_defaults.items():
        if not isinstance(cfg, dict):
            continue
        # Effort lives under output_config (Claude) or reasoning (GPT, Ergo); read
        # whichever is present so recovery works for both families.
        for key in ("output_config", "reasoning"):
            eff_cfg = cfg.get(key)
            if isinstance(eff_cfg, dict):
                eff = eff_cfg.get("effort")
                if isinstance(eff, str) and eff:
                    out[model] = eff
                    break
    return out


async def _recover_effort_overlay(self: AcpProvider) -> None:
    """Fill the effort map from the levels the workspace overlay already holds.

    Once per provider, on its first start: after a gateway restart the map then
    names what kiro-cli will run. Caller-provided overrides win -- only gaps are
    filled. A later restart of the same provider does not read again, because the
    file is keyed by work dir and another chat's last pick would otherwise be
    adopted as this chat's own.

    The overlay's own readers only (``ACP_BACKENDS_EFFORT_OVERLAY``): read back by
    a harness that never opens the file (KAS), it would start a new chat at
    whatever level another chat in the same work dir picked last. Such a harness
    takes its level from the factory alone.

    The read is bounded (``_CLI_JSON_MAX_BYTES``) and runs in a worker thread, so
    the file is never opened on the event loop; the map is filled back on the loop.
    """
    if self._effort_overlay_recovered or self._client.backend not in ACP_BACKENDS_EFFORT_OVERLAY:
        return
    self._effort_overlay_recovered = True
    try:
        recovered = await asyncio.to_thread(_read_cli_overlay, self._client._work_dir)
    except Exception:
        logger.debug("ACP effort overlay recovery failed", exc_info=True)
        return
    if self._effort_overlay_clear_pending:
        # A recorded Default whose clear has not landed yet: adopting the level
        # would have this provider write it back on every later start.
        recovered.pop(self._effort_model, None)
    for model, level in recovered.items():
        self._effort_per_model.setdefault(model, level)


async def _clear_default_overlay_entry(self: AcpProvider) -> None:
    """Remove the session's model from the overlay, once, for a Default the slot recorded.

    The dashboard's effort route records Default without the live clear
    (:meth:`AcpProvider.clear_effort`) when no session is running, and marks the
    slot; the slot's next spawn hands the mark here as ``clear_effort_overlay``.
    Without it this start would read back the level the slot's earlier pick left in
    the shared file (:func:`_recover_effort_overlay`), and kiro-cli would run it
    while every surface shows the default. A level the session inherits (a crew,
    role or chat default) is written again afterwards by
    :func:`_apply_effort_overlay`.

    Only the overlay's own readers, and only a pinned model: an unpinned session has
    no model id until kiro-cli names one at spawn, so its entry cannot be found and
    the mark is dropped. A clear the lock refused keeps the mark pending, so the
    next start of this provider tries again and the slot keeps its mark.
    """
    if not self._effort_overlay_clear_pending:
        return
    model = self._effort_model
    if self._client.backend not in ACP_BACKENDS_EFFORT_OVERLAY or model in ("", DEFAULT_MODEL):
        self._effort_overlay_clear_pending = False
        return
    if await asyncio.to_thread(
        _clear_cli_overlay_effort,
        self._client._work_dir,
        model,
        timeout=CLI_SETTINGS_LOCK_TIMEOUT_SECS,
    ):
        self._effort_overlay_clear_pending = False
        return
    logger.warning(
        "ACP effort overlay NOT cleared for a recorded default (model=%s): the "
        "workspace overlay was busy; the next start tries again",
        model,
    )


def _apply_effort_overlay(
    self: AcpProvider, *, timeout: float = CLI_SETTINGS_LOCK_TIMEOUT_SECS
) -> bool:
    """Write the kiro workspace cli.json overlay for (current model, effort).

    Written only for the harnesses that READ it (``ACP_BACKENDS_EFFORT_OVERLAY``
    — kiro-cli takes effort from this file at spawn); every other harness takes
    its level live, KAS as the ``effortLevel`` config option. Also a no-op when
    the model is not effort-capable or no level resolves. Called from ``start()``
    before every (re)spawn so resume/restart keeps the same level, and never from
    the constructor, which runs on the event loop.

    KAS is not written: the file is shared by every session in the work dir and
    the first start reads it back, so a level one KAS chat left there would start
    the next one. A KAS slot's own level survives a gateway restart through the
    slot's metadata instead, which the factory hands back as its override.

    Membership rather than "not claude": the companion reads and clears (provider
    start-up recovery, :meth:`change_effort`, :meth:`clear_effort`) are gated on the
    same set, so a wider gate here writes an overlay for a harness they never
    reach — a stale file left in the user's workspace.
    """
    if self._client.backend not in ACP_BACKENDS_EFFORT_OVERLAY:
        return True
    model = self._effort_model
    level = self._resolve_effort()
    if not model or not level:
        return True
    try:
        _write_cli_overlay(self._client._work_dir, model, level, timeout=timeout)
    except Exception as exc:
        # The FILE is what a respawn reads, so a caller that reports a live
        # change on a failed write promises a level the next reset undoes. A file
        # past the ceiling, or one the writers leave as it is (it does not read, or
        # is a link), is the exception: no write lands there until the file
        # changes, so the level goes live instead. Any other failure, a lost lock
        # say, leaves the last answer standing.
        if isinstance(exc, (_OverlayTooLarge, _OverlayUnmergeable)):
            self._effort_overlay_too_large = True
        logger.warning("ACP effort overlay write failed", exc_info=True)
        return False
    self._effort_overlay_too_large = False
    logger.debug("ACP effort overlay applied: model=%s effort=%s", model, level)
    return True


def _apply_tool_search_overlay(self: AcpProvider) -> None:
    """Write the kiro Tool Search setting into the workspace cli.json overlay.

    Tool Search is read from this file at spawn by kiro-cli's Rust engine
    only, so the write is scoped to ``ACP_BACKENDS_TOOL_SEARCH_OVERLAY`` --
    narrower than ``ACP_BACKENDS_KIRO_FAMILY``, because KAS is in the kiro
    family but takes this setting over the wire instead
    (:meth:`_tool_search_settings`). A no-op as well when no toggle value was
    supplied (``self._tool_search is None``). Called before every (re)spawn
    so resume/restart keeps the same setting.
    """
    if self._client.backend not in ACP_BACKENDS_TOOL_SEARCH_OVERLAY:
        return
    if self._tool_search is None:
        return
    try:
        _write_tool_search_overlay(
            self._client._work_dir,
            self._tool_search,
            self._tool_search_min_pct,
            self._tool_search_min_tokens,
        )
        # The interpolated values are a bool and two integer thresholds, plus a
        # path. Semgrep matches on the word "tokens" in the message string, not
        # on the arguments; the setting names are kept verbatim so the log line
        # greps against the kiro settings it writes.
        logger.debug(  # nosemgrep: python-logger-credential-disclosure
            "ACP MCP Tool Search overlay applied: enabled=%s minPct=%s minTokens=%s (%s)",
            self._tool_search,
            self._tool_search_min_pct,
            self._tool_search_min_tokens,
            self._client._work_dir / ".kiro" / "settings" / "cli.json",
        )
    except Exception:
        logger.warning("ACP tool-search overlay write failed", exc_info=True)
