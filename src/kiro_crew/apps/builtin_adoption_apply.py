"""STAGE and APPLY passes of built-in adoption (see ``builtin_adoption``).

APPLY, per pin in name order, under the app's lifecycle lock:

0. recovery of a hard-killed swap, then the crash windows a ``granting`` marker names;
1. eligibility of the record (E2); a ledger that is ``staged`` for the pin commit;
   the app's core-owned legacy state move, if it has one, sealed
   (``legacy_state_moves``), else the swap waits for the next boot;
2. the staged artifact copied into a private temp dir and ``treeSha256`` verified
   on that copy; the tree checks (E7, E8, E10), host (E3, E5), admission (E4) and
   permission parity (E9), against the pin row's frozen copy once the wheel copy is
   gone (``builtin_adoption_baseline``);
3. the trust plan (E6) and ONE trust-writer transaction: grant plus ``granting``
   marker;
4. the swap (``manager.adopt_builtin_record``); on failure exactly what step 3 wrote
   is rolled back; on success the marker becomes ``adopted``.

APPLY consumes only a ``staged`` ledger. STAGE never mutates a record; it also
re-checks a pin blocked by a host-side refusal from its kept artifact, after the
listener serves, and marks it ``staged`` once the refusal has cleared. Its retry
state is the data-home ledger, with a deterministic backoff (5 minutes, doubling,
capped at 24 hours, at one hour once the wheel copy is gone) on an injected clock. Every transition writes one SEL row and
one log line.
"""

from __future__ import annotations

import asyncio
import logging
import os
import shutil
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta, timezone
from functools import partial
from pathlib import Path
from typing import Any

from kiro_crew.apps.builtin_adoption_baseline import (
    GrantBaseline,
    no_copy_baseline,
    no_copy_limit_input,
    wheel_copy_ships,
)
from kiro_crew.apps.builtin_adoption_checks import (
    NEVER_RETRIED_CODES,
    RECHECKED_CODES,
    TRANSIENT_CODES,
    admission_refusal,
    host_refusal,
    needs_newer_sdk,
    permission_refusal,
    pinned_tree_refusal,
    plan_grant,
)
from kiro_crew.apps.builtin_adoption_fetch import (
    AdoptionRefused,
    StagedArtifact,
    link_free_below_home,
    materialize_verified_tree,
    private_temp_dir,
    stage_pin,
    staged_location,
)
from kiro_crew.apps.builtin_adoption_markers import AdoptionMarker, LegacyNav
from kiro_crew.apps.builtin_adoption_pins import (
    HOST_GRANTS_KEY,
    AdoptionPin,
    frozen_limit_input,
    load_adoption_pins,
)
from kiro_crew.apps.builtin_adoption_state import (
    AdoptionLedger,
    GrantPlan,
    TrustConflict,
    finalize_marker,
    legacy_nav_of,
    read_adoption_markers,
    read_base_adoption_nav,
    read_ledger,
    record_legacy_nav,
    rollback_grant_and_marker,
    write_grant_and_marker,
    write_ledger,
)
from kiro_crew.apps.legacy_state_moves import seal_adopted, sealed_for_adoption
from kiro_crew.sandbox import SandboxUnavailableError

logger = logging.getLogger("kiro_crew.apps.builtin_adoption")

BACKOFF_BASE = timedelta(minutes=5)
BACKOFF_CAP = timedelta(hours=24)
#: The same for an app this build ships no copy of: it is away until a fetch works.
GONE_BACKOFF_CAP = timedelta(hours=1)


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _git_available() -> bool:
    return shutil.which("git") is not None


def audit(name: str, commit: str, outcome: str, *, path: str = "-", code: str = "") -> None:
    """One SEL row for one adoption transition. Repository URLs are never logged."""
    try:
        from kiro_crew.sel import sel

        sel().log_api_access(
            caller="app_adoption",
            operation="app_builtin_adoption",
            outcome=outcome,
            resources=f"name={name!r} commit={commit[:12]} path={path} code={code or '-'}",
        )
    except Exception:  # noqa: BLE001 - losing the audit line must not change the outcome
        logger.warning("could not audit the adoption of %r", name, exc_info=True)


def _parse_iso(value: str) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=timezone.utc)


def backoff_after(attempts: int) -> timedelta:
    """The wait after the *attempts*-th consecutive transient failure."""
    if attempts < 1:
        return timedelta(0)
    return min(BACKOFF_BASE * (2 ** min(attempts - 1, 16)), BACKOFF_CAP)


