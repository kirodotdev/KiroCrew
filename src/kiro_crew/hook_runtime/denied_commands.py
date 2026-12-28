"""The denied-command tier's config resolution: the keystone state (which built-in
rules the owner turned on or off, and their own rules), the governance force-pin, and the effective regex set and operator notes the gate
passes to ``PolicyAuthority.is_denied``.

Composed onto ``kiro_crew.hooks``; see :mod:`kiro_crew.hook_runtime`.
"""

from __future__ import annotations

import json
from dataclasses import replace as dataclasses_replace
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from kiro_crew.hooks import (
        _DENIED_STATE_GEN,
        _DENIED_STATE_LAST_GOOD,
        _DENIED_STATE_LOCK,
        HooksConfig,
        logger,
        security,
    )


def _governance_pinned_command_ids(ctx: object) -> set[str]:
    """Return built-in command rule ids force-pinned by the active governance ceiling.

    Reads the boot-frozen ceiling (``ctx.governance``) ``commands``-scope deny
    patterns and maps the ones that pin a built-in rule to that rule's id, so
    ``_effective_denied`` can force-re-enable them even when the user opted out
    (tightest-wins). Returns ``set()`` on a standalone/ungoverned host.

    Fail-soft, mirroring ``_governance_denial``: a ``PlatformCompositionError``
    (a non-standalone host that could not compose) propagates fail-closed; any
    other error degrades to an empty set so a transient governance glitch cannot
    wedge every tool call out of ``_effective_denied``. The enterprise force-pin
    is also independently enforced by ``_governance_denial``'s commands-scope
    deny plane, so pins here are belt-and-suspenders.
    """
    from kiro_crew.platform.context import PlatformCompositionError

    # A profile that could not be loaded may have pinned a pin-only row and lost
    # its bind, so no bound-profile deny plane enforces it: refuse those rows.
    unloadable = security.unloadable_profile_pin_ids()
    try:
        return security.pinned_builtin_command_ids() | unloadable
    except PlatformCompositionError:
        raise
    except Exception:
        logger.debug("governance pin resolution failed", exc_info=True)
        return unloadable


def _publish_denied_state(key: str, text: str | None, gen: int) -> None:
    """Record (or with ``None`` clear) the last good state, unless a save landed after *gen*.

    The facade holds the state: ``_DENIED_STATE_LAST_GOOD`` (the last good
    ``denied_commands.json`` text per path, served when a later read raises) and
    ``_DENIED_STATE_GEN`` (per-path save count), both guarded by ``_DENIED_STATE_LOCK``.
    """
    with _DENIED_STATE_LOCK:
        if _DENIED_STATE_GEN.get(key, 0) != gen:
            return
        if text is None:
            _DENIED_STATE_LAST_GOOD.pop(key, None)
        else:
            _DENIED_STATE_LAST_GOOD[key] = text


def record_denied_state_save(path: object, text: str) -> None:
    """Record a completed save as the last good state and supersede reads begun before it."""
    key = str(path)
    with _DENIED_STATE_LOCK:
        _DENIED_STATE_GEN[key] = _DENIED_STATE_GEN.get(key, 0) + 1
        _DENIED_STATE_LAST_GOOD[key] = text


def load_denied_commands_state() -> dict:
    """Read the keystone ``denied_commands.json`` state (fail-soft to {}).

    The state (``{enabled_ids, disable_all, disabled_ids, user_added}``) lives in a
    keystone trust-root file the agent cannot write, NOT in ``config.json``.
    Returns ``{}`` (= the default: no built-in rule turned on, only governance pins
    and the floors enforced) if the file is absent, unreadable, or not a JSON
    object. A file saved with a leading UTF-8 byte-order mark, or as UTF-16 or
    UTF-32 (Windows PowerShell 5.1's default for ``Out-File`` and ``>``), is read
    like the same text in plain UTF-8. A file that is present but unusable logs a WARNING: the
    owner's ``user_added`` rules and the built-in rules they turned on drop out of
    the gate, and that must not happen quietly.

    A read that RAISES (a Windows sharing violation that outlasts the retry, or any
    other I/O error) is not an empty file: it serves the last state this process
    parsed from the same path, so the gate keeps the owner's rules. It serves that
    state's ``user_added`` rules and, as ``enabled_ids``, the built-in rules it had
    turned on (its ``enabled_ids`` less its ``disabled_ids``, none under
    ``disable_all``), and its ``scope`` stops, so a read that fails turns no rule
    on or off and moves no stop. Only with no
    earlier good read does it fall back to ``{}``.
    """
    return _read_denied_commands_state()[0]


