"""``agent.kas_accounts``: the named Kiro sign-ins on the KAS route, as config data.

The id rules every reader shares and the setting's coercion. Pure: no config read,
no filesystem, so the token store and the CLI can import it at no cost. The config
loader keeps the setting as plain data and does not import this; the one module that
READS it, :mod:`kiro_crew.kas_accounts`, coerces it here on every read. Its help text
is ``config.sections_agent_fields.KAS_ACCOUNTS_HELP``.

An account exists when it has a label. ``system`` is reserved: it is the vault at
``<data_home>/kas`` that every session runs on, and it is never listed here.
Design: ``docs/system-specs/modules/kas-auth.md`` (Named sign-ins).
"""

from __future__ import annotations

import logging
import re

from kiro_crew.constants import WINDOWS_DEVICE_STEMS

logger = logging.getLogger("kiro_crew.config.loader")

#: The account every session runs on: today's vault at ``<data_home>/kas``.
SYSTEM_ACCOUNT = "system"

#: A named account's id. It becomes one path component (``kas/accounts/<id>``), so
#: no separator, dot or upper-case letter can reach the filesystem through it, and a
#: Windows device name (``con``, ``nul``, ``com1`` ...) is refused as well.
ACCOUNT_ID_RE = re.compile(r"[a-z0-9-]{1,32}")

#: Labels are display text only.
LABEL_MAX = 64

#: At most this many named accounts, each one vault on disk. shortcut: a fixed cap,
#: not a setting; raise it when an owner needs more.
MAX_NAMED_ACCOUNTS = 16


def is_account_id(value: object) -> bool:
    """Whether *value* is a valid NAMED account id (``system`` is not one)."""
    return (
        isinstance(value, str)
        and value != SYSTEM_ACCOUNT
        and ACCOUNT_ID_RE.fullmatch(value) is not None
        and value not in WINDOWS_DEVICE_STEMS
    )


def check_account(value: object) -> str:
    """*value* when it is ``system`` or a valid named id; ``ValueError`` otherwise."""
    if value == SYSTEM_ACCOUNT or is_account_id(value):
        return str(value)
    raise ValueError(f"invalid Kiro account id: {value!r}")


def coerce_label(value: object) -> str:
    """A label stripped and checked; ``""`` when it cannot be one."""
    if not isinstance(value, str):
        return ""
    label = value.strip()
    if not label or len(label) > LABEL_MAX or not label.isprintable():
        return ""
    return label


def coerce_kas_accounts(raw: object) -> dict:
    """Normalize ``agent.kas_accounts`` to ``{"labels": {id: label}}``, or ``{}``.

    An entry whose id or label breaks the rules is dropped, so a hand edit can never
    put a path separator into a vault path. Past :data:`MAX_NAMED_ACCOUNTS` valid
    entries, the ids that sort last are dropped. Keys other than ``labels`` are not
    part of this setting yet and are dropped.
    """
    if not isinstance(raw, dict):
        return {}
    labels_raw = raw.get("labels")
    if not isinstance(labels_raw, dict):
        return {}
    valid = [
        (account, label)
        for account, value in sorted(labels_raw.items())
        if is_account_id(account) and (label := coerce_label(value))
    ]
    labels = dict(valid[:MAX_NAMED_ACCOUNTS])
    if len(valid) > MAX_NAMED_ACCOUNTS:
        logger.warning(
            "agent.kas_accounts: %d named account(s) past the limit of %d were left out",
            len(valid) - MAX_NAMED_ACCOUNTS,
            MAX_NAMED_ACCOUNTS,
        )
    return {"labels": labels} if labels else {}