# --------------------------------------------------------------------------- #
# STAGE
# --------------------------------------------------------------------------- #


def _record_builtin_owned(name: str) -> bool:
    from kiro_crew.apps.manager import builtin_owns_installed

    return builtin_owns_installed(name)


def _shipped_manifest(name: str) -> Any:
    from kiro_crew.apps.execution import _shipped_builtin_apps
    from kiro_crew.apps.manifest import AppManifest

    for root, manifest_name in _shipped_builtin_apps():
        if manifest_name == name:
            try:
                return AppManifest.from_json_file(root / "app.json")
            except Exception:  # noqa: BLE001 - an unreadable wheel manifest has no version
                return None
    return None


def _load_manifest(tree: Path) -> Any:
    from kiro_crew.apps.manifest import AppManifest

    try:
        return AppManifest.from_json_file(tree / "app.json")
    except Exception:  # noqa: BLE001 - an unparseable manifest is an identity mismatch
        return None


def _tree_checks(pin: AdoptionPin, tree: Path) -> str | None:
    """The deterministic checks STAGE runs early, on its throwaway verified copy."""
    from kiro_crew.apps.manager import _read_installed

    record = _read_installed(pin.name)
    return pinned_tree_refusal(
        pin,
        _load_manifest(tree),
        tree,
        shipped_manifest=_shipped_manifest(pin.name),
        record_version=record.version if record is not None else "",
        frozen_servers=no_copy_limit_input(pin, "mcpServers"),
    )


def _stage_skip(ledger: AdoptionLedger | None, now: datetime, *, gone: bool) -> bool:
    if ledger is None:
        return False
    if ledger.state in ("staged", "adopted"):
        return True
    if ledger.state == "blocked":
        # A host-side refusal is re-checked from the artifact it kept; any other never.
        return not (ledger.staged and ledger.reason in RECHECKED_CODES | TRANSIENT_CODES)
    due = _parse_iso(ledger.next_attempt_at)
    if due is None or now >= due:
        return False
    # A release that still shipped the copy may have saved a wait of a day: with the copy
    # *gone* the app is away for it, so this one is not waited out.
    return not (gone and due - now > GONE_BACKOFF_CAP)


def _stage_one_sync_prelude(pin: AdoptionPin) -> AdoptionLedger | None:
    ledger = read_ledger(pin.name)
    if ledger is not None and ledger.commit != pin.commit:
        ledger = None  # a new pin starts over
    return ledger


async def _stage_one(pin: AdoptionPin, now: datetime) -> str:
    if needs_newer_sdk(pin):
        return "held"  # this build can never apply it, so nothing is fetched
    if not await asyncio.to_thread(_record_builtin_owned, pin.name):
        return "skipped"
    ledger = await asyncio.to_thread(_stage_one_sync_prelude, pin)
    gone = not await asyncio.to_thread(wheel_copy_ships, pin.name)
    if _stage_skip(ledger, now, gone=gone):
        return "skipped"
    if ledger is not None and ledger.state == "blocked":
        outcome = await _recheck_blocked(pin, ledger)
        if outcome != "not_staged":
            return outcome
        # The kept artifact is gone: fetch it again below.
    # A snapshot, not the ledger object: the branches below mutate the ledger in place.
    previous = None if ledger is None else (ledger.state, ledger.reason)
    ledger = ledger or AdoptionLedger(name=pin.name, commit=pin.commit)
    result = await stage_pin(
        pin,
        git_available=_git_available(),
        verify=lambda tree: _tree_checks(pin, tree),
    )
    if result.ok and result.staged is not None:
        from kiro_crew.config.loader import config_dir

        try:
            rel = result.staged.path.relative_to(config_dir()).as_posix()
        except ValueError:
            rel = result.staged.path.as_posix()
        ledger.state, ledger.reason, ledger.next_attempt_at = "staged", "", ""
        ledger.staged = {"kind": result.staged.kind, "path": rel}
        await asyncio.to_thread(write_ledger, ledger)
        audit(pin.name, pin.commit, "staged", path=result.staged.kind)
        logger.info("Adoption of %s staged from %s", pin.name, result.staged.kind)
        return "staged"
    code = result.code or "network_unreachable"
    if code in NEVER_RETRIED_CODES:
        ledger.state, ledger.reason, ledger.next_attempt_at = "blocked", code, ""
        await asyncio.to_thread(write_ledger, ledger)
        audit(pin.name, pin.commit, "blocked", path=result.detail or "-", code=code)
        logger.warning("Adoption of %s blocked for this release: %s", pin.name, code)
        return "blocked"
    ledger.attempts += 1
    ledger.state, ledger.reason = "pending", code
    wait = backoff_after(ledger.attempts)
    if gone:
        wait = min(wait, GONE_BACKOFF_CAP)
    ledger.next_attempt_at = (now + wait).isoformat()
    await asyncio.to_thread(write_ledger, ledger)
    if previous != ("pending", code):
        audit(pin.name, pin.commit, "stage_failed", path=result.detail or "-", code=code)
        logger.info("Adoption of %s could not stage (%s); retrying later", pin.name, code)
    return "pending"