def _read_denied_commands_state() -> tuple[dict, bool]:
    """:func:`load_denied_commands_state` and whether the file was read: ``False``
    when the read raised and the fallback was served."""
    from kiro_crew.config import loosening_provenance
    from kiro_crew.config.loader import denied_commands_path
    from kiro_crew.user_json import loads_user_json

    path = denied_commands_path()
    key = str(path)
    with _DENIED_STATE_LOCK:
        gen = _DENIED_STATE_GEN.get(key, 0)
    try:
        # Where the namespace sandbox seals this file, serve the gateway-endorsed copy
        # when the on-disk bytes differ or the file is missing or unreadable, so a
        # direct in-sandbox rewrite or delete of disable_all (or any key) is ignored;
        # the plain read off Linux.
        eff = loosening_provenance.reconciled_bytes(
            loosening_provenance.LEAF_DENIED_COMMANDS,
            path,
            loosening_provenance.read_regular_with_retry,
        )
    except OSError as exc:
        with _DENIED_STATE_LOCK:
            last_good = _DENIED_STATE_LAST_GOOD.get(key)
        if last_good is not None:
            logger.warning(
                "denied_commands.json could not be read (%s); keeping the last deny rules "
                "read from it.",
                type(exc).__name__,
            )
            return _last_good_rules(loads_user_json(last_good)), False
        logger.warning(
            "denied_commands.json could not be read (%s); its deny rules are not applied, "
            "only governance pins and the always-on floors are. Fix or re-save the file.",
            type(exc).__name__,
        )
        return {}, False
    if eff is None:
        _publish_denied_state(key, None, gen)
        return {}, True
    try:
        # The encoding ``json.loads`` picks for undecoded bytes: UTF-8 (one leading
        # mark dropped), or UTF-16 / UTF-32 as a Windows editor saves them. Decoded
        # strictly, so bytes that are not text in that encoding stay unusable.
        text = eff.decode(json.detect_encoding(eff))
        raw = json.loads(text)
    except Exception as exc:
        _publish_denied_state(key, None, gen)
        logger.warning(
            "denied_commands.json could not be read (%s); its deny rules are not applied, "
            "only governance pins and the always-on floors are. Fix or re-save the file.",
            type(exc).__name__,
        )
        return {}, True
    if not isinstance(raw, dict):
        _publish_denied_state(key, None, gen)
        logger.warning(
            "denied_commands.json is not a JSON object; its deny rules are not applied, "
            "only governance pins and the always-on floors are. Fix or re-save the file."
        )
        return {}, True
    _publish_denied_state(key, text, gen)
    return raw, True


def _last_good_rules(raw: object) -> dict:
    """The rules a last good state enforced: its ``user_added`` and the built-ins it turned on.

    ``enabled_ids`` carries only the rows that state resolved to on, so neither
    its ``disabled_ids`` nor its ``disable_all`` is needed to read it right, and
    neither is served.
    """
    parsed = HooksConfig.from_dict({"denied_commands": raw if isinstance(raw, dict) else {}})
    on = security.owner_enabled_rule_ids(
        parsed.denied_commands_enabled_ids,
        parsed.denied_commands_disabled_ids,
        parsed.denied_commands_disable_all,
    )
    served: dict = {"user_added": raw.get("user_added", []) if isinstance(raw, dict) else []}
    if on:
        served["enabled_ids"] = [i for i in parsed.denied_commands_enabled_ids if i in on]
    if isinstance(raw, dict) and isinstance(raw.get("scope"), dict):
        # Each rule's scope stop: dropping it would move a YOLO stop back to Trust.
        served["scope"] = raw["scope"]
    return served


def hooks_config_from_config_dict(hooks_section: dict) -> HooksConfig:
    """Build a ``HooksConfig`` for the gateway boot path.

    Parses the config.json ``hooks`` section for the flat hook keys, then
    OVERLAYS the denied-command opt-out state from the keystone
    ``denied_commands.json`` file (config.json's ``hooks.denied_commands`` is
    ignored — the keystone file is the sole source, so an agent that edits
    config.json cannot affect the deny ceiling).

    The confirm list is checked against the files on disk whatever the load
    kept: a load that stood in defaults can keep a base file's
    ``auto_approve_tools`` (and its own ``confirm_tools``) while dropping a torn
    overlay's ``confirm_tools``, and the gate must not approve from the half it
    kept (``HooksConfig.confirm_tools_unknown``).
    """
    from kiro_crew.platform.governance import confirm_tools_unknown

    merged = dict(hooks_section) if isinstance(hooks_section, dict) else {}
    merged["denied_commands"] = load_denied_commands_state()
    config = HooksConfig.from_dict(merged)
    return dataclasses_replace(config, confirm_tools_unknown=confirm_tools_unknown())


def splice_denied_commands(base: HooksConfig, denied_state: dict | None = None) -> HooksConfig:
    """Return *base* with only its denied-command fields taken from the keystone.

    The deny ceiling and the flat hook keys come from different files -- the
    agent-unwritable ``denied_commands.json`` and operator-editable
    ``config.json`` -- so whichever one changed, the other's contribution must
    survive. Both live-reload paths route through here: a Settings>Security write
    splices fresh keystone state onto the running config, and a ``config.json``
    hooks reload splices the CURRENT keystone state onto the freshly parsed flat
    keys. Without it, one write silently reverts the other half.

    *denied_state* defaults to reading the keystone.
    """
    state = load_denied_commands_state() if denied_state is None else denied_state
    parsed = HooksConfig.from_dict({"denied_commands": state})
    return dataclasses_replace(
        base,
        denied_commands_enabled_ids=parsed.denied_commands_enabled_ids,
        denied_commands_disabled_ids=parsed.denied_commands_disabled_ids,
        denied_commands_disable_all=parsed.denied_commands_disable_all,
        denied_commands_user_added=parsed.denied_commands_user_added,
    )


