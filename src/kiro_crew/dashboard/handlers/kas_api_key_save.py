"""Save a ``KIRO_API_KEY`` from a terminal, by the rules of ``POST /api/kas-login/api-key``.

``kirocrew kas login --api-key-stdin`` and ``--api-key-sealed`` (``cli_kas_api_key.py``)
run outside the gateway, so they cannot hold its in-process config lock or update its
environment. Every rule comes from :mod:`kiro_crew.dashboard.handlers.kas_api_key`, so the
terminal and the Settings form refuse the same keys and write the same settings: the key
in the data home's ``.env`` (0600, under the cross-process ``.env`` lock), and
``agent.kas_bundle``, ``agent.acp_backend`` and ``agent.kas_api_key_sign_in`` in
``config.json`` (under its own file lock), the config first and put back when the
``.env`` write fails. The whole save holds the key-save lock the Settings routes take too
(``key_save_txn``), so a save here and one there never interleave.

A gateway running on this host picks both up without a restart: its watcher reloads the
config, and every new engine spawn reads ``.env`` again
(``config.loader.inject_kiro_cli_api_key``).

The key is never printed, logged or put into an exception text here.
"""

from __future__ import annotations

import logging
from typing import NamedTuple

from kiro_crew.dashboard.handlers import key_save_txn

logger = logging.getLogger(__name__)


class SaveResult(NamedTuple):
    """The outcome of one save: ``code`` is ``""`` on success."""

    code: str = ""
    message: str = ""

    @property
    def ok(self) -> bool:
        return not self.code


def save_key(key: str) -> SaveResult:
    """Save *key* as this host's ``KIRO_API_KEY`` and turn the key sign-in on. Blocking.

    Refuses, with nothing written: ``invalid_key`` (``kas_api_key.key_problem``),
    ``locked`` / ``local_override``, ``key_from_environment`` and ``host_unsupported``.
    A failed write is ``config_write_failed`` or ``env_write_failed``, and ``busy`` is a
    key-save lock another save held too long (``key_save_txn``).
    """
    from kiro_crew.dashboard.handlers import kas_api_key as rules

    key = key.strip()
    problem = rules.key_problem(key)
    if problem:
        return SaveResult("invalid_key", problem)
    try:
        with key_save_txn.held():
            return _save_held(key)
    except key_save_txn.LockUnavailable:
        logger.warning("could not take the key-save lock")
        return SaveResult("busy", "Another sign-in save is running. Try again.")


def _save_held(key: str) -> SaveResult:
    """:func:`save_key` under the key-save lock: every read, both writes, the rollback."""
    from kiro_crew.config.loader import CRED_KIRO_API_KEY
    from kiro_crew.dashboard.handlers import kas_api_key as rules

    values = rules.sign_in_values()
    # Only the settings this save writes: a pinned one it leaves alone refuses nothing.
    reason = rules.settings_refusal_reason(tuple(values))
    if reason is not None:
        return SaveResult(*reason)
    if rules._launch_owns_key():
        return SaveResult("key_from_environment", rules.KEY_FROM_ENVIRONMENT_TEXT)
    if rules.host_unsupported():
        return SaveResult("host_unsupported", rules.HOST_UNSUPPORTED_TEXT)
    env: dict[str, str | None] = {CRED_KIRO_API_KEY: key}
    try:
        key_save_txn.begin("agent", values, env)
        before = rules._write_agent_settings(values)
    except Exception as exc:  # noqa: BLE001 - any failed write is the same answer
        logger.warning("could not save the sign-in settings (%s)", type(exc).__name__)
        return SaveResult("config_write_failed", "Could not save the settings.")
    try:
        from kiro_crew.dashboard.handlers.messaging import _write_env_updates

        _write_env_updates(env)
    except Exception as exc:  # noqa: BLE001 - the config is put back below
        logger.warning("could not write the .env file (%s)", type(exc).__name__)
        try:
            rules._restore_agent_settings(before)
            key_save_txn.end()
        except Exception as undo:  # noqa: BLE001 - the original failure is what is reported
            logger.warning("could not put the settings back (%s)", type(undo).__name__)
        return SaveResult("env_write_failed", "Could not save the key.")
    key_save_txn.end()
    return SaveResult()