async def _recheck_blocked(pin: AdoptionPin, ledger: AdoptionLedger) -> str:
    """Re-run every APPLY check on *ledger*'s kept artifact; ``staged`` once all pass."""
    staged = await asyncio.to_thread(_staged_artifact, pin, ledger)
    if staged is not None:
        try:
            tmp, tree, manifest = await asyncio.to_thread(_prepare_tree, pin, staged)
        except AdoptionRefused as refused:
            return await _block(ledger, pin, refused.code, staged.kind)
        except OSError:
            logger.info("Staged tree of %s is gone; staging again", pin.name, exc_info=True)
        else:
            try:
                refusal = await asyncio.to_thread(_recheck_refusal, pin, tree, manifest)
            finally:
                await asyncio.to_thread(shutil.rmtree, tmp, True)
            if refusal is not None:
                return await _block(ledger, pin, refusal, staged.kind)
            await asyncio.to_thread(_set_ledger, ledger, "staged")
            audit(pin.name, pin.commit, "staged", path=staged.kind)
            logger.info("Adoption of %s is no longer blocked", pin.name)
            return "staged"
    ledger.staged = {}
    await asyncio.to_thread(_set_ledger, ledger, "pending")
    return "not_staged"


def _recheck_refusal(pin: AdoptionPin, tree: Path, manifest: Any) -> str | None:
    """The checks APPLY runs before its trust write, without writing. Blocking."""
    from kiro_crew.dashboard.handlers.security_trusted_apps import _overlay_owned_trust_settings

    refusal = _tree_checks(pin, tree) or _config_refusals(pin, manifest, no_copy_baseline(pin))
    if refusal is not None:
        return refusal
    plan = plan_grant(pin.name, pin)
    if isinstance(plan, str):
        return plan
    if plan.write and _overlay_owned_trust_settings():
        return "trust_overlay_owned"
    return None


async def staging_pass(
    *,
    now: Callable[[], datetime],
    staged: Callable[[str], Awaitable[Any]] | None = None,
    healed: Callable[[str], Awaitable[Any]] | None = None,
    heal: bool = True,
) -> dict[str, str]:
    """One STAGE pass over every pin in name order: ``{name: outcome}``. *staged* is awaited
    with each name it staged, before the next is fetched. An app whose adoption the config
    lost is adopted again (``builtin_adoption_heal``), and *healed* awaited with its name;
    *heal* False leaves those alone."""
    from kiro_crew.apps.builtin_adoption_heal import heal_lost_adoption

    pins = load_adoption_pins()
    outcomes: dict[str, str] = {}
    for name in sorted(pins):
        try:
            outcomes[name] = await _stage_one(pins[name], now())
            if heal and outcomes[name] == "skipped":
                restored = await heal_lost_adoption(pins[name])
                outcomes[name] = restored
        except asyncio.CancelledError:
            raise
        except SandboxUnavailableError as exc:
            # The fetch runs in the sandbox, and a host with no backend refuses it on
            # every pass. The refusal's own text names the host's remedy; a stack
            # trace under it on each gateway start reads as a crash.
            logger.warning("Adoption staging of %s failed: %s", name, exc)
            outcomes[name] = "error"
        except Exception:  # noqa: BLE001 - one pin must not stop the others
            logger.exception("Adoption staging of %s failed", name)
            outcomes[name] = "error"
        if staged is not None and outcomes[name] == "staged":
            await staged(name)
        # A failed heal too: a start it turned away while it claimed the app is made now.
        if healed is not None and outcomes[name] in ("healed", "heal_failed"):
            await healed(name)
    return outcomes


