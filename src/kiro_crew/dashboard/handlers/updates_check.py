"""Running the update check, and the status fields that report it.

One finite check task is shared by every isolated caller (the automatic
coordinator, the update popup, a channel switch, the arm path) and another by the
machine owner's click in About that runs the check; each reads a git checkout's
upstream, a configured command provider or the release feed, and records the
verdict. The check's clock, generation and tasks
live here with every function that reads or rebinds them.

Served through :mod:`kiro_crew.dashboard.handlers.updates`, which callers and tests import
and patch; this module never imports it.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time

import aiohttp
from aiohttp import web

from kiro_crew import __version__ as _local_version
from kiro_crew import (
    platform_compat,
    release_channel,
    update_next_start,
    update_overnight,
    update_restart_ready,
)
from kiro_crew.changelog import base_version, release_of_build
from kiro_crew.config.loader import (  # noqa: F401 - overlay_pins: the updates facade serves it
    KiroCrewConfig,
    overlay_pins,
)
from kiro_crew.config.overlay_owners import overlay_pin
from kiro_crew.dashboard.handlers import _update_image
from kiro_crew.dashboard.handlers._update_feed import fetch_feed_bytes
from kiro_crew.dashboard.handlers.updates_verdict import (
    _capability_fields,
    _channel_move_pending,
    _display_local_version,
    _display_version,
    _effective_min_version,
    _effective_update_required,
    _is_newer,
    _refresh_auto_update_effect_once,
    _set_update_info,
    _status_auto_update_effect,
    _status_auto_update_manual_only,
    _update_info,
    remediation_command,
)
from kiro_crew.git_divergence import DivergenceUnreadable, count_divergence
from kiro_crew.git_tmp_packs import UPDATE_FETCH_TIMEOUT_S
from kiro_crew.platform import feed_trust
from kiro_crew.platform.update_capability import (
    CHECK_DEFERRED,
    CHECK_FAILED,
    CHECK_SUCCEEDED,
    CHECK_UNCHECKED,
    ERR_FEED_MALFORMED,
    ERR_FEED_UNREACHABLE,
    ERR_GIT_FETCH_FAILED,
    ERR_GIT_READ_FAILED,
    ERR_UNKNOWN,
    ERR_VERSION_UNPARSEABLE,
    EXTERNALLY_MANAGED_MESSAGES,
    MANAGED_BY_COMMAND,
    MANAGED_BY_CONTAINER,
    MANAGED_BY_ELECTRON,
    MANAGED_BY_GIT,
    MODE_NONE,
    MODE_NOTIFY,
    UNAVAILABLE_COMMANDS_UNSUPPORTED,
    UpdateCapability,
    bundled_by_desktop_app,
    default_install_root,
    derive_capability,
)
from kiro_crew.platform.update_fetch import fetch_and_pin_upstream
from kiro_crew.platform.update_governance import (
    git_command_env,
    manual_check_operator_transport,
    min_version,
    repo_exec_config_reason,
    update_required,
    upstream_remote_and_branch,
)
from kiro_crew.platform.update_layout import cdn_bases as _cdn_bases
from kiro_crew.platform.update_layout import release_channel as _release_channel
from kiro_crew.platform.update_provider import (
    ERR_REFUSED_ON_PLATFORM,
    CommandProvider,
    resolve_provider,
)

logger = logging.getLogger("kiro_crew.dashboard.handlers.updates")


#: Bumped whenever the thing a check is computed AGAINST changes (today: a channel
#: switch). A check already talking to the OLD channel's feed cannot be cancelled,
#: so without this it finishes afterwards and re-pins its stale verdict plus the
#: 12-hourly clock — pinning a stale answer for half a day to a channel the
#: install has left.
_check_generation = 0

_UPDATE_CHECK_INTERVAL = 12 * 60 * 60


_last_update_check: float = 0.0

#: The finite operation shared by every isolated check -- the automatic
#: coordinator, the update popup, a channel switch, the arm path -- so every
#: caller consumes one completed verdict.
_check_task: asyncio.Task[dict[str, object]] | None = None
_check_task_generation: int | None = None

#: The same, for a check the machine owner started with a click in About. Its
#: own slot so the click is never answered by an isolated run: only its fetch may
#: read the operator's git config (:func:`manual_check_operator_transport`).
_manual_check_task: asyncio.Task[dict[str, object]] | None = None
_manual_check_task_generation: int | None = None

#: The cache as the last successful click under the operator's git config left
#: it. While the cache still equals it, ``GET`` answers with it and runs no check
#: (:func:`_update_check_response`); a write of a different verdict ends that.
_click_verdict: dict[str, object] | None = None

#: ``schema`` every CLI artifact manifest carries. A payload without it is not a
#: manifest and must not be read as one.
_CLI_MANIFEST_SCHEMA = "kirocrew-cli-artifact-manifest-v1"

#: Same ceiling ``cli.sh`` applies with ``curl --max-filesize`` when it fetches
#: the very same document. Enforced against RECEIVED bytes, not Content-Length.
_FEED_MAX_BYTES = 65536
_FEED_TIMEOUT_SECS = 15

#: Total deadline for a source checkout's update fetch, shared with
#: ``kirocrew update`` (see ``git_tmp_packs.UPDATE_FETCH_TIMEOUT_S``).
_GIT_FETCH_TIMEOUT_S = UPDATE_FETCH_TIMEOUT_S

_VERSION_RE = re.compile(r"^[A-Za-z0-9._+!-]{1,64}$")
_PUB_DATE_RE = re.compile(r"^[0-9TZ:.\-]{1,32}$")
#: The feed's forced-update floor must be a bare release (``0.6.0``) — the
#: publisher enforces the same shape, so anything else here is tampering or
#: hand-editing and is dropped rather than compared.
_MIN_VERSION_RE = re.compile(r"^[0-9]+(?:\.[0-9]+)*$")


def _update_policy_file() -> str:
    """The home policy file when its update commands manage this install, else ``""``.

    Only the home tier is named. The commands are the top tier's alone, so under a
    central, env-pointed or bundled policy, editing the home file changes nothing.
    """
    if _update_info.get("managed_by") != MANAGED_BY_COMMAND:
        return ""
    from kiro_crew.platform.context import current_context
    from kiro_crew.platform.governance import TIER_HOME, _policy_home_path

    if getattr(current_context().governance, "tier", "") != TIER_HOME:
        return ""
    return str(_policy_home_path())


def last_checked_at() -> float | None:
    """When the last update check finished (epoch seconds), or None if none has.

    The status frame and the check and channel responses all carry this one
    stamp, so the dashboard can tell which of two answers is newer.
    """
    return _last_update_check or None


def status_update_fields(next_start: dict[str, object] | None = None) -> dict[str, object]:
    """The update fields ``/api/status`` and the WebSocket push both carry.

    One reader for both emitters: the hot path carries a deliberate SUBSET of the
    contract (the full thing lives on ``GET /api/update/check``), and two
    hand-rolled copies of that subset would drift the moment a field is added.

    ``update_available`` is passed through unflattened — ``None`` means no
    verdict, and coercing it to ``False`` here would hand the dashboard the
    "never checked reads as current" bug at the last step.

    *next_start* is :func:`update_next_start.status_fields` read by a caller
    that took the file read off the event loop; left out, it is read here.
    """
    available = _update_info.get("update_available")
    ahead = _update_info.get("commits_ahead")
    behind = _update_info.get("commits_behind")
    return {
        "update_available": available if isinstance(available, bool) else None,
        "update_can_apply": bool(_update_info.get("can_apply")),
        "update_check_status": str(_update_info.get("check_status") or CHECK_UNCHECKED),
        "update_command": remediation_command(_update_info),
        # The candidate release's version string, so the proactive update popup
        # can key its per-version snooze/skip without calling the check
        # endpoint (which runs a full check per request). Empty until a check
        # has found a newer build. The changelog text stays OFF this hot-path
        # subset — consumers fetch it on demand.
        #
        # RAW, never folded: this is the same string ``InAppUpdateFlow``,
        # ``api_update_arm``, and the snooze/skip persisted-record key key on —
        # the shadow-venv apply step compares it byte-for-byte against the
        # installed ``kiro_crew.__version__``, which is never folded either
        # (promotion never re-stamps the bytes). For a display-only clean
        # version, use ``update_latest_version_display`` below (or the
        # ``/api/update/check`` endpoint's ``latest_version_display``).
        "update_latest_version": str(_update_info.get("latest_version") or ""),
        # DISPLAY-ONLY fold of the candidate above (clean base on the stable
        # channel), consumed by the proactive update popup's "vX is available"
        # text. The popup's per-version snooze/skip records and every arm
        # path keep keying on the RAW `update_latest_version`.
        "update_latest_version_display": _display_version(
            str(_update_info.get("latest_version") or ""),
            str(_update_info.get("channel") or ""),
        ),
        "update_channel": str(_update_info.get("channel") or ""),
        # The About page's "Upcoming update" block: version, date, highlights,
        # notes link of an announced build. ``None`` when there is no
        # announcement. Display only.
        "update_upcoming": _update_info.get("upcoming") or None,
        # Is the running build ahead of everything the FOLLOWED channel
        # publishes? The panel keys its "you must re-run the installer to move
        # onto this lane" copy on this rather than on a comparison of
        # ``update_channel`` against the version-derived ``release_channel``:
        # promotion never re-stamps, so every promoted-stable install looks
        # insider-stamped and read as permanently mid-switch. See
        # ``_channel_move_pending``.
        "update_channel_move_pending": _channel_move_pending(),
        # The panel needs WHO manages the update to speak honestly: a
        # command-managed host must not render the self-managed installer
        # instructions its policy exists to bypass.
        "update_managed_by": str(_update_info.get("managed_by") or ""),
        # The file the policy notice tells the user to edit, so it can say where
        # it is. Empty unless that file is the one owning updates.
        "update_policy_file": _update_policy_file(),
        # Commit distance for a git checkout, both directions, so the About
        # panel's badge can tell DIVERGED (ahead and behind at once — reported
        # as ``update_available: False`` because the apply path must never be
        # offered local commits) from genuinely current without waiting for a
        # manual check. 0/0 everywhere except a successful git-checkout check.
        "update_commits_ahead": ahead if isinstance(ahead, int) else 0,
        "update_commits_behind": behind if isinstance(behind, int) else 0,
        "update_last_checked_at": last_checked_at(),
        "update_check_interval_secs": _UPDATE_CHECK_INTERVAL,
        # Mandatory-update verdict (governance pin OR feed floor) plus the floor
        # that triggered it, on the hot path because the proactive update popup
        # reads the status frame, not the check endpoint — a forced prompt must
        # not depend on the user opening Settings first. Both reads are
        # in-memory (boot-frozen governance + the cached check result).
        "update_required": _effective_update_required(),
        "update_min_version": _effective_min_version(),
        # The administrator's floor (``updates.min_version``) binds this install,
        # whatever the feed floor says. A prompt it requires is never closable.
        "update_required_by_policy": update_required(_local_version),
        # A container only: the newer image the last check confirmed can be
        # pulled, and the command that pulls it. A container reports no update
        # of its own, so below the minimum version these are what the forced
        # prompt offers. Empty everywhere else.
        "update_image_version": str(_update_info.get("image_available_version") or ""),
        "update_image_command": str(_update_info.get("image_pull_command") or ""),
        # Whether the in-app arm+approve path applies to this install. The SPA
        # gates its Update button on this, never on managed_by alone — that
        # value also covers bare source installs whose arm would 409.
        "update_can_arm": bool(_update_info.get("can_arm")),
        # What an available update leads to here: ``install`` (with the
        # auto-update switch on), ``notify`` (the switch cannot install on this
        # install), ``mandatory`` (a policy floor installs it regardless), or
        # ``unknown`` before the first derivation. The same derivation the
        # gateway's update loop acts on, so the switch's label cannot promise
        # what the loop will not do.
        "update_auto_effect": _status_auto_update_effect(),
        # ``notify`` only because the security policy turns unattended installs
        # off: a person's Update still installs here. The switch's note reads it,
        # since ``update_can_apply`` is false on a managed venv whose Update is
        # the arm and approve flow.
        "update_auto_manual_only": _status_auto_update_manual_only(),
        # Whether the desktop app bundles and launches this gateway, from the
        # baked packaging stamp. Independent of who owns the update: a policy
        # ``updates`` provider makes ``update_managed_by`` read ``command`` on
        # that same bundle. ``update_auto_effect`` still reports what THIS
        # gateway's loop does there — the provider's answer — because the
        # provider, not the app's updater, is what the loop runs.
        "update_bundled_by_app": bundled_by_desktop_app(),
        # "Update ready, restart to use it": see ``kiro_crew.update_restart_ready``.
        **update_restart_ready.status_fields(),
        # The update a person armed for the next start, whether the install on
        # disk already moved past what runs, and what the last boot-time apply
        # said: see ``kiro_crew.update_next_start``.
        **(update_next_start.status_fields() if next_start is None else next_start),
        # The RUNNING build's version folded for display (clean base on the
        # stable channel), so the About page's version chip can show `0.4.0`
        # instead of the promoted candidate's baked-in `0.4.0rc14` stamp.
        # DISPLAY-ONLY sibling of the raw `version` the WS frame and
        # /api/status carry: that one is functional — the SPA compares it
        # across pushes to force a reload over a gateway upgrade, and folding
        # it would collapse e.g. `0.4.1rc1` -> `0.4.1` and `0.4.1rc2` ->
        # `0.4.1`, masking the very upgrade the reload detection exists to
        # catch. Falls back to the raw version until a check has resolved the
        # channel (`_display_local_version` keys on it; only stable folds).
        "version_display": _display_local_version(),
    }


async def api_update_check(request: web.Request) -> web.Response:
    """GET /api/update/check — the update capability contract for this install.

    Runs the isolated check (the update popup). A person's click in About that
    runs the check is ``POST`` (:func:`api_update_check_now`). While the cache still holds
    the verdict of the last successful click whose fetch used the operator's git
    config (:data:`_click_verdict`), it answers with that verdict and runs no check.

    ``state`` and ``progress`` are absent on purpose: they describe an apply/drain
    lifecycle that does not exist yet, and serving them as constants would
    advertise transitions a consumer could poll for forever.
    """
    return await _update_check_response(manual=False)


async def api_update_check_now(request: web.Request) -> web.Response:
    """POST /api/update/check — a person's click; same body as ``GET``.

    Only the machine owner's click may fetch with the operator's git config
    (:func:`manual_check_operator_transport`); any other caller is answered as
    ``GET`` is.
    """
    # Function-local: ``source_providers`` reaches back into sibling handler modules.
    from kiro_crew.dashboard.handlers.source_providers import is_host_owner_dashboard_request

    return await _update_check_response(manual=is_host_owner_dashboard_request(request))


async def _update_check_response(*, manual: bool) -> web.Response:
    """Run a check, or reuse a click's verdict, and answer with the capability contract."""
    # The manual Check is the other way the effect becomes known before the
    # update loop's first cycle: the user asked, so the derivation's git probes
    # are warranted here where a status frame could not afford them. Alongside
    # the check (the two are independent), and through the shared single-flight
    # task, so N tabs opening About at once derive once.
    verdict: dict[str, object] | None = None
    if not manual and _click_verdict is not None and _click_verdict == _update_info:
        await _refresh_auto_update_effect_once()
    else:
        check = _do_update_check(manual=True) if manual else _do_update_check()
        verdict, _ = await asyncio.gather(check, _refresh_auto_update_effect_once())
    # This request's own run, not the shared cache: the other slot's check can
    # write that cache while the reads below are awaited.
    info: dict[str, object] = verdict if isinstance(verdict, dict) else dict(_update_info)
    # Offloaded for the same reason as every other config read in the update
    # handlers: the data home can be network-backed.
    cfg = await asyncio.to_thread(KiroCrewConfig.load)
    pin = await asyncio.to_thread(overlay_pin, "overnight_update")
    next_start = await asyncio.to_thread(update_next_start.status_fields)
    return web.json_response(
        {
            **info,
            "current_version": _display_local_version(),
            # The same stamp the status frame carries as `update_last_checked_at`,
            # taken by this request's own run, like the verdict above.
            "last_checked_at": info.get("last_checked_at", last_checked_at()),
            "update_auto_effect": _status_auto_update_effect(),
            # DISPLAY-ONLY sibling of the raw `latest_version` above (unpacked
            # via `**info`) — folds a promoted stable candidate's
            # insider/rc stamp to the clean release it means. `latest_version`
            # itself MUST stay raw: it is what `InAppUpdateFlow` and
            # `api_update_arm` arm against, compared byte-for-byte against the
            # installed build's own never-folded `__version__`.
            "latest_version_display": _display_version(
                str(info.get("latest_version") or ""),
                str(info.get("channel") or ""),
            ),
            "overnight_update": cfg.overnight_update,
            # When the next night's update runs, and in which zone, for the switch's line.
            **(await asyncio.to_thread(update_overnight.status_fields)),
            # Whether config.local.json pins it, and whose entry it is, so the
            # panel can explain a switch that snaps back: this endpoint's writer
            # updates the base file, which the overlay deep-merges over.
            **pin.fields(),
            # Surface the pin so the dashboard can say WHY an update is mandatory
            # rather than showing a bare button. ``minimum_version_enforced``
            # stays governance-only (its historical meaning); the combined
            # verdict and the feed floor ride ``update_required`` /
            # ``feed_min_version`` (the latter via ``info`` above).
            "minimum_version_enforced": min_version(),
            "update_required": _effective_update_required(),
            "update_min_version": _effective_min_version(),
            **next_start,
        }
    )


