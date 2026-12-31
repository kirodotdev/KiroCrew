"""The overnight update: once a night, restart onto a waiting update and resume what it cut.

``overnight_update`` (off by default; a person turns it on) has the update coordinator wake each night
just after 00:00 in the person's time zone (the configured ``timezone`` when it
loads, else the host's), run its normal update check, and, when a newer version
is waiting for a restart, restart onto it.

What counts as waiting, one derivation per install route:

- a managed-venv build the scheduler staged beside the running install
  (``update_restart_ready`` ``staged``) that a restart would reach, while the
  last update check still offers that version on the followed channel (a channel
  switch or a newer release leaves the staged build to a person);
- a version the edition's own restart path reaches
  (``GatewayLifecycleProvider.overnight_target``).

Nothing here runs an installer: the one arm it sets (``relaunch_first``) is
installed by the next start's own boot apply, with that path's checks, and is
taken back when its restart does not run. So every gate on those paths (the
host step-up, a channel move, a source override, a policy that manages the host)
is untouched: such installs only show the badge. A git checkout and a
gateway the desktop app hosts are never restarted here.

The restart runs at the night's time whether or not work is running, and waits
for nothing (the maintainer's ruling: the resume
carries the work). It restarts through the in-app restart with ``force=True``: the pause, the inbound callback drain and the fence
still run, every chat with a running turn is recorded (``restart_resume``) and
the next start resumes those chats, running turns in the order their runs
started, with history, YOLO and chat trust back. A turn cut while it waited on an
approval asks again when it resumes, and so does a chat whose turn an update cut
earlier by removing the folder this process runs from (``restart_resume.
cut_by_removed_install``). Sub-agent runs it cut are recorded for the next start
too (``subagent_restart_resume``). Work no record resumes (a channel thread no
chat page holds, a workflow run, a script cron) is cut and counted in the log.

A gateway a service or the launcher started through the stable link
(``crew-venv-current``) cannot build beside itself, so its night arms the update
(``relaunch_first``) and restarts once; the next start applies it before it serves
anything (``update_boot_apply``). A headless Windows desktop install does the
same: its next start hands the signed installer to the silent helper, which
installs it and starts the gateway again.

At most one restart onto an update a night, recorded in ``overnight_update.json`` in the data
home; a restart that came back on the old version marks that version and leaves
one bell entry, and the next night tries it again. A refusal (the launcher or
the interpreter is gone, another restart is under way) ends the night.
config.json is never left locked: nothing here writes it, and a lock a writer
holds is an fd the exec closes.
"""

from __future__ import annotations

import asyncio
import inspect
import json
import logging
import os
import random
import time as _time
from datetime import datetime, time, timedelta, timezone, tzinfo
from typing import Any, Callable
from zoneinfo import ZoneInfo

# ``service.live_target`` is read at the end of a night, when an installer may have removed
# the files this gateway runs from, so it is loaded with the gateway.
import kiro_crew.service.live_target  # noqa: F401
from kiro_crew import quiescence, shutdown_event, update_ownership
from kiro_crew.log_gate import info_past_default_gate

logger = logging.getLogger(__name__)

#: The night's window closes at this local hour.
WINDOW_END_HOUR = 6
#: Upper bound of the per-host delay after midnight, so hosts do not all ask at once.
JITTER_MAX_SECS = 20 * 60
#: The longest single sleep, so a suspend, a clock jump or a zone change is seen.
_MAX_SLEEP_SECS = 15 * 60
#: The record of the last overnight restart, in the data home.
RECORD_FILE = "overnight_update.json"
#: The version the desktop app's own overnight restart did not bring in, set on
#: the first gateway the app starts after it (``runtime/update/overnight.js``):
#: the app runs the night of a gateway it hosts, so that gateway posts the bell entry.
DESKTOP_NOT_INSTALLED_ENV = "KIROCREW_OVERNIGHT_NOT_INSTALLED"
_MAX_FAILED_VERSIONS = 20
#: How often a night that found nothing looks again, until the window ends: an
#: install manager may install the update after the night's first look (Builder
#: Toolbox's sweep, say, at 01:46). The look reads files only (no update check).
RECHECK_SECS = 15 * 60


def look_again_tonight(outcome: str) -> bool:
    """Whether a night that ended with *outcome* looks again later in its window.

    Only a night that found nothing to restart onto, or whose update moved under
    it: every other end (a restart, the switch off, a refusal, a closed window,
    the night already spent) stands for the night.
    """
    return outcome.startswith("nothing") or outcome == "changed"