def _seconds_until_next(now: datetime) -> float | None:
    """Seconds until the earliest pending retry, or None when nothing is pending."""
    waits: list[float] = []
    for name, pin in load_adoption_pins().items():
        ledger = read_ledger(name)
        if ledger is None or ledger.commit != pin.commit or ledger.state != "pending":
            continue
        if not _record_builtin_owned(name):
            continue
        due = _parse_iso(ledger.next_attempt_at)
        waits.append(0.0 if due is None else max((due - now).total_seconds(), 0.0))
    return min(waits) if waits else None


async def staging_loop(
    *,
    state: Any = None,
    now: Callable[[], datetime] | None = None,
    sleep: Callable[[float], Awaitable[Any]] | None = None,
) -> None:
    """Run :func:`staging_pass` until nothing is pending and no pin raised.

    One pass always runs. An app it staged whose wheel copy is gone is swapped in at
    once (:func:`_bring_back`); any other waits for the next boot.
    """
    clock = now or _utcnow
    pause = sleep or asyncio.sleep
    if not load_adoption_pins():
        return
    # A lost adoption is healed on the start's own pass only: what could not run then
    # is not running. A later retry could meet an app started since, on a setting
    # switched off again.
    heal = True
    while True:
        outcomes = await staging_pass(
            now=clock,
            staged=partial(_bring_back, state=state),
            healed=partial(_start_healed, state=state),
            heal=heal,
        )
        heal = False
        wait = await asyncio.to_thread(_seconds_until_next, clock())
        errored = "error" in outcomes.values()
        if wait is None:
            if not errored:
                return
            # A first pass that raised wrote no ledger, so nothing reads as pending.
            wait = 0.0
        # A pass that raised advanced no ledger, so its due time is already past.
        floor = BACKOFF_BASE.total_seconds() if errored else 1.0
        await pause(min(max(wait, floor), BACKOFF_CAP.total_seconds()))


# --------------------------------------------------------------------------- #
# APPLY
# --------------------------------------------------------------------------- #


def _record_eligible(name: str) -> bool:
    """E2: a safe builtin-owned record whose files the update may replace in place."""
    from kiro_crew.apps.manager import (
        _builtin_owns_install,
        _check_path_safety,
        _owned_data_dir,
        _read_installed,
        _temp_data_name_obstruction,
        app_dir,
        gateway_data_dir_obstruction,
    )
    from kiro_crew.platform_compat import is_link_or_junction

    if not _check_path_safety(name):
        return False
    record = _read_installed(name)
    if record is None or not _builtin_owns_install(record):
        return False
    path = app_dir(name)
    if path.is_symlink() or is_link_or_junction(path):
        return False
    if gateway_data_dir_obstruction(path):
        return False
    tmp_data = path.parent / f".{name}-data-tmp"
    if _owned_data_dir(tmp_data) and _owned_data_dir(path / "data"):
        # Data in two places: ``update_app`` refuses it, since the moved-aside
        # copy may be the only one a killed install or uninstall preserved.
        logger.warning("Adoption of %s skipped: its data is in two places", name)
        return False
    return not _temp_data_name_obstruction(tmp_data)


def _nothing_beside_the_manifest(name: str, tree: Path) -> bool:
    """Whether the swap of *name* onto *tree* would retire only what is rebuilt. Blocking.

    The swap carries ``data/`` and ``.app_secret`` and rewrites the record and the
    manifest copy; the approved-grants file left from before the protected store
    is never read again; the gateway rewrites ``app-crons.json`` from the manifest
    at its next registration; and an entry *tree* ships at its root replaces the
    old one, as an update replaces it (files an app renders from its own package
    at that name, such as agent configs). Anything else at the root is the app's
    or the operator's, and the swap would delete it with the old tree, so the
    record keeps running the built-in until that state is in ``data/``.
    """
    from kiro_crew.apps.bridges import _CRON_MANIFEST_NAME
    from kiro_crew.apps.manager import (
        APP_MANIFEST_FILENAME,
        APPROVED_GRANTS_FILENAME,
        INSTALLED_META_FILENAME,
        app_dir,
    )

    kept = {INSTALLED_META_FILENAME, APP_MANIFEST_FILENAME, APPROVED_GRANTS_FILENAME}
    kept |= {"data", ".app_secret", _CRON_MANIFEST_NAME}
    try:
        with os.scandir(tree) as shipped:
            kept |= {entry.name for entry in shipped}
        with os.scandir(app_dir(name)) as entries:
            beside = sorted(entry.name for entry in entries if entry.name not in kept)
    except OSError:
        logger.warning("Adoption of %s skipped: its directory cannot be listed", name)
        return False
    if beside:
        logger.warning(
            "Adoption of %s skipped: the swap would delete %s beside app.json; "
            "the built-in keeps running until that is in data/",
            name,
            ", ".join(beside[:5]),
        )
        return False
    return True