def _invalidate_update_check(channel: str) -> None:
    """Drop the cached verdict so a stale one cannot be read as current.

    Called when the thing the verdict was computed AGAINST changes — today only a
    channel switch. Resetting to no verdict rather than leaving the old result is
    what keeps the honesty pair intact if the follow-up check no-ops (another one
    already in flight): the panel then says "not checked yet" instead of
    presenting the previous channel's answer as this channel's.

    Bumping the generation is the other half, and the load-bearing one: a check
    ALREADY running against the previous channel's feed cannot be cancelled, so
    without a generation it finishes after this reset and re-pins its stale verdict
    plus the 12-hourly clock. :func:`_do_update_check` compares the generation on
    the way out and discards a superseded result.

    ``channel`` is PASSED IN, never read here. The caller is on the event loop and
    has just written and validated the value, so re-reading
    ``$KIROCREW_HOME/channel`` would be both redundant and a synchronous read on a
    data home the operator may have put on a network mount — the same stall that
    freezes the liveness heartbeat. It is carried through the reset rather than
    left blank so the status pushed between here and the check landing still names
    the channel the user just chose.
    """
    global _last_update_check, _check_generation
    _check_generation += 1
    _last_update_check = 0.0
    _set_update_info(channel=channel)


async def _can_arm_this_install() -> bool:
    """Whether the in-app arm+approve path applies here. Best-effort.

    Probed rather than derived from ``managed_by``: that value also covers bare
    source installs the arm endpoint refuses, so the wider signal would render a
    dead button. Offloaded — it resolves venv paths on disk — and a failure
    answers False, since this runs on the paths that are already reporting one.
    """
    from kiro_crew.platform.wheel_engine import running_from_managed_venv

    try:
        return await asyncio.to_thread(running_from_managed_venv)
    except Exception:
        logger.debug("managed-venv probe failed; reporting can_arm False", exc_info=True)
        return False