#: The night's log line for each word :func:`run_night` returns; a ``nothing (...)``
#: or ``restarted onto ...`` outcome already reads as one.
_SENTENCES = {
    "desktop": "the desktop app hosts this gateway; the night is the app's, so not restarting here",
    "off": "Update overnight is off; not restarting",
    "refused": "the restart was refused; not restarting now",
    "shutdown": "the gateway is shutting down; not restarting now",
    "window_closed": "the night's window closed before the restart; trying the next night",
    "changed": "the update changed during the checks; looking again while the window is open",
    "armed": "another version is armed for the next start; left to a person",
    "done_tonight": "tonight's overnight update already had its one run; trying the next night",
    "restarted": "restarting onto the update",
}


def said(outcome: str) -> str:
    """*outcome* as the sentence the night's log line prints."""
    return _SENTENCES.get(outcome, outcome)


def _wall() -> float:
    """The one wall-clock read here; a test replaces it."""
    return _time.time()


async def _sleep(secs: float) -> None:
    # Looked up at call time, so a test that patches ``asyncio.sleep`` reaches it.
    await asyncio.sleep(secs)


# ── when ──────────────────────────────────────────────────────────────────────


def _loads(name: str) -> tzinfo | None:
    try:
        return ZoneInfo(name) if name else None
    except Exception:
        return None


def overnight_zone() -> tuple[str, tzinfo]:
    """The zone the night follows: the configured one, else the host's, else the local offset.

    The cron resolver's reading (the published config snapshot, ``local`` standing
    for the host), with one difference: a configured name that does not load means
    the host's zone here, where a cron job would run it in UTC. Reads published
    snapshots only, so it is safe on the event loop.
    """
    from kiro_crew import host_timezone
    from kiro_crew.cron_service.schedule import resolve_timezone_name

    for name in (resolve_timezone_name(), host_timezone.published_host_timezone()):
        zone = _loads((name or "").strip())
        if zone is not None:
            return name.strip(), zone
        if name:
            logger.info("overnight update: time zone %r does not load; trying the host's", name)
    return "local", datetime.now().astimezone().tzinfo or timezone.utc


def next_midnight(after: float, zone: tzinfo) -> float:
    """The first local 00:00 strictly after *after*, as an epoch.

    The helper a ``0 0 * * *`` cron job uses, so a midnight a daylight-saving
    change skips lands on the first instant after the gap and a repeated one on
    its first pass.
    """
    from croniter import croniter  # type: ignore[import-untyped]

    from kiro_crew.cron_service.schedule import _next_wall_clock_ts

    base = datetime.fromtimestamp(after, tz=zone).replace(tzinfo=None)
    return _next_wall_clock_ts(croniter("0 0 * * *", base), zone, after)


def _seeded_random(seed: str) -> random.Random:
    # A test replaces this to inject the random source.
    return random.Random(seed)


def jitter_secs() -> float:
    """This host's delay after midnight, in ``[0, JITTER_MAX_SECS)``. BLOCKING (one small read).

    Seeded from the install id, so one host keeps one delay and hosts spread out.
    An install that never minted one (telemetry off) seeds from its host name and
    data home instead, so those hosts spread out too. Read each time rather than
    cached: it is one file read a wake, and a cache would carry one data home's id
    into another.
    """
    from kiro_crew.beacon import install_id

    try:
        seed = install_id(create=False)
    except Exception:
        seed = ""
    if not seed:
        import socket

        from kiro_crew.config.paths import config_dir

        try:
            seed = f"{socket.gethostname()}:{config_dir()}"
        except Exception:
            seed = ""
    return _seeded_random(seed).random() * JITTER_MAX_SECS


def _window_end(trigger: float, zone: tzinfo) -> float:
    local = datetime.fromtimestamp(trigger, tz=zone)
    end = local.replace(hour=WINDOW_END_HOUR, minute=0, second=0, microsecond=0)
    return max(trigger, end.timestamp())


def next_trigger(after: float, zone: tzinfo, jitter: float) -> tuple[float, float]:
    """``(trigger, window_end)`` of the first night whose trigger is after *after*.

    The trigger is midnight plus *jitter*, so the midnight searched from is the
    one after ``after - jitter``: a wake between midnight and the trigger keeps
    tonight's trigger instead of moving on to tomorrow's.
    """
    midnight = next_midnight(after - jitter, zone)
    return midnight + jitter, _window_end(midnight, zone)


def _inside_window(now: float, zone: tzinfo) -> bool:
    """Whether *now* falls between local midnight and the window's end in *zone*."""
    midnight, end = current_trigger(now, zone, 0.0)
    return midnight <= now < end