def _record_matches_pin(name: str, pin: AdoptionPin) -> bool:
    from kiro_crew.apps.builtin_adoption import record_is_adopted_from
    from kiro_crew.apps.manager import _read_installed

    record = _read_installed(name)
    return (
        record is not None
        and record_is_adopted_from(record, pin.repository)
        and record.sourceCommit == pin.commit
    )


def _staged_artifact(pin: AdoptionPin, ledger: AdoptionLedger) -> StagedArtifact | None:
    """The artifact at the location derived from *pin*; the ledger names only its kind."""
    kind = ledger.staged.get("kind")
    if kind not in ("git", "archive"):
        return None
    path = staged_location(pin, kind)  # type: ignore[arg-type]
    if not link_free_below_home(path):
        return None
    return StagedArtifact(kind, path)  # type: ignore[arg-type]


def _prepare_tree(pin: AdoptionPin, staged: StagedArtifact) -> tuple[Path, Path, Any]:
    """Materialize and verify the pinned tree in a private temp dir. Blocking."""
    tmp = private_temp_dir("apply")
    tree = tmp / "tree"
    try:
        materialize_verified_tree(pin, staged, tree)
    except BaseException:
        shutil.rmtree(tmp, ignore_errors=True)
        raise
    return tmp, tree, _load_manifest(tree)


def _config_refusals(pin: AdoptionPin, manifest: Any, baseline: GrantBaseline | None) -> str | None:
    """E3, E5, E4 and E9, in that order, re-run every boot. Blocking.

    E9 compares with *baseline*, the pin row's frozen copy once the wheel copy is gone
    (``no_copy_baseline``), which :func:`_apply_verified` then hands the swap.
    """
    return (
        host_refusal(pin, manifest)
        or admission_refusal(pin.name, manifest)
        or permission_refusal(pin.name, manifest, baseline)
    )


def _set_ledger(ledger: AdoptionLedger, state: str, reason: str = "") -> None:
    ledger.state, ledger.reason = state, reason
    if state != "pending":
        ledger.next_attempt_at = ""
    write_ledger(ledger)


async def _block(ledger: AdoptionLedger, pin: AdoptionPin, code: str, kind: str) -> str:
    previous = (ledger.state, ledger.reason)
    if code in NEVER_RETRIED_CODES:
        ledger.staged = {}
    await asyncio.to_thread(_set_ledger, ledger, "blocked", code)
    if previous != ("blocked", code):
        audit(pin.name, pin.commit, "blocked", path=kind, code=code)
        log = logger.warning if code in NEVER_RETRIED_CODES else logger.info
        log("Adoption of %s blocked: %s", pin.name, code)
    return "blocked"


async def _apply_one(pin: AdoptionPin, marker: AdoptionMarker | None) -> str:
    from kiro_crew.apps.manager import recover_interrupted_adoption

    name = pin.name
    # A ``granting`` marker for this commit is a crash after the grant and before
    # the swap: its grant is reused, and its flags stay the ones the rollback reads.
    reused = (
        marker
        if marker is not None and marker["state"] == "granting" and marker["commit"] == pin.commit
        else None
    )
    if reused is not None:
        if await asyncio.to_thread(recover_interrupted_adoption, name):
            audit(name, pin.commit, "recovered")
        if await asyncio.to_thread(_record_matches_pin, name, pin):
            await finalize_marker(name, pin)
            ledger = await asyncio.to_thread(read_ledger, name)
            if ledger is not None:
                await asyncio.to_thread(_set_ledger, ledger, "adopted")
            audit(name, pin.commit, "finalized")
            return "finalized"
    if not await asyncio.to_thread(_record_eligible, name):
        return "skipped"
    ledger = await asyncio.to_thread(read_ledger, name)
    if ledger is None or ledger.commit != pin.commit:
        return "skipped" if needs_newer_sdk(pin) else "not_staged"
    if ledger.state == "blocked":
        # Only STAGE re-checks a blocked pin, after the listener serves.
        await _release_reused(name, pin, reused)
        return "blocked"
    if ledger.state != "staged":
        return "not_staged"
    if needs_newer_sdk(pin):
        await _release_reused(name, pin, reused)
        return await _block(ledger, pin, "host_sdk_too_old", ledger.staged.get("kind", "-"))
    if not await asyncio.to_thread(sealed_for_adoption, name):
        # The built-in's state is still on its way into ``data/``: the swap would leave
        # it where the adopted app never reads it. The ledger stays ``staged``.
        await _release_reused(name, pin, reused)
        return "state_move_pending"
    staged = await asyncio.to_thread(_staged_artifact, pin, ledger)
    if staged is None:
        await asyncio.to_thread(_set_ledger, ledger, "pending")
        return "not_staged"
    try:
        tmp, tree, manifest = await asyncio.to_thread(_prepare_tree, pin, staged)
    except AdoptionRefused as refused:
        await _release_reused(name, pin, reused)
        return await _block(ledger, pin, refused.code, staged.kind)
    except OSError:
        logger.info("Staged tree of %s is gone; staging again", name, exc_info=True)
        ledger.staged = {}
        await asyncio.to_thread(_set_ledger, ledger, "pending")
        return "not_staged"
    try:
        if not await asyncio.to_thread(_nothing_beside_the_manifest, name, tree):
            await _release_reused(name, pin, reused)
            return "skipped"
        return await _apply_verified(pin, ledger, reused, tree, manifest, staged.kind)
    finally:
        await asyncio.to_thread(shutil.rmtree, tmp, True)