def _release_update_check_task(task: asyncio.Task[dict[str, object]]) -> None:
    """Drop ownership even when every caller stopped waiting for the worker."""
    global _check_task, _check_task_generation, _manual_check_task
    global _manual_check_task_generation

    if _check_task is task:
        _check_task = None
        _check_task_generation = None
    if _manual_check_task is task:
        _manual_check_task = None
        _manual_check_task_generation = None


def _judge_install() -> tuple[str, UpdateCapability]:
    """The install root and the capability derived for it, so the git check reads the judged tree."""
    root = default_install_root()
    return root, derive_capability(install_root=root)


async def _do_update_check(*, manual: bool = False) -> dict[str, object] | None:
    """Run one shared update check and wait for a current-channel verdict.

    *manual* selects the slot of a check the machine owner started; every other
    caller shares the isolated slot. The two slots never share a run.
    Returns the verdict that run recorded, a copy taken as it finished, so a
    caller that awaits more work afterwards does not read a verdict the other
    slot wrote to the shared cache in the meantime.
    """
    global _check_task, _check_task_generation, _manual_check_task
    global _manual_check_task_generation

    while True:
        generation = _check_generation
        if manual:
            running, running_generation = _manual_check_task, _manual_check_task_generation
        else:
            running, running_generation = _check_task, _check_task_generation
        if running is None:
            running = asyncio.create_task(
                _run_update_check(manual=True) if manual else _run_update_check()
            )
            running_generation = generation
            if manual:
                _manual_check_task, _manual_check_task_generation = running, generation
            else:
                _check_task, _check_task_generation = running, generation
            running.add_done_callback(_release_update_check_task)

        try:
            # No request owns the worker. A disconnected HTTP caller cannot cancel
            # the check under the recurring coordinator or another waiter.
            await asyncio.shield(running)
        finally:
            if running.done():
                _release_update_check_task(running)
        if running_generation != _check_generation:
            # A channel switch needs a fresh task before any caller returns an
            # unchecked current-channel cache.
            continue
        result = running.result()
        return result if isinstance(result, dict) else None


async def _cancel_update_check() -> None:
    """Cancel and reap both check workers during gateway shutdown only."""
    for task in (_check_task, _manual_check_task):
        if task is None:
            continue
        if not task.done():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        _release_update_check_task(task)


