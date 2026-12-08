"""Named Kiro sign-ins on the KAS route: the one reader and writer of ``agent.kas_accounts``.

``system`` is today's vault at ``<data_home>/kas`` and always exists. A named account
exists while it has a label in ``agent.kas_accounts.labels`` and keeps its own vault at
``<data_home>/kas/accounts/<id>`` (:class:`kiro_crew.auth.store.TokenStore` with
``account=``). Nothing here binds a session: every chat still runs on ``system``.

Owner-only. The CLI (``kirocrew kas login --account``, ``kirocrew kas accounts``) runs
on the host, outside the agent sandbox; the dashboard sign-in routes take no account
and act on ``system`` only. Every message here is a category or an id, never a token,
an e-mail or a label read back into a log.

Design: ``docs/system-specs/modules/kas-auth.md`` (Named sign-ins).
"""

from __future__ import annotations

import logging
import os
import shutil
from collections.abc import Callable
from typing import TYPE_CHECKING

from kiro_crew.config.kas_accounts_field import (
    MAX_NAMED_ACCOUNTS,
    SYSTEM_ACCOUNT,
    coerce_kas_accounts,
    coerce_label,
    is_account_id,
)
from kiro_crew.config.paths import data_home

if TYPE_CHECKING:
    from kiro_crew.auth.store import TokenStore

logger = logging.getLogger(__name__)

#: Where the labels live in ``config.json``: ``agent`` -> this key -> ``labels``.
_CONFIG_KEY = "kas_accounts"

_Mutate = Callable[[dict], "dict | None"]


class AccountsUnreadable(Exception):
    """The config could not be read, so which accounts exist is unknown."""


class AccountsNotSaved(Exception):
    """The config could not be written, so the accounts are as they were."""


def labels() -> dict[str, str]:
    """``{id: label}`` of every named account, read fresh from the config.

    Raises :class:`AccountsUnreadable` when the config cannot be read, or was read
    only as defaults (``config.json`` or ``config.local.json`` present but unparseable).
    Imports no auth code. Blocking.
    """
    from kiro_crew.config.loader import KiroCrewConfig

    try:
        cfg = KiroCrewConfig.load()
    except Exception as exc:  # noqa: BLE001 - every failure is the same refusal
        raise AccountsUnreadable(type(exc).__name__) from exc
    if getattr(cfg, "_base_unreadable", False) or getattr(cfg, "_overlay_unreadable", False):
        raise AccountsUnreadable("the config is present but unparseable")
    if "agent" in getattr(cfg, "degraded_sections", ()):
        raise AccountsUnreadable("the config's agent section could not be read")
    agent = cfg.agent
    return dict(coerce_kas_accounts(getattr(agent, _CONFIG_KEY, None)).get("labels", {}))


def exists(account: str) -> bool:
    """Whether *account* is ``system`` or a named account with a label. Never raises.

    A config that cannot be read answers False for a named id: the callers ask before
    a sign-in is started or saved, and "cannot tell" must refuse.
    """
    if account == SYSTEM_ACCOUNT:
        return True
    if not is_account_id(account):
        return False
    try:
        return account in labels()
    except AccountsUnreadable:
        return False


def store(account: str) -> TokenStore:
    """The token store of *account* under this data home (``ValueError`` for a bad id)."""
    from kiro_crew.auth.store import TokenStore

    return TokenStore(data_home(), account=account)


def not_offered_reason() -> str:
    """Why named accounts are not offered on this host, or ``""`` when they are.

    Machine mode (which a managed box runs in), a workload-identity host, a pod
    borrowing its host's sign-in and the LTS build each have one identity by design
    (RFC section 1). A gateway that only provisions managed boxes
    (``managed_env.settings.lane_enabled``) is not refused: that switch is not a
    marker of a managed box. A remote crew box has no marker a gateway can read: its
    sign-in scripts drive ``kirocrew kas login`` with no account (``cloud/login.py``),
    so that path stays on ``system``, and a named sign-in typed directly on a remote
    box is not detected in v1. Blocking; never raises: a detector that fails refuses.
    """
    checks = (
        ("machine mode", _machine_mode),
        ("a workload-identity host", _workload_identity),
        ("a pod that borrows its host's sign-in", _pod_host),
        ("the LTS build", _lts),
    )
    for reason, check in checks:
        try:
            if check():
                return reason
        except Exception:  # noqa: BLE001 - a detector that fails refuses
            logger.debug("named-account host check failed: %s", reason, exc_info=True)
            return reason
    return ""


def _machine_mode() -> bool:
    from kiro_crew.agent_sdk.kas_machine import configured_machine_auth

    return configured_machine_auth() is not None


def _workload_identity() -> bool:
    from kiro_crew import workload_identity

    return workload_identity.active()


def _pod_host() -> bool:
    from kiro_crew import pod_host_sign_in

    return pod_host_sign_in.active()


def _lts() -> bool:
    from kiro_crew import edition

    return edition.is_lts()


