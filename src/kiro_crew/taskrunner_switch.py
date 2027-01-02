"""Whether Task Runner may start a new run: the ``taskrunner.enabled`` switch.

The setting defaults off, so a new install shows no Task Runner. An install an
earlier build used keeps the state it had: the gateway's start stores it once in
``config.json`` (:func:`settle_task_runner_default`), off the event loop once the
dashboard socket is bound, so the start never waits on it.

An install that still holds a ``projects`` app record (the built-in app Task Runner
was) has that record's off state carried into the setting once by the dashboard's
boot cleanup (:mod:`kiro_crew.apps.builtin_fold`) before the record is retired. Until
then the record itself is read too, while no config file holds the setting: a
gateway started without the dashboard never runs that cleanup, and a cleanup whose
write failed keeps the record, so an off record still refuses the start until the
setting is written.

The operator's ``apps`` governance allowlist decides it under the name ``projects``,
so a policy that does not list ``projects`` keeps Task Runner off whatever the local
setting says.

Only new starts read it: a run already going keeps going, and its page stays open.
"""

from __future__ import annotations

import json
import logging
import time

#: The built-in app Task Runner was, and the name the ``apps`` allowlist knows it by.
TASK_RUNNER_FORMER_APP = "projects"

#: The answer every start path gives while the setting is off.
TASK_RUNNER_OFF_MESSAGE = (
    "Task Runner is turned off. Turn it on in Settings > Display > Sidebar to start tasks."
)


def task_runner_off() -> str | None:
    """Why a new Task Runner start is refused, or ``None`` when it may go ahead.

    Blocking (it reads the config files and the governance policy), so an async
    caller runs it in a worker thread.
    """
    # Call-time imports: the config loader and the activation gate are heavy, and
    # every caller already runs this off the event loop.
    from kiro_crew.apps.manager import _app_activation_denied, _read_installed
    from kiro_crew.config.loader import KiroCrewConfig

    if not KiroCrewConfig.load().taskrunner.enabled:
        return TASK_RUNNER_OFF_MESSAGE
    # The old record speaks only while no config file holds the setting itself, the
    # rule the carry follows too: a written key is a choice and wins. And only the
    # built-in's own record: an app a user installed under the same name is not it.
    if not _switch_written():
        record = _read_installed(TASK_RUNNER_FORMER_APP)
        if record is not None and record.origin == "builtin" and not record.enabled:
            return TASK_RUNNER_OFF_MESSAGE
    denied = _app_activation_denied(TASK_RUNNER_FORMER_APP)
    return f"Task Runner is turned off by policy: {denied}" if denied else None


def _switch_written() -> bool:
    """Whether ``config.json`` or ``config.local.json`` holds ``taskrunner.enabled`` itself.

    Read as the load reads them (:func:`read_endorsed_config_text`), so a key the
    gateway has not endorsed yet counts no more here than in the loaded setting.
    """
    from kiro_crew.config.loader import (
        config_local_path,
        config_path,
        read_endorsed_config_text,
    )

    for path in (config_path(), config_local_path()):
        try:
            data = json.loads(read_endorsed_config_text(path))
        except (OSError, ValueError):
            continue
        section = data.get("taskrunner") if isinstance(data, dict) else None
        if isinstance(section, dict) and "enabled" in section:
            return True
    return False


#: The marker is one small object; a larger file is not one a build wrote.
_MARKER_MAX_BYTES = 4096


def _upgraded() -> bool | None:
    """Whether an earlier build used this home, or ``None`` when the marker can't tell.

    shortcut: a home no 0.7+ build ever loaded cleanly reads as new; drop this whole
    upgrade path once no build before this change is in use.
    """
    from kiro_crew.bounded_read import bounded_read_regular_file
    from kiro_crew.config.loader import config_dir
    from kiro_crew.config.migration import CONNECTIONS_UI_MIGRATION_MARKER, NEW_HOME_MARKER_FIELD

    marker = config_dir() / CONNECTIONS_UI_MIGRATION_MARKER
    try:
        # Only a regular file is opened, non-blocking, and only its first bytes read.
        raw = bounded_read_regular_file(str(marker), _MARKER_MAX_BYTES + 1)
    except FileNotFoundError:
        return False
    except OSError:
        return None
    if len(raw) > _MARKER_MAX_BYTES:
        return None
    try:
        data = json.loads(raw)
    except ValueError:
        return None
    return NEW_HOME_MARKER_FIELD not in data if isinstance(data, dict) else None


def _kept_state() -> bool:
    """An upgraded install's state: its built-in ``projects`` record's, else on."""
    from kiro_crew.apps.manager import _read_installed

    try:
        record = _read_installed(TASK_RUNNER_FORMER_APP, check_consent=False)
    except (OSError, ValueError):
        return True
    if record is None or record.origin != "builtin":
        return True
    return bool(record.enabled)


def settle_task_runner_default() -> None:
    """Store ``taskrunner.enabled`` once, at the gateway's start, when ``config.json`` has no bool.

    An upgraded install gets the state it had (those builds shipped it on, and read
    any value but a literal ``false`` as on); a new one gets ``false``. The gateway runs it
    once per start, off the loop right after ``KIROCREW_READY``, so the answer is in
    the sealed file before an agent is likely to run. The gateway's first load writes
    the marker only on a home that has none, so an earlier build's is unchanged. The
    meta stamp is left as it is: pending migrations still read the old version. Only the gateway calls it: no config load
    and no CLI command writes this.
    A lock another writer holds is tried again a bounded number of times, each try
    single-shot, so a holder that never lets go cannot park the worker; past that
    the next start settles it. Blocking file IO, run off the event loop.
    """
    from kiro_crew.config.loader import ConfigReadError, config_path, update_config_locked

    if not config_path().is_file():
        return  # the start creates a default config, which holds ``false``

    def _mutate(data: dict) -> dict | None:
        # A ``null`` section reads as every default, as those builds read it.
        section = data.get("taskrunner")
        section = {} if section is None else section
        if not isinstance(section, dict):
            return None  # a malformed section is the owner's to fix, never replaced
        if isinstance(section.get("enabled"), bool):
            return None
        upgraded = _upgraded()
        if upgraded is None:
            return None
        if upgraded:
            state = True if "enabled" in section else _kept_state()
        else:
            state = False
        data["taskrunner"] = {**section, "enabled": state}
        return data

    for attempt in range(_LOCK_TRIES):
        try:
            update_config_locked(mutate=_mutate, wait_for_lock=False, stamp_meta=False)
            return
        except OSError as exc:  # a contended lock, most likely: try again shortly
            if attempt + 1 == _LOCK_TRIES:
                _log_unsettled(exc)
                return
            _sleep(_LOCK_RETRY_SECONDS)
        except (ValueError, ConfigReadError) as exc:
            _log_unsettled(exc)  # an unreadable file is left untouched; the load reports it
            return


#: How often and how far apart a contended config lock is tried (about 5 s in all).
_LOCK_TRIES = 10
_LOCK_RETRY_SECONDS = 0.5
#: This module's own sleep, so a test can skip the retry wait without the shared clock.
_sleep = time.sleep


def _log_unsettled(exc: Exception) -> None:
    logging.getLogger(__name__).warning("Could not store the Task Runner switch: %s", exc)