async def _run_update_check(*, manual: bool = False) -> dict[str, object]:
    """Refresh ``_update_info``: is a newer build available for THIS install?

    The install's capability — who owns its bytes, and whether this process can
    apply an update at all — comes from
    :func:`~kiro_crew.platform.update_capability.derive_capability`, the one
    derivation every update surface shares. Three answers follow from it:

    * **defers** — a desktop bundle or a container. This gateway is NOT the
      update surface, so it reports which surface is, as a DEFERRAL rather than a
      failure. The release feed's forced-update floor is still read for it
      (:func:`_desktop_floor_fields`, :func:`_container_image_fields`).
    * **git checkout** — fetch the remote, then report an update when the
      checkout can be FAST-FORWARDED (behind its upstream and not ahead of it) OR
      when the remote ``src/kiro_crew/__init__.py`` ``__version__`` outranks the
      imported one. This is also the only layout ``POST /api/update`` can act on.
    * **everything else** — the ``cli.sh`` managed venv, a cloud/EC2 source
      install. Compare against the release channel feed the installer pulled
      from.

    Every exit path writes the cache, failures included: a check that could not
    run records an ``error_code`` and leaves ``check_status`` at ``failed``, so no
    caller can mistake a non-answer for a verdict.

    *manual* is a check the machine owner started; only its git-checkout fetch
    may use the operator's git config (:func:`_check_git_checkout`).
    """
    global _last_update_check

    # Snapshot the generation: everything written below describes the channel as it
    # is RIGHT NOW, and a switch mid-flight makes that verdict describe a lane the
    # install has left.
    generation = _check_generation

    # A no-I/O seed, so the except path below always has something to report even
    # when the derivation itself is what failed.
    capability = UpdateCapability(
        supported=True,
        managed_by="",
        mode=MODE_NONE,
        can_download=False,
        can_apply=False,
        requires_restart=True,
    )
    # Seeded beside the capability above and for the same reason: the except
    # path reads it, and the resolution itself can be what failed.
    provider: object | None = None
    try:
        # A policy-defined provider OWNS the update on this host, the check
        # included. Consulted before the built-in capability derivation for the
        # same reason the apply path consults it first (see api_update_apply):
        # a host whose policy routes updates through an external command must
        # not have its badge computed against the feed/git mechanism that
        # policy excluded — the badge would then advertise updates the Update
        # button (which honors the provider) can never deliver.
        provider = await asyncio.to_thread(resolve_provider)
        if provider is not None:
            await _check_via_provider(provider)
        else:
            # Offloaded inside the worker's try: derivation shells out to git, so
            # it must not run on the event loop, and every failure must still reach
            # the cache/error cleanup below.
            proj, capability = await asyncio.get_running_loop().run_in_executor(
                None, _judge_install
            )
            if capability.defers:
                reason = capability.unavailable_reason or ""
                extra: dict[str, str] = {}
                if capability.managed_by == MANAGED_BY_CONTAINER:
                    # A container has no channel file and refuses a switch, so
                    # its lane is the one its own build was cut from.
                    extra = await _container_image_fields(release_channel.channel(_local_version))
                elif capability.managed_by == MANAGED_BY_ELECTRON:
                    # What the app's own feed offers is unknown here; the
                    # dashboard holds that offer and checks it against the floor.
                    extra = await _desktop_floor_fields()
                _set_update_info(
                    **_capability_fields(capability),
                    check_status=CHECK_DEFERRED,
                    **extra,
                )
                logger.debug(
                    "Update check deferred: %s", EXTERNALLY_MANAGED_MESSAGES.get(reason, "")
                )
            elif capability.managed_by == MANAGED_BY_GIT:
                if manual:
                    await _check_git_checkout(proj, capability, manual=True)
                else:
                    await _check_git_checkout(proj, capability)
            elif capability.managed_by == MANAGED_BY_ELECTRON:
                # Only the headless Windows desktop install reaches here: every
                # other desktop shape defers above.
                await _check_desktop_feed(capability)
            else:
                await _check_release_feed(capability)
    except Exception:
        logger.debug("Update check failed", exc_info=True)
        # ``can_arm`` rides along for the same reason the feed-failure paths
        # carry it: ``_set_update_info`` re-seeds it to False, so an unexpected
        # raise (a signature probe, a venv-layout read) would otherwise make a
        # managed venv look notify-only until the next successful check.
        # ``can_arm`` only where the arm endpoint could ever say yes. A policy
        # provider owns the update and that endpoint refuses outright, so
        # probing the venv after the PROVIDER branch raised would offer a
        # button whose answer is 409.
        _set_update_info(
            **_capability_fields(capability),
            can_arm=(provider is None and await _can_arm_this_install()),
            check_status=CHECK_FAILED,
            error_code=ERR_UNKNOWN,
        )
    finally:
        if generation != _check_generation:
            # A channel switch landed while this check was talking to the
            # PREVIOUS channel's feed. Discard the verdict and leave the clock
            # UNSTAMPED so the next poll re-checks the new lane immediately,
            # instead of pinning a stale answer for the full 12-hour interval.
            logger.debug("Discarding update check superseded by a channel switch")
            # Offloaded: this reads $KIROCREW_HOME/channel, and the data home can
            # be network-backed (NFS/SMB) where the read can stall long enough to
            # freeze the loop and the liveness heartbeat. Read rather than carried
            # in from the switch on purpose — the file is the authority on which
            # lane the install now follows, so a switch whose write failed cannot
            # leave the panel naming a channel that was never persisted.
            _set_update_info(channel=await asyncio.to_thread(_release_channel))
        else:
            # Stamped even on failure, so an offline host or a broken feed cannot
            # turn the 12-hourly background poll into a hot retry loop. The
            # dashboard's manual button calls this function directly and is never
            # rate-limited.
            _last_update_check = time.time()
    # Copied, with this run's stamp, before any await can hand the cache and the
    # clock to the other slot's run.
    return {**_update_info, "last_checked_at": last_checked_at()}