def current_trigger(now: float, zone: tzinfo, jitter: float) -> tuple[float, float]:
    """``(trigger, window_end)`` of the night *now*'s local date belongs to.

    From the local calendar date, not a fixed 24 hours back: a day a
    daylight-saving change makes 23 or 25 hours long still finds its own night.
    """
    day = datetime.fromtimestamp(now - jitter, tz=zone).date()
    midnight = datetime.combine(day, time(0), tzinfo=zone).timestamp()
    return midnight + jitter, _window_end(midnight, zone)


async def sleep_until_next(
    delay: float,
    anchor: float | None = None,
    *,
    handled: float | None = None,
    since: float | None = None,
) -> float | None:
    """Sleep *delay* seconds, or until the first night's trigger after *anchor* (now).

    Returns that night's window end when the trigger is what woke the sleep and
    the window is still open, else ``None``. A call made inside a night's window
    whose night the caller has not run yet (*handled* is the window end of the
    last night it ran) returns that window end at once: a check or a staging
    build that ran past the trigger still gets its night. The target is re-read
    every wake (at most ``_MAX_SLEEP_SECS`` apart, on the wall clock), so a
    suspend, a clock jump or a zone change moves it; a window the host slept
    through is skipped. While this gateway runs its own night
    (:func:`_runs_its_night`), the log names the first night a wait skipped, and
    the first night whose time came after *since* (when the caller's update check
    began) when its window ended before this call and it is not *handled*, and
    says at each call when the night follows the local offset because no zone
    loads.
    """
    from kiro_crew import host_timezone

    jitter = await asyncio.to_thread(jitter_secs)
    if anchor is None:
        anchor = _wall()
    # Read the host's zone now: a call at boot would otherwise see the empty zone
    # published before the first read, and follow the local offset instead.
    await host_timezone.ensure_host_timezone()
    name, zone = overnight_zone()
    now = _wall()
    if name == "local" and await asyncio.to_thread(_runs_its_night):
        info_past_default_gate(
            logger,
            "Overnight update: no usable time zone is configured or detected, so the "
            "night follows this computer's clock, now at %s",
            timezone(datetime.fromtimestamp(now, tz=zone).utcoffset() or timedelta(0)),
        )
    if since is not None:
        # The first night whose time came after *since*: one already open then may
        # have run in an earlier process, which this one cannot tell.
        _passed, passed_end = next_trigger(since, zone, jitter)
        if passed_end <= now and passed_end != handled and await asyncio.to_thread(_runs_its_night):
            _log_missed_night(passed_end, now, zone, jitter)
    tonight, tonight_end = current_trigger(now, zone, jitter)
    if tonight <= now < tonight_end and tonight_end != handled:
        return tonight_end
    end = now + max(0.0, delay)
    while True:
        _name, zone = overnight_zone()
        trigger, window_end = next_trigger(anchor, zone, jitter)
        now = _wall()
        if trigger <= now:
            if now < window_end:
                return window_end
            if await asyncio.to_thread(_runs_its_night):
                _log_missed_night(window_end, now, zone, jitter)
            return None
        if end <= now:
            return None
        await _sleep(min(trigger - now, end - now, _MAX_SLEEP_SECS))


def _log_missed_night(window_end: float, now: float, zone: tzinfo, jitter: float) -> None:
    """One INFO line: the night whose window ended at *window_end* did not run, and the next one."""
    # The night the next call runs: the one *now* sits in while it is open.
    upcoming, upcoming_end = current_trigger(now, zone, jitter)
    if upcoming_end <= now:
        upcoming, _end = next_trigger(now, zone, jitter)
    info_past_default_gate(
        logger,
        "Overnight update: the night of %s ended before the update could run "
        "(this computer may have been asleep, or its clock or time zone changed); "
        "the next night runs from %s",
        datetime.fromtimestamp(window_end, tz=zone).date().isoformat(),
        datetime.fromtimestamp(upcoming, tz=zone).isoformat(timespec="minutes"),
    )


async def retry_in_window(delay: float, window_end: float) -> float | None:
    """Sleep *delay* (at most to *window_end*); the window end when it is still open, else ``None``.

    The coordinator's short retry of a staging build put off during a night,
    which keeps that night's restart for the build the retry may promote.
    """
    await _sleep(max(0.0, min(delay, window_end - _wall())))
    return window_end if _wall() < window_end else None