async def _release_reused(name: str, pin: AdoptionPin, reused: AdoptionMarker | None) -> None:
    """Roll back a crash-surviving grant whose adoption is refused before the swap."""
    if reused is not None:
        await _rollback(name, pin, reused)


async def _apply_verified(
    pin: AdoptionPin,
    ledger: AdoptionLedger,
    reused: AdoptionMarker | None,
    tree: Path,
    manifest: Any,
    kind: str,
) -> str:
    from kiro_crew.apps.manager import adopt_builtin_record, invalidate_orphan_cache

    name = pin.name
    # Read once, so E9 and the swap compare with one baseline and one stored set.
    baseline = await asyncio.to_thread(no_copy_baseline, pin)
    refusal = await asyncio.to_thread(_tree_checks, pin, tree) or await asyncio.to_thread(
        _config_refusals, pin, manifest, baseline
    )
    plan: GrantPlan | str | None = None
    if refusal is None and reused is None:
        plan = await asyncio.to_thread(plan_grant, name, pin)
        if isinstance(plan, str):
            refusal = plan
    if refusal is not None:
        await _release_reused(name, pin, reused)
        return await _block(ledger, pin, refusal, kind)
    written: AdoptionMarker
    if reused is not None:
        written = reused
    else:
        assert isinstance(plan, GrantPlan)
        try:
            written = await write_grant_and_marker(name, pin, plan=plan)
        except TrustConflict:
            return await _block(ledger, pin, "trust_conflict", kind)
        except Exception as exc:  # noqa: BLE001 - classified below
            code = _trust_write_code(exc)
            if code is None:
                raise
            return await _block(ledger, pin, code, kind)
    result = await asyncio.to_thread(
        adopt_builtin_record,
        name,
        tree,
        repository=pin.repository,
        commit=pin.commit,
        baseline=baseline,
    )
    if not result.ok and not result.record_written:
        await _rollback(name, pin, written)
        audit(name, pin.commit, "apply_failed", path=kind, code=result.error_code or "")
        if result.error_code == "adoption_would_widen":
            return await _block(ledger, pin, "permission_widening", kind)
        logger.warning("Adoption of %s failed; the built-in keeps running: %s", name, result.error)
        return "apply_failed"
    if not result.ok:
        # The adopted record is in place, and the grant is what lets it run.
        logger.warning("Adopted %s, but a later step failed: %s", name, result.error)
    await finalize_marker(name, pin)
    await asyncio.to_thread(_set_ledger, ledger, "adopted")
    audit(name, pin.commit, "applied", path=kind)
    logger.info("Adopted %s from its repository at %s", name, pin.commit[:12])
    await asyncio.to_thread(_invalidate_secret_after_swap, name)
    invalidate_orphan_cache()
    return "applied"


def _trust_write_code(exc: Exception) -> str | None:
    from kiro_crew.dashboard.handlers.security_audit import ConfigCorruptError
    from kiro_crew.dashboard.handlers.security_trusted_apps import TrustSettingOverlayOwned

    if isinstance(exc, TrustSettingOverlayOwned):
        return "trust_overlay_owned"
    if isinstance(exc, ConfigCorruptError):
        return "config_unreadable"
    return None