async def _check_git_checkout(
    proj: str, capability: UpdateCapability, *, manual: bool = False
) -> None:
    """Compare a git checkout in *proj* against its tracked remote.

    *proj* is a tree an agent can write, and this runs on the host at boot, on
    the 12-hourly poll and on a click in About that runs the check. So every git
    call here goes through the same guards as the unattended apply: ``git`` resolved
    off ``PATH``, :func:`git_command_env` pinning every fixed-key exec vector
    (``core.sshCommand``, ``core.fsmonitor``, ``core.hooksPath``,
    ``diff.external`` ...), and a :func:`repo_exec_config_reason` refusal for
    the repo-NAMED ones (``diff.<driver>.textconv``, ``filter.<name>.*``) that
    no pin can reach. The changelog diff also runs ``--no-textconv
    --no-ext-diff``, so no attribute can route it to a program.

    A *manual* check, where :func:`manual_check_operator_transport` allows it,
    runs the FETCH alone under ``git_command_env(human_transport=True)`` with the
    matching ``repo_exec_config_reason(..., human_transport=True)`` probe -- the
    pairing ``kirocrew update`` uses -- so the operator's credential helper signs
    in to a private remote, while the isolated env's ``GIT_ALLOW_PROTOCOL`` and
    ``GIT_PROXY_COMMAND`` still apply. Every other git call keeps the isolated
    env. A checkout whose own config the paired probe refuses (a repository-level
    ``credential.helper``, say) falls back to the isolated fetch, which can still
    answer for a remote that needs no helper.
    """
    global _click_verdict

    base: dict[str, object] = _capability_fields(capability)

    git = platform_compat.trusted_git_bin()
    if git is None:
        logger.warning("Update check skipped: no trustworthy git outside PATH")
        _set_update_info(**base, check_status=CHECK_FAILED, error_code=ERR_GIT_READ_FAILED)
        return
    exec_config = await asyncio.to_thread(repo_exec_config_reason, proj)
    if exec_config:
        logger.warning(
            "Update check skipped: %s, which git would run during the check", exec_config
        )
        _set_update_info(**base, check_status=CHECK_FAILED, error_code=ERR_GIT_READ_FAILED)
        return
    operator_transport = manual and await asyncio.to_thread(manual_check_operator_transport)
    if operator_transport:
        refused = await asyncio.to_thread(
            lambda: repo_exec_config_reason(proj, human_transport=True)
        )
        if refused:
            logger.info(
                "Update check: %s, so the fetch runs without the operator's git config",
                refused,
            )
            operator_transport = False
    # Carries the shared guards (trusted PATH, built-in transports only, no git
    # proxy, every fixed-key exec vector pinned, location vars stripped).
    env = git_command_env()

    # The tracked upstream to compare against, read from config (not the
    # `origin/<name>` short form). None for a detached HEAD or a branch with no
    # upstream: nothing to compare against, a failed check -- exactly what the
    # old bare `git fetch` + `rev-parse @{u}` reported.
    upstream = await asyncio.to_thread(upstream_remote_and_branch, proj)
    if upstream is None:
        logger.warning("Could not resolve the tracked upstream in %s", proj)
        _set_update_info(**base, check_status=CHECK_FAILED, error_code=ERR_GIT_READ_FAILED)
        return
    remote_name, remote_branch = upstream

    # Kept from the isolated env: GIT_ALLOW_PROTOCOL (the checkout's URL cannot
    # name a remote helper) and GIT_PROXY_COMMAND (no `core.gitProxy` command).
    fetch_env = env
    if operator_transport:
        operator_env = await asyncio.to_thread(lambda: git_command_env(human_transport=True))
        fetch_env = {
            **operator_env,
            "GIT_ALLOW_PROTOCOL": env["GIT_ALLOW_PROTOCOL"],
            "GIT_PROXY_COMMAND": env["GIT_PROXY_COMMAND"],
        }

    # The fetch runs through the shared isolated helper: a repo-defined hook
    # cannot fire on the fetch's ref write (it happens in a git dir the gateway
    # owns), while the fetched objects land in this checkout's object store. The
    # tip comes back as a commit id the reads below use directly; no ref in this
    # checkout is written. The same helper fetches for the unattended apply.
    remote_sha = await fetch_and_pin_upstream(
        proj,
        remote_name,
        remote_branch,
        git=git,
        env=fetch_env,
        timeout=_GIT_FETCH_TIMEOUT_S,
        # The two files of that commit the reads below open.
        paths=("src/kiro_crew/__init__.py", "CHANGELOG.md"),
    )
    if remote_sha is None:
        _set_update_info(**base, check_status=CHECK_FAILED, error_code=ERR_GIT_FETCH_FAILED)
        return

    local = await asyncio.create_subprocess_exec(
        git,
        "rev-parse",
        "HEAD",
        cwd=proj,
        env=env,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
        start_new_session=platform_compat.IS_POSIX,
        creationflags=platform_compat.CREATE_NEW_PROCESS_GROUP,
    )
    try:
        local_out, _ = await asyncio.wait_for(local.communicate(), timeout=10)
    except asyncio.CancelledError:
        await platform_compat.kill_and_reap(local)
        raise
    except asyncio.TimeoutError:
        await platform_compat.kill_and_reap(local)
        _set_update_info(**base, check_status=CHECK_FAILED, error_code=ERR_GIT_READ_FAILED)
        return

    local_sha = local_out.decode(errors="replace").strip()
    if not local_sha:
        logger.warning("Could not resolve HEAD in %s", proj)
        _set_update_info(**base, check_status=CHECK_FAILED, error_code=ERR_GIT_READ_FAILED)
        return

    # How far the checkout is from its upstream, BOTH directions. This — not the
    # version string — is what "up to date" means for a git checkout: the
    # version is bumped only at a release, so a checkout hundreds of commits
    # behind reads as current for as long as the next bump takes.
    #
    # Both counts are needed because one of the apply paths is DESTRUCTIVE.
    # The apply (`kirocrew update`, run at the start after a click armed it)
    # does ``git fetch`` + ``git reset --hard``, so an
    # update offered on a branch carrying local commits discards them with no
    # prompt. ``behind > 0`` alone is not safe: it is true both for a checkout
    # that is purely behind AND for a DIVERGED one (ahead and behind at once),
    # and the second is precisely the case with commits to lose. Only a checkout
    # that is behind and NOT ahead can be fast-forwarded, so only that one is
    # offered an update.
    counts = await count_divergence(proj, remote_sha, git=git, env=env)
    if isinstance(counts, DivergenceUnreadable):
        # A check that could not count must not answer "you are on the latest
        # version" — the unattended auto-apply reads this verdict.
        logger.warning("Could not count commits against upstream in %s (%s)", proj, counts.reason)
        _set_update_info(**base, check_status=CHECK_FAILED, error_code=ERR_GIT_READ_FAILED)
        return
    ahead, behind = counts.ahead, counts.behind
    # Fast-forwardable: behind, and carrying nothing of its own to lose.
    can_fast_forward = behind > 0 and ahead == 0

    # Compare the remote's version (or the on-disk one when already pulled).
    target_sha = remote_sha if local_sha != remote_sha else local_sha
    show = await asyncio.create_subprocess_exec(
        git,
        "show",
        "--no-textconv",
        f"{target_sha}:src/kiro_crew/__init__.py",
        cwd=proj,
        env=env,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
        start_new_session=platform_compat.IS_POSIX,
        creationflags=platform_compat.CREATE_NEW_PROCESS_GROUP,
    )
    try:
        show_out, _ = await asyncio.wait_for(show.communicate(), timeout=10)
    except asyncio.CancelledError:
        await platform_compat.kill_and_reap(show)
        raise
    except asyncio.TimeoutError:
        await platform_compat.kill_and_reap(show)
        _set_update_info(**base, check_status=CHECK_FAILED, error_code=ERR_GIT_READ_FAILED)
        return
    match = re.search(r'__version__\s*=\s*"(.+?)"', show_out.decode(errors="replace"))
    if not match:
        logger.warning("Could not read __version__ at %s", target_sha)
        _set_update_info(**base, check_status=CHECK_FAILED, error_code=ERR_GIT_READ_FAILED)
        return
    remote_version = match.group(1)
    # Two independent reasons a checkout is out of date, either one sufficient:
    #   * it is behind its upstream — commits to pull;
    #   * the on-disk ``__version__`` outranks the one this process IMPORTED, so
    #     the pull already landed and only a restart is missing.
    version_newer = _is_newer(remote_version, _local_version)
    if version_newer is None and not can_fast_forward:
        # Nothing left to go on: the version comparison failed AND there is no
        # fast-forwardable distance. A check that could not answer must not
        # answer "you are on the latest version". A fast-forwardable checkout is
        # a verdict on its own, so an unparseable version does not discard it.
        logger.warning(
            "Cannot compare local version %s against remote %s",
            _local_version,
            remote_version,
        )
        _set_update_info(
            **base,
            latest_version=remote_version,
            check_status=CHECK_FAILED,
            error_code=ERR_VERSION_UNPARSEABLE,
        )
        return
    # The version signal answers one question only: the pull already landed and
    # this process is still running the code from before it. That state IS
    # ``local_sha == remote_sha``, so requiring it is not a restriction but the
    # signal's actual domain.
    #
    # Without that gate the term reaches a case it was never about. A checkout
    # that pulled a version bump and then committed on top is AHEAD, so its
    # upstream still reads newer than the version this process imported — and
    # the apply would answer that by resetting hard
    # onto the upstream, dropping those commits. Its own preflight does not
    # catch it either: ``git diff HEAD origin/<branch> --quiet`` compares tree
    # CONTENT, so an ahead checkout whose commits changed anything reads as
    # "has new commits" and proceeds to the reset.
    restart_pending = bool(version_newer) and local_sha == remote_sha
    available = can_fast_forward or restart_pending

    changes = ""
    if available:
        diff_base = f"v{_local_version}" if local_sha == remote_sha else local_sha
        diff = await asyncio.create_subprocess_exec(
            git,
            "diff",
            # A tracked `.gitattributes` can name a diff driver for CHANGELOG.md;
            # these keep git's own text diff whatever the attributes say.
            "--no-textconv",
            "--no-ext-diff",
            f"{diff_base}..{target_sha}",
            "--",
            "CHANGELOG.md",
            cwd=proj,
            env=env,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
            start_new_session=platform_compat.IS_POSIX,
            creationflags=platform_compat.CREATE_NEW_PROCESS_GROUP,
        )
        try:
            diff_out, _ = await asyncio.wait_for(diff.communicate(), timeout=10)
        except asyncio.CancelledError:
            await platform_compat.kill_and_reap(diff)
            raise
        except asyncio.TimeoutError:
            await platform_compat.kill_and_reap(diff)
            # The version comparison already succeeded — report the update and
            # simply omit the changelog rather than discarding a good verdict.
            diff_out = b""
        # Extract added lines from the changelog diff.
        lines: list[str] = []
        for line in diff_out.decode(errors="replace").splitlines():
            if line.startswith("+") and not line.startswith("+++"):
                lines.append(line[1:])
        changes = "\n".join(lines).strip()

    _set_update_info(
        **base,
        update_available=available,
        changes=changes,
        latest_version=remote_version,
        version_newer=bool(version_newer),
        # The raw distance travels with the verdict so a consumer can tell the
        # diverged ``available: False`` from the current one and render "rebase
        # or merge" instead of "up to date".
        commits_ahead=ahead,
        commits_behind=behind,
        check_status=CHECK_SUCCEEDED,
    )
    if operator_transport:
        _click_verdict = dict(_update_info)