def status_fields() -> dict[str, object]:
    """``overnight_update_next_at``, ``overnight_update_tz``, ``overnight_update_applies`` and
    ``overnight_update_last`` (the record's ``result``, :func:`note_boot`; else ``None``).

    BLOCKING (file reads, and the update effect's derivation).
    """
    name, zone = overnight_zone()
    trigger, _end = next_trigger(_wall(), zone, jitter_secs())
    last = read_record().get("result")
    return {
        "overnight_update_next_at": datetime.fromtimestamp(trigger, tz=zone).isoformat(),
        "overnight_update_tz": name,
        "overnight_update_applies": applies(),
        "overnight_update_last": last if isinstance(last, str) else None,
    }


def applies() -> bool:
    """Whether the overnight update can bring an update in on this install. BLOCKING.

    The Update overnight switch is usable wherever this is True, even when the
    core's own update effect only notifies: a managed venv that installs
    unattended, a headless Windows desktop install (:func:`_desktop_installs`),
    or an edition whose own restart path does
    (``GatewayLifecycleProvider.overnight_supported``). A git checkout, pip and
    pipx answer False.
    """
    try:
        if _wheel_installs() or _desktop_installs():
            return True
    except Exception:
        # A route answer, not a page: an effect that cannot be derived only
        # leaves the switch to the edition's answer.
        logger.debug("overnight update: the update effect could not be derived", exc_info=True)
    from kiro_crew.platform.context import current_context, safe_context_call

    def _ask() -> bool:
        return current_context().gateway_lifecycle.overnight_supported() is True

    return safe_context_call(_ask, fallback=False)


# ── the record ────────────────────────────────────────────────────────────────


def _record_path() -> Any:
    from kiro_crew.config.paths import config_dir

    return config_dir() / RECORD_FILE


def read_record() -> dict[str, Any]:
    """The last overnight restart's record; ``{}`` when absent or unreadable. BLOCKING."""
    try:
        data = json.loads(_record_path().read_text(encoding="utf-8"))
    except Exception:
        return {}
    return data if isinstance(data, dict) else {}


def _write_record(record: dict[str, Any]) -> None:
    from kiro_crew.atomic_write import atomic_write

    atomic_write(_record_path(), json.dumps(record, sort_keys=True))


def _failed(record: dict[str, Any]) -> list[str]:
    raw = record.get("failed")
    return [v for v in raw if isinstance(v, str)] if isinstance(raw, list) else []


def note_boot(running: str) -> str:
    """Settle the last overnight restart once this process runs. BLOCKING.

    Returns the version that restart failed to bring in (the process came back
    on the version it left), else ``""``. That version is kept in the record's
    ``failed`` list, which the About page and the bell entry read; the next night
    tries it again, and a person's own restart or Update brings it in sooner.
    The record also keeps ``settled_at`` and the ``result`` (``installed``, which
    is logged, or ``not_installed``; none for a start on a third version).
    """
    record = read_record()
    target, source = record.get("to"), record.get("from")
    if not isinstance(target, str) or not target or record.get("settled"):
        return ""
    record["settled"] = True
    record["settled_at"] = _wall()
    lost = ""
    if running == source and running != target:
        lost = target
        record["result"] = "not_installed"
        record["failed"] = [v for v in _failed(record) if v != target][-_MAX_FAILED_VERSIONS + 1 :]
        record["failed"].append(target)
    elif running == target:
        record["result"] = "installed"
        logger.info(
            "Overnight update: now on %s (from %s, night %s)", target, source, record.get("night")
        )
    try:
        _write_record(record)
    except OSError:
        logger.warning("overnight update: the record could not be written", exc_info=True)
    return lost


# ── what waits, and whether the gateway is idle ───────────────────────────────


def overnight_enabled() -> bool:
    """``overnight_update`` as loaded; an unreadable config reads OFF. BLOCKING."""
    from kiro_crew.config import KiroCrewConfig

    try:
        return KiroCrewConfig.load().overnight_update is True
    except Exception:
        logger.warning("overnight update: config unreadable; skipping tonight", exc_info=True)
        return False


def _runs_its_night() -> bool:
    """Whether this gateway runs the night: the switch on, and no desktop app hosts it. BLOCKING.

    The desktop app runs the night of a gateway it hosts, on its own schedule.
    """
    from kiro_crew import update_boot_apply

    return not update_boot_apply.hosted_by_desktop() and overnight_enabled()


def _lifecycle_answer(method: str) -> str:
    from kiro_crew.platform.context import current_context, safe_context_call

    def _ask() -> str:
        answer = getattr(current_context().gateway_lifecycle, method)()
        return answer if isinstance(answer, str) else ""

    return safe_context_call(_ask, fallback="")