async def _rollback(name: str, pin: AdoptionPin, marker: AdoptionMarker) -> None:
    try:
        await rollback_grant_and_marker(name, marker)
    except Exception:  # noqa: BLE001 - the grant stays; the refusal still stands
        logger.error("Could not roll back the adoption grant of %s", name, exc_info=True)
        return
    audit(name, pin.commit, "rolled_back")


def _invalidate_secret_after_swap(name: str) -> None:
    # Config keys are not refreshed here: ``register_builtin_apps`` runs after
    # APPLY on the boot path and publishes every record's keys before serving.
    try:
        from kiro_crew.apps.routes import invalidate_app_secret_cache

        invalidate_app_secret_cache(name)
    except Exception:  # noqa: BLE001 - the routes module may not be importable at boot
        logger.debug("routes cache for %s not invalidated after the swap", name, exc_info=True)


_Active = tuple[dict[str, AdoptionPin], dict[str, AdoptionMarker], dict[str, LegacyNav]]


def _active() -> _Active | None:
    pins = load_adoption_pins()
    try:
        markers = read_adoption_markers()
        navs = read_base_adoption_nav() if pins else {}
    except Exception:  # noqa: BLE001 - an unreadable config adopts nothing this boot
        logger.warning("adoption markers unreadable; nothing is adopted this boot", exc_info=True)
        return None
    if not pins and not any(m["state"] == "granting" for m in markers.values()):
        return None
    return pins, markers, navs


async def _record_missing_nav(
    pin: AdoptionPin, marker: AdoptionMarker | None, recorded: LegacyNav | None
) -> None:
    """Record *pin*'s legacy nav for an app adopted while no nav was recorded.

    Only for an ``adopted`` marker whose record is adopted from the pin's
    repository, and only when the recorded nav is missing or differs from the pin.
    """
    if marker is None or marker["state"] != "adopted" or recorded == legacy_nav_of(pin):
        return
    from kiro_crew.apps.builtin_adoption import record_is_adopted_from
    from kiro_crew.apps.manager import _read_installed
    from kiro_crew.config.loader import PendingEditBlocksSave

    try:
        record = await asyncio.to_thread(_read_installed, pin.name)
        if record_is_adopted_from(record, pin.repository):
            await record_legacy_nav(pin.name, pin)
    except PendingEditBlocksSave:
        # Expected while a change made outside Kiro Crew waits for review, which the
        # person is already shown; the next boot tries again.
        logger.debug("Legacy nav of %s not recorded: review pending", pin.name, exc_info=True)
    except Exception:  # noqa: BLE001 - display state; the next boot tries again
        logger.warning("Could not record the legacy nav of %s", pin.name, exc_info=True)


def _republish_manifest_facts() -> None:
    """Read again what a boot reads from every app's manifest between APPLY and serving."""
    from kiro_crew.apps.frame_sources import refresh_frame_sources
    from kiro_crew.apps.manager import refresh_app_config_keys

    refresh_app_config_keys()
    refresh_frame_sources()


async def _waits_for_boot(name: str) -> bool:
    """Whether a swapped-in *name* is started by the next boot, not by this gateway."""
    if await asyncio.to_thread(wheel_copy_ships, name):
        return True  # the shipped copy's routes, modules and stores are in use
    # Read by the gateway once, at its start (``strict_internal_paths``).
    return bool(frozen_limit_input(load_adoption_pins().get(name), HOST_GRANTS_KEY))


async def _start_healed(name: str, *, state: Any) -> None:
    """Start *name* after its heal, if it may run, unless this build ships a copy of it.

    Its strict internal paths were on from the boot's snapshot, so host grants do not
    make it wait.
    """
    try:
        if await asyncio.to_thread(wheel_copy_ships, name):
            return
    except Exception:  # noqa: BLE001 - the next boot starts it; the other pins go on
        logger.exception("Could not tell whether %s starts now; it waits for a restart", name)
        return
    await _start_swapped(name, state=state)


async def _bring_back(name: str, state: Any) -> None:
    """Swap in the staged *name* now, when this build ships no copy of it, and start it.

    The swap waits for a boot because a shipped copy's routes, modules and stores are in
    use. With no copy nothing of the app is, and until the swap a person has no app and none
    of its scheduled work runs. The checks, the grants held back and the rollback are
    APPLY's own, and a swap that fails is left for the next boot. Then an app that is on
    gets the steps an update ends with. The hook reconciler loads its routes and hooks, as
    it does for an app the CLI installed, and never looks at an app with none. An app that
    the host's policy keeps from running is swapped in and not started, here or by the
    reconciler. One whose copy froze host grants waits for the next boot.
    *state* is the gateway's: its scheduler, its open dashboards and its Bot chats.
    """
    from kiro_crew.platform import PlatformCompositionError

    try:
        if await _waits_for_boot(name):
            return
        if (await apply_all(only=name)).get(name) != "applied":
            return
    except PlatformCompositionError:
        raise
    except Exception:  # noqa: BLE001 - the next boot swaps it in and starts it
        logger.exception("Adoption of %s could not finish without a restart", name)
        return
    await _start_swapped(name, state=state)