async def _fetch_feed_bytes(url: str) -> tuple[int, bytes]:
    """GET *url*, returning ``(status, body)`` with the body read BOUNDED.

    Split out as the single network seam of the update check so tests stub this
    one function instead of the aiohttp machinery — see the autouse guard in
    ``test/conftest.py`` that makes it impossible for the suite to reach the
    real CDN.
    """
    return await fetch_feed_bytes(url, timeout_secs=_FEED_TIMEOUT_SECS, max_bytes=_FEED_MAX_BYTES)


async def _check_via_provider(provider: CommandProvider) -> None:
    """Populate the cache from a policy-pinned command provider.

    A command-managed install has no release channel: the operator's commands
    decide what an update is and where it comes from, so ``channel`` is left to
    ``_set_update_info``'s empty reset and the panel hides the channel switcher
    instead of offering lanes the provider never reads. ``can_apply`` mirrors
    :meth:`CommandProvider.can_apply` — an ``apply_command`` exists AND can run
    on this platform — so the Update button is only offered when POST
    /api/update (which honors the provider first) can actually act. A True
    here does NOT imply a git checkout; git-reset callers gate on
    :func:`resolve_provider` themselves.

    The provider's error verdict maps to a FAILED check, never a raise: this
    runs inside :func:`_do_update_check`'s single-flight guard, and the honesty
    contract wants "the check failed" on the panel, not a silent dead badge.
    A platform that refuses every command (Windows) ran nothing, so it is a
    DEFERRED check with its own reason, not a failure a retry could clear.
    """
    fields: dict[str, object] = {
        "supported": True,
        "managed_by": MANAGED_BY_COMMAND,
        "mode": MODE_NOTIFY,
        "can_download": False,
        "can_apply": provider.can_apply(),
        "requires_restart": True,
    }
    result = await provider.check()
    if result.error == ERR_REFUSED_ON_PLATFORM:
        _set_update_info(
            **fields,
            check_status=CHECK_DEFERRED,
            unavailable_reason=UNAVAILABLE_COMMANDS_UNSUPPORTED,
        )
        return
    if result.error:
        logger.debug("Policy-defined update check failed: %s", result.error)
        _set_update_info(**fields, check_status=CHECK_FAILED, error_code=ERR_UNKNOWN)
        return
    _set_update_info(
        **fields,
        update_available=result.available,
        latest_version=result.remote_version,
        version_newer=result.available,
        check_status=CHECK_SUCCEEDED,
    )


async def _upcoming_for_feed(
    url: str,
    *,
    channel: str,
    available: bool,
) -> dict[str, object] | None:
    """The About page's "Upcoming update" record, or ``None`` when there is none.

    Display only: nothing here decides whether or when anything installs. The
    record is an optional ``announce.json`` naming a version newer than this
    install while the feed does not offer a build yet; once the feed offers one
    (``available``) the update card already describes it and nothing is added.
    Reading it costs one more bounded GET per check, through the same fetch,
    timeout and 12-hour cache as the manifest, and a missing or malformed file
    leaves no record.
    """
    if available:
        return None
    # Imported here, not at module level: a module-level name would be served
    # through the ``updates`` facade, which this display-only helper does not need.
    from kiro_crew.dashboard.handlers import _update_announce

    announcement = await _update_announce.fetch_announcement(
        url, _fetch_feed_bytes, channel=channel, max_bytes=_FEED_MAX_BYTES
    )
    if announcement is None or _is_newer(announcement["version"], _local_version) is not True:
        return None
    version = _display_version(announcement["version"], channel)
    return dict(_update_announce.compose_upcoming(announcement, version=version))


async def _read_feed_manifest(url: str, channel: str) -> tuple[dict[str, object] | None, str]:
    """Fetch and validate *channel*'s CLI manifest: ``(manifest, "")`` or ``(None, error_code)``.

    A returned manifest carries a ``version`` string that passed ``_VERSION_RE``.
    """
    try:
        status, raw = await _fetch_feed_bytes(url)
    except (aiohttp.ClientError, asyncio.TimeoutError, OSError):
        logger.debug("Release feed fetch failed: %s", url, exc_info=True)
        return None, ERR_FEED_UNREACHABLE
    if status != 200:
        logger.warning("Release feed %s returned HTTP %s", url, status)
        return None, ERR_FEED_UNREACHABLE
    if len(raw) > _FEED_MAX_BYTES:
        logger.warning("Release feed %s exceeded %d bytes", url, _FEED_MAX_BYTES)
        return None, ERR_FEED_MALFORMED
    try:
        manifest = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        logger.warning("Release feed %s is not valid JSON", url)
        return None, ERR_FEED_MALFORMED
    if not isinstance(manifest, dict):
        return None, ERR_FEED_MALFORMED
    # The channel assertion is what stops a mis-wired or swapped feed from
    # advertising another lane's build to this install.
    if manifest.get("schema") != _CLI_MANIFEST_SCHEMA or manifest.get("channel") != channel:
        logger.warning("Release feed %s is not a %s for %s", url, _CLI_MANIFEST_SCHEMA, channel)
        return None, ERR_FEED_MALFORMED
    remote_version = manifest.get("version")
    if not isinstance(remote_version, str) or not _VERSION_RE.match(remote_version):
        logger.warning("Release feed %s carries no usable version", url)
        return None, ERR_FEED_MALFORMED
    return manifest, ""


async def _verified_feed_floor(manifest: dict[str, object], url: str, channel: str) -> str:
    """The forced-update floor *manifest* carries, or ``""`` when it has none to honor.

    Unlike every other field this one COERCES the UI (a non-dismissible prompt),
    so it is honored only when the manifest's RSA signature verifies against the
    same offline key cli.sh pins — a tampered feed must not be able to hold the
    dashboard hostage while the signed installer (correctly) refuses the tampered
    bytes. Malformed, inconsistent, or UNVERIFIED values are DROPPED, never
    fatal: every failure degrades to the ordinary dismissible prompt.
    """
    floor = manifest.get("min_version")
    if floor is None:
        return ""
    if not isinstance(floor, str) or not _MIN_VERSION_RE.match(floor):
        logger.warning("Release feed %s carries an unusable min_version", url)
        return ""
    if _is_newer(floor, _display_version(str(manifest["version"]), channel)) is True:
        # A floor above the very version the feed offers demands an update
        # the feed cannot satisfy — inconsistent, so ignore it. The offered
        # version is folded per channel first: a promoted stable build's
        # manifest says ``0.3.0rc13`` while meaning the ``0.3.0`` release.
        logger.warning("Release feed %s min_version %s exceeds its version", url, floor)
        return ""
    # Offloaded — verification shells out to openssl.
    if not await asyncio.to_thread(feed_trust.verify_manifest_signature, manifest):
        logger.warning(
            "Release feed %s carries min_version %s but its signature does "
            "not verify — ignoring the forced-update floor",
            url,
            floor,
        )
        return ""
    # The enforcement surface is the dashboard modal, which a headless
    # install never opens — leave evidence in the log so an operator
    # tailing a below-floor gateway learns the update is mandatory.
    if _is_newer(floor, _display_version(_local_version, channel)) is True:
        logger.warning(
            "This install (%s) is below the release feed's minimum "
            "supported version %s — the update is mandatory",
            _local_version,
            floor,
        )
    return floor


async def _floor_above_this_install(manifest: dict[str, object], url: str, channel: str) -> str:
    """*manifest*'s verified floor when this install is below it, else ``""``.

    For an install whose check defers (a desktop bundle, a container): its cache
    entry names no channel, so the floor is compared here, with the running
    version folded for *channel*, and kept only when it binds. A promoted
    stable build's ``0.3.0rc13`` stamp is then never held below ``0.3.0``.
    """
    floor = await _verified_feed_floor(manifest, url, channel)
    if floor and _is_newer(floor, _display_version(_local_version, channel)) is True:
        return floor
    return ""