def _offered_now(version: str) -> bool:
    """Whether the last update check offers *version* on the channel this install follows.

    A staged build outlives a channel switch and a newer release: neither may be
    restarted onto unattended, so the build must be the one the latest check offers,
    with no channel move pending.
    """
    from kiro_crew.dashboard.handlers.updates_verdict import _update_info
    from kiro_crew.platform.update_capability import CHECK_SUCCEEDED

    info = dict(_update_info)
    return (
        info.get("check_status") == CHECK_SUCCEEDED
        and info.get("update_available") is True
        and not info.get("channel_move_pending")
        and str(info.get("latest_version") or "") == version
    )


def _nothing(why: list[str] | None, reason: str) -> str:
    """``""``, a route's answer when it finds nothing to restart onto; adds *reason* to *why*."""
    if why is not None:
        why.append(reason)
    return ""


def waiting_version(running: str, why: list[str] | None = None) -> str:
    """The version a restart now would bring in, or ``""`` with its reason added to *why*. BLOCKING.

    Only a version other than *running* that the restart's exec target really
    runs: the edition's answer (its launcher reaches it), else a staged managed
    venv build the re-exec reaches.
    """
    edition = _lifecycle_answer("overnight_target")
    if edition and edition != running:
        return edition
    from kiro_crew import update_restart_ready

    note = update_restart_ready.current()
    if note is None or note.reason != update_restart_ready.REASON_STAGED:
        return _nothing(why, "no update build is staged")
    if not note.version or note.version == running:
        return _nothing(why, "the staged build is the running version")
    if not _offered_now(note.version):
        return _nothing(why, f"the last update check no longer offers the staged {note.version}")
    if not _wheel_installs():
        return _nothing(why, "this install does not update itself unattended")
    from kiro_crew.platform import wheel_apply
    from kiro_crew.service.live_target import read_target

    if read_target() is not None:
        # The gateway may still serve the installed build: the pointer picks the next start.
        return _nothing(why, "the next start is set to run a live-target checkout")
    if not wheel_apply.restart_reaches(note.version):
        return _nothing(why, f"a restart would not reach the staged {note.version}")
    return note.version


def relaunch_first(running: str, why: list[str] | None = None) -> str:
    """The update a gateway started through the stable link cannot build yet, or ``""``. BLOCKING.

    A service or the ``~/.local/bin`` launcher starts the gateway as
    ``crew-venv-current/bin/python``, and a process that loads its code through
    the link never builds beside itself (``wheel_apply.relaunch_before_apply``):
    the update would wait for a person's restart for ever. Such a night arms the
    update (``update_next_start``) and restarts once: the next start applies it
    before it serves or resumes anything (``update_boot_apply``), so the night
    cuts the running work once, not twice.

    A headless Windows desktop install (:func:`_desktop_installs`) takes the
    same arm and restart: its installer replaces the files the gateway runs
    from, so the next start hands it to the silent helper, which installs it and
    starts the gateway again.

    A ``""`` adds its reason to *why*, except for an offered update on a gateway
    that builds beside itself (``relaunch_before_apply`` False): that route is
    :func:`waiting_version`'s.
    """
    from kiro_crew.dashboard.handlers.updates_verdict import _update_info
    from kiro_crew.platform import wheel_apply

    version = str(_update_info.get("latest_version") or "")
    checked = _update_info.get("check_status")
    if not version or version == running:
        from kiro_crew.platform.update_capability import CHECK_SUCCEEDED

        if checked != CHECK_SUCCEEDED:
            # A failed or unfinished check knows of no version, which is not "none offered".
            return _nothing(why, f"the last update check did not succeed ({checked})")
        return _nothing(why, f"no newer version than {running} is offered; last check {checked}")
    if not _offered_now(version):
        return _nothing(why, f"{version} is not offered now; last check {checked}")
    if _desktop_installs():
        # While the desktop app runs it owns the install, and the boot hand-off
        # would only keep the arm waiting: a restart then brings nothing in.
        from kiro_crew.platform.desktop_installer_update import desktop_app_running

        if desktop_app_running():
            return _nothing(why, "the desktop app is running and installs the update itself")
        return version
    if not _wheel_installs():
        return _nothing(why, "this install does not update itself unattended")
    if not wheel_apply.relaunch_before_apply():
        return ""
    # The scheduler leaves a build that would detach the sandbox's userns
    # AppArmor profile to the operator (``update_apply``); the night must not
    # arm it either, or the boot apply would promote it unattended.
    from kiro_crew.platform.wheel_engine import WheelUpdateError

    try:
        if wheel_apply.userns_reattach_needed(version):
            return _nothing(why, f"{version} would detach the sandbox's AppArmor profile")
    except WheelUpdateError:
        # A version no tree can be named for: nothing to arm.
        return _nothing(why, f"no install tree can be named for {version}")
    return version