def edition_start_url(start_url: str) -> bool:
    """Whether *start_url* has an edition sign-in profile: no named account signs in there.

    Compared in the canonical form the sign-in itself runs on (``https://`` added,
    ``/start`` added, the ``#/`` fragment dropped), so a URL typed another way cannot
    get past it. A URL that has no canonical form is not an edition's: the sign-in
    refuses it on its own.
    """
    from kiro_crew.auth.login.endpoints import idc_profile
    from kiro_crew.auth.service import InvalidStartUrlError, _canonical_start_url

    try:
        canonical = _canonical_start_url(start_url)
    except InvalidStartUrlError:
        return False
    return bool(canonical) and idc_profile(canonical) is not None


def set_label(account: str, label: str) -> None:
    """Add *account* with *label*, or relabel it.

    ``ValueError`` for a bad id or label, or a new id past
    :data:`MAX_NAMED_ACCOUNTS` (counted over the merged config, ``config.local.json``
    included, so an add never pushes a listed account out);
    :class:`AccountsUnreadable` when the config cannot be read and
    :class:`AccountsNotSaved` when it cannot be written.
    """
    if not is_account_id(account):
        raise ValueError(f"invalid Kiro account id: {account!r}")
    clean = coerce_label(label)
    if not clean:
        raise ValueError("a label is 1-64 printable characters")
    effective = labels()
    if account not in effective and len(effective) >= MAX_NAMED_ACCOUNTS:
        raise ValueError(f"at most {MAX_NAMED_ACCOUNTS} named Kiro accounts")

    def _mutate(doc: dict) -> dict:
        section = _accounts_section(doc)
        # Counted again under the config lock, over this file and the merged config
        # (``config.local.json`` included), so two adds racing at the cap cannot
        # both land and push a listed account out.
        current = set(coerce_kas_accounts(section).get("labels", {})) | set(labels())
        if account not in current and len(current) >= MAX_NAMED_ACCOUNTS:
            raise ValueError(f"at most {MAX_NAMED_ACCOUNTS} named Kiro accounts")
        section.setdefault("labels", {})[account] = clean
        return doc

    _update_config(_mutate)


def remove(account: str) -> bool:
    """Remove a named account: its stored sign-in, its vault and its label.

    Runs under the account's sign-out lock, the lock a sign-in holds from its
    compare to its save. Every slot is deleted and the sign-out generation bumped, so
    a sign-in pending in any process refuses to save
    (``KasLoginService``'s generation check); the ``.vault`` directory goes; then the
    label, which a sign-in save rechecks under the same lock
    (``KasLoginService(still_exists=...)``), so a sign-in begun after this cannot
    bring the account back. The label goes last: a removal that stops part-way leaves
    a listed account with no sign-in, never an unlisted vault a later add would
    revive. The ``signed-out`` marker stays beside the deleted vault, so a pending
    sign-in for a re-added id still refuses. An id with no label and no directory
    is left alone: nothing is created for it. Returns whether the id had a label.
    Raises ``ValueError`` for a bad id, :class:`TokenStoreError` when the vault cannot
    be emptied, :class:`AccountsUnreadable` when the config cannot be read and
    :class:`AccountsNotSaved` when the label cannot be dropped.
    """
    from kiro_crew.auth.store import KNOWN_IDENTITIES, TokenStoreError

    if not is_account_id(account):
        raise ValueError(f"invalid Kiro account id: {account!r}")
    had = account in labels()
    target = store(account)
    if not had and not os.path.lexists(target.vault_dir().parent):
        return False

    def _remove_locked() -> None:
        for identity in KNOWN_IDENTITIES:
            target.delete(identity)
        target.bump_signout_generation()
        vault_dir = target.vault_dir()
        try:
            shutil.rmtree(vault_dir)
        except FileNotFoundError:
            pass
        except OSError as err:
            raise TokenStoreError(f"could not remove the vault of account {account}") from err
        _update_config(_drop_label(account))

    target.with_signout_lock(_remove_locked)
    if account in labels():
        # Still listed: the label is in a file this command does not write.
        raise AccountsUnreadable(
            f"account {account} is still labelled in config.local.json; remove it there"
        )
    return had


def _drop_label(account: str) -> _Mutate:
    def _mutate(doc: dict) -> dict | None:
        agent = doc.get("agent")
        section = agent.get(_CONFIG_KEY) if isinstance(agent, dict) else None
        found = section.get("labels") if isinstance(section, dict) else None
        if not isinstance(found, dict) or account not in found:
            return None
        del found[account]
        return doc

    return _mutate


def _accounts_section(doc: dict) -> dict:
    agent = doc.get("agent")
    if not isinstance(agent, dict):
        agent = doc["agent"] = {}
    section = agent.get(_CONFIG_KEY)
    if not isinstance(section, dict):
        section = agent[_CONFIG_KEY] = {}
    if not isinstance(section.get("labels"), dict):
        section["labels"] = {}
    return section


def _update_config(mutate: _Mutate) -> None:
    """Apply *mutate* to ``config.json``; :class:`AccountsNotSaved` when it cannot be written."""
    from kiro_crew.config.loader_document import ConfigWriteRefused, update_config_locked

    try:
        update_config_locked(mutate=mutate)
    except ConfigWriteRefused as exc:
        raise AccountsNotSaved(str(exc)) from exc
    except ValueError:
        raise
    except Exception as exc:  # noqa: BLE001 - every write failure is the same answer
        raise AccountsNotSaved(type(exc).__name__) from exc