async def _build_lane_manifest(channel: str) -> tuple[str, str, dict[str, object]] | None:
    """The lane a build stamped for *channel* belongs to, and that lane's CLI manifest.

    ``(lane, url, manifest)``, for an install with no channel file to read: a
    container, a desktop bundle. Promotion republishes an insider candidate's
    bytes as stable, so a stable build can still run an rc stamp, and stable
    never moves back past a release it shipped. So an rc build whose release is
    NOT ahead of stable's is treated as stable, now and after stable advances;
    only a candidate for a release stable has not reached reads insider.
    ``None`` on a failed or unordered read.
    """
    feed_base, _artifact_base = _cdn_bases()
    if channel == "insider":
        stable_url = f"{feed_base}/feed/stable/latest-cli.json"
        stable, _error = await _read_feed_manifest(stable_url, "stable")
        if stable is None:
            return None
        ahead = _is_newer(base_version(_local_version), base_version(str(stable["version"])))
        if ahead is None:
            return None
        if not ahead:
            return "stable", stable_url, stable
    url = f"{feed_base}/feed/{channel}/latest-cli.json"
    manifest, _error = await _read_feed_manifest(url, channel)
    return None if manifest is None else (channel, url, manifest)


async def _desktop_floor_fields(offered: str | None = None) -> dict[str, str]:
    """``feed_min_version`` for a desktop install below its lane's floor, or ``{}``.

    The CLI manifest is the one signed place a release declares its floor, and
    the bundled gateway is built from that same release, so the floor is read
    from the lane the running build was cut from: ``lts`` for an LTS build,
    else the one its version stamp names. Nothing else is: the version
    on offer and its bytes stay the desktop app's own feed's. That feed is
    published apart from the CLI's, so when this gateway knows what it offers
    (*offered*), an offer still below the floor drops the floor: it would
    demand an update the offer cannot be. Every failure returns ``{}``: an
    unread floor forces nothing.
    """
    try:
        from kiro_crew.edition import is_lts

        channel = "lts" if is_lts() else release_channel.channel(_local_version)
        lane = await _build_lane_manifest(channel)
        if lane is None:
            return {}
        channel, url, manifest = lane
        floor = await _floor_above_this_install(manifest, url, channel)
    except Exception:
        logger.debug("Forced-update floor read failed", exc_info=True)
        return {}
    if not floor:
        return {}
    if offered is not None and _is_newer(floor, _display_version(offered, channel)) is True:
        logger.warning(
            "Desktop feed offers %s, below the release feed's minimum supported "
            "version %s — ignoring the forced-update floor",
            offered,
            floor,
        )
        return {}
    return {"feed_min_version": floor}


async def _container_image_fields(channel: str) -> dict[str, str]:
    """The newer release a container can pull, as panel fields, or ``{}``.

    Availability only: a container is replaced by pulling a newer image, so
    nothing here offers to apply anything. The release feed is the only version
    source; the version is named only when its image answers 200 on GHCR, since
    the feed lists a release before its image is published. Every failure
    returns ``{}``, which leaves the panel on its existing deferral line. A
    failed or unordered lane read names nothing, never a newer RC.

    The feed's forced-update floor rides along (``feed_min_version``) when this
    container is below it. Only beside a pullable image: a floor with nothing
    to pull would demand an update nobody can take.
    """
    lane = await _build_lane_manifest(channel)
    if lane is None:
        return {}
    channel, url, manifest = lane
    remote_version = str(manifest["version"])
    if _is_newer(remote_version, _local_version) is not True:
        return {}
    ref = _update_image.image_ref(_display_version(remote_version, channel))
    if ref is None or not await _update_image.image_is_pullable(ref):
        return {}
    fields = {
        "image_available_version": ref[1:],
        "image_release_notes_url": _update_image.release_notes_url(ref),
        "image_pull_command": _update_image.pull_command(ref),
    }
    floor = await _floor_above_this_install(manifest, url, channel)
    if floor:
        fields["feed_min_version"] = floor
    return fields


def _already_noted(version: str) -> bool:
    note = update_restart_ready.current()
    return (
        note is not None
        and note.reason == update_restart_ready.REASON_STAGED
        and note.version == version
    )


def unnoted_offer() -> str:
    """The offered version :func:`note_installed_beside` should look for, or ``""``.

    ``""`` while no newer version is on offer or the note already names it. No
    I/O, so a status frame may ask it on the loop before it hops to the thread.
    """
    if _update_info.get("update_available") is not True:
        return ""
    version = str(_update_info.get("latest_version") or "")
    if not version or _already_noted(version):
        return ""
    return version


#: The dist-info stems a managed tree's Kiro Crew can carry: ``kirocrew`` on every
#: channel but LTS, which ships as its own distribution ``kirocrew-lts``
#: (``build-wheel.yml``), whose dist-info is ``kirocrew_lts-<version>``.
_DIST_INFO_STEMS = ("kirocrew", "kirocrew_lts")
#: How much of a METADATA file is read: its header block, where ``Version:`` sits
#: right after ``Metadata-Version`` and ``Name``.
_METADATA_HEAD_BYTES = 4096


def _restart_tree_version() -> str:
    """The ``kirocrew`` version installed in the tree a restart would exec, or ``""``.

    Read from that tree's one ``kirocrew-*.dist-info/METADATA`` (a glob and one
    small file), not by importing anything from it. Covers both trees a managed
    venv restarts into: a versioned ``crew-venv-<version>`` that ``kirocrew
    update`` built, and the fixed ``crew-venv`` the install script rebuilds in
    place. A tree outside the managed layout (a pipx venv, or any install that
    restarts ``sys.executable``) reads as ``""``: its writers do not hold the
    layout's update lock, so :func:`_restart_tree_holds_settled` could not tell
    a finished install from one that may still roll back. The LTS edition's
    distribution name is read too (:data:`_DIST_INFO_STEMS`).
    """
    import os
    from pathlib import Path

    from kiro_crew.platform import wheel_engine

    tree = Path(os.path.realpath(Path(wheel_engine.respawn_executable()).parent.parent))
    if not wheel_engine.managed_venv_layout().is_managed_tree(tree):
        # A pipx venv or any other tree outside the managed layout: its writers
        # do not hold the layout's update lock, so a read there settles nothing.
        return ""
    site = "lib/python3*/site-packages"
    for dist in _DIST_INFO_STEMS:
        for metadata in sorted(tree.glob(f"{site}/{dist}-*.dist-info/METADATA")):
            # The header block (``Version:`` is in its first lines) and no more:
            # a bounded read of a file the install wrote, never the whole body.
            with open(metadata, encoding="utf-8", errors="replace") as fh:
                head = fh.read(_METADATA_HEAD_BYTES)
            for line in head.split("\n\n", 1)[0].splitlines():
                if line.startswith("Version:"):
                    return line.split(":", 1)[1].strip()
    return ""


def _restart_tree_holds_settled(version: str) -> bool:
    """Read the restart tree again under the layout's update lock, taken without waiting.

    The install script rebuilds the fixed ``crew-venv`` in place, and an
    interrupted run restores the previous tree from its EXIT rollback, so a
    tree that already reads as *version* may still be undone. Every writer of
    the layout (that script, and the engine in any process) holds the update
    lock until its tree is committed, so a busy lock means "not settled yet":
    ``False``, and a later frame asks again. Taken only once the unlocked read
    already matched, so a status frame does not contend for the lock while
    nothing new is installed.
    """
    from kiro_crew.platform import wheel_engine

    try:
        fd = wheel_engine.hold_update_lock()
    except wheel_engine.WheelUpdateError:
        # Busy (another writer holds it) or no lock at all: nothing settled to report.
        return False
    try:
        return _restart_tree_version() == version
    finally:
        wheel_engine.release_update_lock(fd)