def _wheel_installs() -> bool:
    """Whether this install updates itself unattended on the managed-venv route now. BLOCKING.

    Derived fresh each time (``auto_update_effect``), so a policy that turned
    unattended applies off (``updates.unattended_apply: false``) after a build
    was staged stops the restart onto it too.
    """
    from kiro_crew.platform import update_capability
    from kiro_crew.platform.update_governance import unattended_apply_allowed

    effect = update_capability.auto_update_effect()
    if effect is None or effect.route != update_capability.AUTO_ROUTE_WHEEL:
        return False
    if effect.effect == update_capability.AUTO_EFFECT_INSTALL:
        return True
    # Below the policy floor the effect is mandatory whatever `unattended_apply`
    # says, so the night still asks the policy before restarting onto it.
    return effect.effect == update_capability.AUTO_EFFECT_MANDATORY and unattended_apply_allowed()


def _desktop_installs() -> bool:
    """Whether the night may update this headless Windows desktop install. BLOCKING.

    The Windows desktop bundle with no desktop app hosting its gateway and no
    policy provider owning its updates, on the official update source (an
    overridden one needs the host's own ``kirocrew update``), where the policy
    allows unattended applies and the install's own checks pass
    (``local_checks``: an all-users install under an account that is not an
    administrator, for one, could never install it), and where the Windows
    PowerShell the next start's signature check runs is found and runs in
    FullLanguage (``powershell_language_mode.full_language``). Its next start
    verifies the signed installer and runs it silently (``update_boot_apply``),
    the path a person's restart takes.
    """
    import kiro_crew
    from kiro_crew import powershell_language_mode
    from kiro_crew.platform import desktop_installer_update as desktop
    from kiro_crew.platform.update_governance import unattended_apply_allowed
    from kiro_crew.update_boot_apply import _headless_desktop

    if not (_headless_desktop() and not desktop.source_overridden() and unattended_apply_allowed()):
        return False
    try:
        desktop.local_checks(kiro_crew.__version__)
        powershell = desktop._powershell()
    except desktop.DesktopUpdateError as exc:
        logger.debug("overnight update: this desktop install cannot update unattended: %s", exc)
        return False
    if not powershell_language_mode.full_language(powershell):
        logger.debug("overnight update: Windows PowerShell does not run in FullLanguage here")
        return False
    return True


def _census(state: Any) -> Any:
    from kiro_crew.dashboard.handlers import updates

    return updates._quiescence_of(state, quiet_window_secs=quiescence.QUIET_WINDOW_SECS)


def _busy(state: Any) -> str:
    """Why the gateway is not idle now, or ``""``."""
    if state._gateway_restart_in_progress or update_ownership.current_owner() is not None:
        return "an update or restart step is running"
    census = _census(state)
    if census is None:
        return "the work census could not be read"
    if not census.quiescent:
        return (
            f"turns {census.turns}, background {census.background}, queued messages "
            f"{census.queued_messages}, pending approvals {census.pending_approvals}"
        )
    return _lifecycle_answer("overnight_busy")


# ── the night ─────────────────────────────────────────────────────────────────


def _night_key(window_end: float) -> str:
    _name, zone = overnight_zone()
    return datetime.fromtimestamp(window_end, tz=zone).date().isoformat()


async def _unresumable_count(unresumable: Callable[[], Any] | None) -> int:
    """How much running work the restart could not resume; an error counts as one.

    *unresumable* answers an int or an awaitable of one (the gateway's count
    reads run folders off the loop).
    """
    if unresumable is None:
        return 0
    try:
        answer = unresumable()
        if inspect.isawaitable(answer):
            answer = await answer
        return max(0, int(answer))
    except Exception:
        logger.warning("overnight update: the unresumable work count failed", exc_info=True)
        return 1