def resolve_effective_denied_regexes(
    config: "HooksConfig", ctx: object = None, *, include_governance_pins: bool = True
) -> list[str]:
    """Effective regex-tier denied set from a HooksConfig (module-level).

    Same resolution as ``HookManager._effective_denied`` but usable by callers
    that hold a config rather than a HookManager (e.g. cron command vetting in
    ``mcp_cron``). A built-in rule is on only while the owner turned it on
    (``enabled_ids``, less ``disabled_ids``, none under ``disable_all``); the
    owner's ``user_added`` rules apply, and governance pins are force-added
    (tightest-wins).

    ``include_governance_pins=False`` resolves the set the USER's own opt-out
    state would produce on its own. Enforcement must never use it — dropping
    pins is exactly the opt-out a pin exists to refuse. It answers a different
    question: comparing a deny against both sets tells a caller whether the
    match came ONLY from a pin, i.e. whether the block is policy state (which a
    later loosening reverses) or a rule the user is enforcing themselves.
    """
    return security.compute_effective_denied(
        list(security.BUILTIN_DENIED_RULES) + security.edition_denied_rules(),
        config.denied_commands_disabled_ids,
        config.denied_commands_disable_all,
        [p.pattern for p in config.denied_commands_user_added if p.enabled],
        _governance_pinned_command_ids(ctx) if include_governance_pins else (),
        enabled_ids=config.denied_commands_enabled_ids,
    )


def resolve_denied_notes(config: "HooksConfig") -> dict[str, str]:
    """Map each annotated, enabled user pattern to its operator note.

    The note is what the refusal shows INSTEAD of leaving the agent to infer
    intent from a raw regex — e.g. "use --maxdepth, or rg/fd" rather than a
    40-character character-class soup. Keyed by pattern because that is the only
    identity the matcher carries into ``security.is_denied``; ids are not
    threaded through the regex tier.

    Only enabled rules with a non-blank note appear. Built-in rules are absent
    on purpose: their ``description`` is catalog documentation aimed at the
    Settings reader, not remediation aimed at the caller, so promoting it into
    every refusal would change the text of rules the operator never annotated.

    A note containing :data:`security.DENY_REASON_MATCH_PREFIX` is DROPPED. The
    note is emitted on its own line, and ``RecoveryCard.tsx`` parses refusals with
    a GLOBAL per-line regex, so such a note would be read as a second, fabricated
    deny pattern. The guard uses the COLON-terminated form, not the emitted prefix:
    the regex treats the space after the colon as optional, so
    ``"Blocked by security policy:forged"`` parses as a refusal line without
    containing the emitted prefix. The add endpoint rejects this at write time;
    this guard is the one that holds for a keystone file the operator edited by
    hand. Fail-safe direction: lose the note, keep the pattern.
    """
    return {
        p.pattern: p.note.strip()
        for p in config.denied_commands_user_added
        if p.enabled
        and p.pattern
        and p.note.strip()
        and security.DENY_REASON_MATCH_PREFIX not in p.note
    }


def effective_denied_regexes_from_config() -> list[str]:
    """Resolve the effective denied set from on-disk state.

    Convenience for surfaces with neither a HookManager nor a parsed config in
    hand (cron vetting). The denied-command state comes from the keystone
    ``denied_commands.json`` (NOT config.json). Fail-soft: on any load error, falls
    back to the default set, the ceiling's pins (``default_effective_denied``), so a
    glitch turns no built-in rule on and never drops a pin.
    """
    try:
        cfg = HooksConfig.from_dict({"denied_commands": load_denied_commands_state()})
        return resolve_effective_denied_regexes(cfg)
    except Exception:
        logger.debug("effective denied-set load failed; failing closed", exc_info=True)
        return security.default_effective_denied()


def owner_enabled_builtin_ids() -> frozenset[str]:
    """The built-in rule ids the owner turned on in the keystone, read now.

    For a surface with no HookManager that applies only the built-in rules
    (computer-use typed text). Fail-soft to the default, no rule turned on.
    Synchronous: it reads the keystone file, so an async caller offloads it.
    """
    try:
        cfg = HooksConfig.from_dict({"denied_commands": load_denied_commands_state()})
    except Exception:
        logger.debug("denied-command state load failed; no rule turned on", exc_info=True)
        return frozenset()
    return security.owner_enabled_rule_ids(
        cfg.denied_commands_enabled_ids,
        cfg.denied_commands_disabled_ids,
        cfg.denied_commands_disable_all,
    )