def note_installed_beside(version: str) -> None:
    """Record an offered *version* that another process already installed.

    ``kirocrew update`` run in a terminal, a re-run of the install script, or a
    second gateway on the same install installs the version beside this one
    without this process taking part, so nothing here marks it "update ready,
    restart to use it" and the dashboard keeps offering an update that only a
    restart is missing. When the tree a restart now would exec holds exactly
    *version* (:func:`_restart_tree_version`), still does once no writer holds
    the layout's update lock (:func:`_restart_tree_holds_settled`), and no live
    target sends the next start elsewhere, record it as the in-process apply does. Called by the
    update check and by every status frame
    (``status_counts.cached_status_snapshot``), so an open tab learns it within
    one frame. A note already naming *version* is left alone, so a policy
    floor's ``mandatory`` flag survives.

    Blocking (it resolves the link on disk): call it off the event loop.
    """
    # In-function: the update check runs on every layout, and this resolves the
    # managed-venv layout only when a newer version is on offer.
    from kiro_crew.service import live_target

    if _already_noted(version):
        return
    try:
        if live_target.read_target() is not None or _restart_tree_version() != version:
            return
        if not _restart_tree_holds_settled(version):
            return
    except Exception:  # noqa: BLE001 -- an unreadable layout only means nothing to report
        logger.debug(
            "Could not tell whether v%s is installed beside this one", version, exc_info=True
        )
        return
    update_restart_ready.mark(update_restart_ready.REASON_STAGED, version=version)


async def _check_desktop_feed(capability: UpdateCapability) -> None:
    """Compare a headless Windows desktop install against the app's own release feed.

    The feed (``feed/<channel>/latest.yml``) is the one the desktop app's updater
    reads, and it is validated here exactly as the apply validates it, so the
    version offered is the version an Update can install. The offer is display
    metadata until a person arms it; the installer is checked against the feed's
    sha512 and the pinned signer before anything runs
    (:mod:`kiro_crew.platform.desktop_installer_update`).
    """
    from kiro_crew.platform import desktop_installer_update as desktop

    channel = await asyncio.to_thread(desktop.desktop_channel, _local_version)
    base: dict[str, object] = {
        **_capability_fields(capability),
        "channel": channel or "",
        "can_arm": False,
    }
    refusal = await asyncio.to_thread(desktop.source_refusal)
    if channel is None or refusal:
        if refusal:
            logger.warning("Desktop update check refused: %s", refusal)
        _set_update_info(**base, check_status=CHECK_FAILED, error_code=ERR_FEED_UNREACHABLE)
        return
    try:
        release = await desktop.fetch_feed(channel)
    except desktop.DesktopUpdateError as exc:
        logger.warning("Desktop release feed unusable: %s", exc)
        code = (
            ERR_FEED_UNREACHABLE if exc.code == desktop.ERR_FEED_UNREACHABLE else ERR_FEED_MALFORMED
        )
        _set_update_info(**base, check_status=CHECK_FAILED, error_code=code)
        return
    available = desktop.is_newer(release.version, _local_version)
    if available is None:
        _set_update_info(
            **base,
            latest_version=release.version,
            check_status=CHECK_FAILED,
            error_code=ERR_VERSION_UNPARSEABLE,
        )
        return
    _set_update_info(
        **base,
        update_available=available,
        latest_version=release.version,
        version_newer=available,
        check_status=CHECK_SUCCEEDED,
        **await _desktop_floor_fields(release.version),
    )


async def _check_release_feed(capability: UpdateCapability) -> None:
    """Compare a feed-checkable install against the release channel it came from.

    Reached for every shape whose bytes this gateway could in principle replace
    but whose ``managed_by`` is not ``git`` — the ``cli.sh`` managed venv, and an
    unstamped pre-``_build_info`` wheel that reports the ``source`` default.
    Matching by exclusion rather than an ``== "wheel"`` allowlist is deliberate:
    an allowlist would skip every already-released CLI install.

    **Security posture — the manifest is UNTRUSTED display metadata, with one
    verified exception.** This function does not verify the manifest's RSA
    signature for the ordinary update verdict: that check lives in ``cli.sh``,
    which pins the key offline and is the only thing that installs bytes. So
    nothing actionable is taken from the payload — ``wheel_url``, ``sha256``
    and ``signature`` are read by nobody here, and the recommended command is
    composed locally from the already-validated channel name. A tampered feed
    can therefore nag the user or hide an update; it cannot redirect an
    install. The exception is the optional ``min_version`` floor: it coerces
    the UI (a non-dismissible prompt), so it is honored only after
    ``platform/feed_trust.py`` verifies the signature against the same pinned
    key — and every verification failure degrades to the ordinary dismissible
    prompt, never toward coercion.
    """
    channel = _release_channel()
    feed_base, _artifact_base = _cdn_bases()
    # `for_channel` keeps the pair honest: the channel reported here and the command
    # offered alongside it are read at different moments, and a switch landing in
    # between would otherwise publish one lane's name next to a command that moves
    # the install to the other.
    #
    # `can_arm` is probed here, with the verdict, rather than derived by the SPA:
    # `managed_by == "kirocrew"` also covers bare source installs the arm
    # endpoint refuses, so shipping the wider signal would render a dead button.
    # Offloaded — the probe resolves venv paths on disk.
    can_arm = await _can_arm_this_install()
    base: dict[str, object] = {
        **_capability_fields(capability.for_channel(channel)),
        "channel": channel,
        "can_arm": can_arm,
    }
    url = f"{feed_base}/feed/{channel}/latest-cli.json"
    manifest, error_code = await _read_feed_manifest(url, channel)
    if manifest is None:
        _set_update_info(**base, check_status=CHECK_FAILED, error_code=error_code)
        return
    remote_version = str(manifest["version"])

    available = _is_newer(remote_version, _local_version)
    if available is None:
        logger.warning(
            "Cannot compare local version %s against feed version %s",
            _local_version,
            remote_version,
        )
        _set_update_info(
            **base,
            latest_version=remote_version,
            check_status=CHECK_FAILED,
            error_code=ERR_VERSION_UNPARSEABLE,
        )
        return

    if available is True:
        # Before the verdict lands, so the frame that offers the update already
        # says it is installed when another process installed it.
        await asyncio.to_thread(note_installed_beside, remote_version)

    extra: dict[str, object] = {}
    pub_date = manifest.get("pub_date")
    if isinstance(pub_date, str) and _PUB_DATE_RE.match(pub_date):
        extra["latest_pub_date"] = pub_date
    floor = await _verified_feed_floor(manifest, url, channel)
    if floor:
        extra["feed_min_version"] = floor
    extra["upcoming"] = await _upcoming_for_feed(
        f"{feed_base}/feed/{channel}/announce.json",
        channel=channel,
        available=available,
    )
    # No ``changes``: the manifest carries no changelog, and the CHANGELOG.md
    # bundled into the wheel describes the version already INSTALLED, not the new
    # one. The dashboard's "view full changelog" disclosure covers the gap
    # rather than this function inventing a diff it cannot see.
    _set_update_info(
        **base,
        update_available=available,
        latest_version=remote_version,
        # For a feed-checkable install the verdict IS the version comparison, so
        # the two agree by construction. Reported anyway so the field means the
        # same thing on every layout and no consumer has to special-case one.
        version_newer=available,
        # The other direction of the same comparison, and the only place it can
        # honestly be computed: the running build is ahead of everything this
        # lane publishes, so the lane never shipped it. Written from the same
        # response as the verdict so a consumer can never pair one channel's
        # move state with another channel's version.
        #
        # Compared by RELEASE: a distribution build stamp (``0.6.0.12``, see
        # ``kiro_crew/__init__``) is a build OF ``0.6.0``, which the lane did
        # ship. Comparing the raw stamp would read every stamped build as
        # permanently ahead of its own lane and pin a standing "re-run the
        # installer" affordance on the About panel, pointing at the bare wheel
        # that would un-stamp it. The ``available`` verdict above needs no fold:
        # ``0.6.0`` is not newer than ``0.6.0.12`` either way.
        channel_move_pending=_is_newer(release_of_build(_local_version), remote_version) is True,
        check_status=CHECK_SUCCEEDED,
        **extra,
    )