async def run_night(
    state: Any, *, deadline: float, unresumable: Callable[[], Any] | None = None
) -> str:
    """The night's restart, after the coordinator's check; returns what it did.

    *deadline* is the window's end, epoch seconds. *unresumable* counts the
    running turns no restart record covers (channel threads with no chat page);
    the restart logs that count and does not wait for them.
    """
    import kiro_crew
    from kiro_crew import update_boot_apply
    from kiro_crew.dashboard.handlers import updates

    if update_boot_apply.hosted_by_desktop():
        return "desktop"
    if not await asyncio.to_thread(overnight_enabled):
        return "off"
    running = kiro_crew.__version__
    record = await asyncio.to_thread(read_record)
    night = _night_key(deadline)
    # One restart a night, so a spent night has nothing to look for. A record an
    # older build wrote for its same-version relaunch (``relaunched``) did not
    # spend it.
    if record.get("night") == night and not record.get("relaunched"):
        if record.get("to") == running:
            return f"restarted onto {running} tonight"
        return "done_tonight"
    why: list[str] = []
    version = await asyncio.to_thread(waiting_version, running, why)
    # A gateway that runs through the stable link cannot build beside itself, and
    # a headless Windows desktop install cannot replace the files it runs from
    # (``relaunch_first``): its one restart arms the update, and the next start
    # installs it before it serves or resumes anything.
    relaunch = False
    target = version
    if not version:
        pending = await asyncio.to_thread(relaunch_first, running, why)
        if pending:
            relaunch = True
            target = pending
        else:
            # The last reason is this install's: relaunch_first names one for the
            # offer and on its own route, else waiting_version's stands.
            return f"nothing ({why[-1]})"
    refusal = update_ownership.restart_refusal()
    target_refusal = None if refusal else (await updates._resolve_restart_target())[2]
    if refusal or target_refusal:
        logger.warning(
            "overnight update: the restart cannot run (%s); trying the next night",
            refusal or (target_refusal[1] if target_refusal else ""),
        )
        return "refused"
    if relaunch and await asyncio.to_thread(update_boot_apply._headless_desktop):
        # The next start installs this update before it serves, and refuses an
        # installer it cannot fetch or verify. Stage and verify it now, while this
        # gateway serves, so that refusal costs no restart; the start reuses the file.
        from kiro_crew import update_next_start
        from kiro_crew.platform import desktop_installer_update as desktop

        try:
            await desktop.prepare(running, expected_version=target)
        except (desktop.DesktopUpdateError, OSError) as exc:
            logger.warning(
                "overnight update: the installer for %s could not be staged (%s); "
                "not restarting, trying the next night",
                target,
                exc,
            )
            # Shown where the start's own refusal shows (``pending_apply_error``).
            await asyncio.to_thread(
                update_next_start.keep_error_unless_armed, str(exc) or type(exc).__name__
            )
            return "refused"
    if relaunch:
        logger.warning(
            "overnight update: restarting onto %s; the next start installs it before it serves",
            target,
        )
    else:
        logger.info("overnight update: restarting onto %s", version)
    # No wait (the maintainer's ruling): the restart runs at its scheduled time,
    # whatever is running, and the resume carries the work it cuts.
    reason = _busy(state)
    if shutdown_event.is_set():
        return "shutdown"
    # Read again at the point of no return: the switch may have been turned off
    # during the check or the staging build, and a wake late in the
    # window may have run past its end while they ran.
    if not await asyncio.to_thread(overnight_enabled):
        return "off"
    if _wall() >= deadline:
        return "window_closed"
    # The zone in force now decides, not the one the night started in: a
    # timezone changed during the check or the staging moves the window.
    _name, zone = overnight_zone()
    if not _inside_window(_wall(), zone):
        logger.info("overnight update: it is not night in the configured timezone now")
        return "window_closed"
    # The offer may have moved during these checks (a channel switch, a newer
    # release): restart only onto what is still eligible now.
    now_target = await asyncio.to_thread(relaunch_first if relaunch else waiting_version, running)
    if now_target != target:
        logger.info("overnight update: the update changed during the checks; not restarting")
        return "changed"
    # Close admission BEFORE the last census, so work nothing resumes (a workflow
    # run, a script cron) cannot start between that census and the restart. The
    # forced admission skips only the busy judgement; its pause, drain and fence
    # still run. Unwired only where no orchestrator runs.
    held = False
    admit = getattr(state, "_restart_admission", None)
    if callable(admit):
        admission = admit(force=True)
        if inspect.isawaitable(admission):
            admission = await admission
        if getattr(admission, "admitted", None) is False:
            logger.info("overnight update: the restart was not admitted (%s)", admission.reason)
            await asyncio.to_thread(
                _write_record, {"night": night, "at": _wall(), "failed": _failed(record)}
            )
            return "refused"
        held = getattr(admission, "admitted", None) is True
    attempt: dict[str, Any] = {
        "night": night,
        "from": running,
        "to": target,
        "at": _wall(),
        "failed": _failed(record),
    }
    spent: dict[str, Any] = {"night": night, "at": attempt["at"], "failed": _failed(record)}
    # Filled on the worker thread, so a cancel that lands while the arm is being
    # written still learns the stamp the take-back below needs.
    taken: dict[str, float] = {}

    def _arm() -> bool:
        """Whether *target* is armed now, by this night or already by a person."""
        from kiro_crew import update_next_start

        own = update_next_start.arm_if_unarmed(target, by="overnight")
        if own is not None:
            taken["armed_at"] = own.armed_at
            return True
        # A person's arm stands. Theirs to keep: the night never stamps or drops
        # it, and restarts onto it only when it names this same version.
        return update_next_start.read().armed_version == target

    commits = update_ownership.restart_commit_count()
    handed = False
    written = False
    restarted = False
    try:
        # Inside the try: a cancel while this counts must reopen the admission too.
        # Work no record resumes (a Slack thread nobody opened here, a workflow
        # run, a script cron) is cut; it is counted for the log, never waited on.
        lost = await _unresumable_count(unresumable)
        if lost:
            logger.warning(
                "overnight update: restarting with %d running item(s) no restart record resumes",
                lost,
            )
        if reason:
            logger.info(
                "overnight update: work still running (%s); it resumes after the restart", reason
            )
        if relaunch and not await _to_end(asyncio.to_thread(_arm)):
            logger.info("overnight update: another version is armed; left to a person")
            return "armed"
        written = True
        await _to_end(asyncio.to_thread(_write_record, attempt))
        # Forced: the restart does not wait for running turns. It still takes the
        # pause, drains the inbound callbacks and fences them, then records every
        # chat it cuts (``restart_resume``), which the next start resumes. An exec
        # ends this task with the process. From here it owns the admission: it
        # reopens it when it stops short.
        handed = True
        restarted = await updates._restart_gateway(
            state, force=True, admission_held=held, overnight=True
        )
    finally:
        # A restart past its point of no return (it closed the sessions) leaves its
        # arm and attempt to the next start. One that never got there, refused or
        # cancelled, takes them back, so a later start a person makes neither
        # installs an update nobody restarted for nor reads the attempt as a failed
        # install of its version.
        try:
            if not restarted and update_ownership.restart_commit_count() == commits:
                await _to_end(_take_back(state, taken.get("armed_at"), spent if written else None))
        finally:
            # Not handed to the restart: the admission is still this night's.
            if held and not handed:
                await _to_end(updates._release_admission(state))
    if restarted:
        return "restarted"
    logger.warning("overnight update: the restart was refused; trying the next night")
    return "refused"