async def _start_swapped(name: str, *, state: Any) -> None:
    """The steps an update ends with, for *name* just swapped in while the gateway serves."""
    from kiro_crew import bot_chat_app_tools
    from kiro_crew.apps import seams
    from kiro_crew.apps.adopted_seams import _activation_refusal
    from kiro_crew.apps.builtin_adoption_gate import refresh_gate_app_trust
    from kiro_crew.apps.manager import app_lifecycle_lock
    from kiro_crew.apps.routes import (
        _announce_app_state_to,
        _app_may_run_after_install,
        _register_app_off_loop,
        _resync_app_crons_after_update,
        _start_backend_after_install,
    )
    from kiro_crew.platform import PlatformCompositionError

    try:
        await asyncio.to_thread(_republish_manifest_facts)
        async with app_lifecycle_lock(name):
            await asyncio.to_thread(seams.load_adopted_app, name)
            # Read again under the lock: the owner may have turned it off or removed it.
            # Then what a boot asks (``start_enabled_app_backends``); it asks the execution
            # grant too, as the two steps below do themselves.
            may_run = await _app_may_run_after_install(name)
            refused = await asyncio.to_thread(_activation_refusal, name) if may_run else ""
            if refused:
                logger.warning("App %s is not started: %s", name, refused)
            elif may_run:
                await _register_app_off_loop(name)
                await _resync_app_crons_after_update(getattr(state, "crons", None), name, "gateway")
                await _start_backend_after_install(name)
                _announce_app_state_to(state, name, enabled=True)
        await asyncio.to_thread(refresh_gate_app_trust)
        await bot_chat_app_tools.after_app_change(state)
    except PlatformCompositionError:
        raise
    except Exception:  # noqa: BLE001 - the next boot swaps it in and starts it
        logger.exception("Adoption of %s could not finish without a restart", name)


async def apply_all(*, only: str = "") -> dict[str, str]:
    """APPLY every pin in name order, or *only* that one: ``{name: outcome}``.

    A pin whose ``config.json`` write is refused because the file has a change made
    outside Kiro Crew pending review is ``waiting_for_review``: its ledger is left as
    it was, so the next boot tries again, and the whole pass logs one warning naming
    the pending file, with each refusal's trace at DEBUG.
    """
    from kiro_crew.apps.manager import app_lifecycle_lock
    from kiro_crew.config.loader import PendingEditBlocksSave
    from kiro_crew.platform import PlatformCompositionError

    active = await asyncio.to_thread(_active)
    if active is None:
        return {}
    pins, markers, navs = active
    outcomes: dict[str, str] = {}
    pending_leaves: set[str] = set()
    for name in sorted(pins.keys() & {only} if only else pins):
        try:
            async with app_lifecycle_lock(name):
                outcomes[name] = await _apply_one(pins[name], markers.get(name))
                if outcomes[name] == "skipped":
                    await _record_missing_nav(pins[name], markers.get(name), navs.get(name))
                    await asyncio.to_thread(seal_adopted, name)
        except (asyncio.CancelledError, PlatformCompositionError):
            raise
        except PendingEditBlocksSave as exc:
            logger.debug("Adoption of %s waits for a pending review", name, exc_info=True)
            pending_leaves.add(exc.leaf)
            outcomes[name] = "waiting_for_review"
        except Exception:  # noqa: BLE001 - one pin must not stop the boot
            logger.exception("Adoption of %s failed; the built-in keeps running", name)
            outcomes[name] = "error"
    waiting = sorted(name for name, outcome in outcomes.items() if outcome == "waiting_for_review")
    if waiting:
        logger.warning(
            "Adoption of %s waits: %s has a change made outside Kiro Crew. Apply or "
            "discard it in Settings > Security; until then each keeps running as it "
            "is, and the next start tries again.",
            ", ".join(waiting),
            ", ".join(sorted(pending_leaves)),
        )
    return {name: outcome for name, outcome in outcomes.items() if outcome != "skipped"}