async def _to_end(work: Any) -> Any:
    """Await *work* to its end even when this task is cancelled meanwhile, then re-raise the cancel.

    For the writes a stopped night must not leave half done: a cancel that lands
    while one runs on a worker thread would otherwise return before it lands, and
    the take-back that follows would read the state from before it.
    """
    task = asyncio.ensure_future(work)
    cancelled = False
    while True:
        try:
            result = await asyncio.shield(task)
            break
        except asyncio.CancelledError:
            if task.done():
                raise
            cancelled = True
        except BaseException as exc:
            # The work failed while a cancel waited: the cancel still wins, so the
            # coordinator stops instead of logging the failure and looping on.
            if cancelled:
                raise asyncio.CancelledError() from exc
            raise
    if cancelled:
        raise asyncio.CancelledError()
    return result


async def _take_back(state: Any, armed_at: float | None, spent: dict[str, Any] | None) -> None:
    """Undo a night whose restart did not run: drop its own arm, record the night as spent."""
    if armed_at is not None:
        from kiro_crew import update_next_start

        try:
            await asyncio.to_thread(update_next_start.disarm, armed_at)
        except Exception:
            logger.warning("overnight update: the arm could not be taken back", exc_info=True)
    if spent is not None:
        try:
            await asyncio.to_thread(_write_record, spent)
        except Exception:
            logger.warning("overnight update: the record could not be written", exc_info=True)


async def settle_last_night(state: Any) -> str:
    """At the coordinator's first cycle: note a restart that did not bring its version in.

    Posts the one bell entry this feature has, for that failure only, or for the
    one the desktop app hands on (:data:`DESKTOP_NOT_INSTALLED_ENV`). Popped, so
    a restart of this process does not post it again.
    """
    import kiro_crew

    handed = os.environ.pop(DESKTOP_NOT_INSTALLED_ENV, "")
    lost = await asyncio.to_thread(note_boot, kiro_crew.__version__) or handed
    if lost and state is not None:
        try:
            state.notify(
                "update",
                f"Kiro Crew {lost} was not installed overnight",
                "The overnight restart came back on the version it left. Restart Kiro Crew "
                "yourself, or update from Settings > About.",
                i18n={"id": "overnight_update_not_installed", "params": {"version": lost}},
                # Said once; the old version keeps running until the person acts.
                waits_on_person=True,
            )
        except Exception:
            logger.debug("overnight update: bell entry failed", exc_info=True)
    return lost
