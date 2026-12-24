"""Fake usage-limit bodies, kept in one place for every test and the dev switches.

Each body is built from ``kiro_crew.usage_limit_contract``, so a change to a field
name there changes every fake here with it. Two kinds:

- a spent limit: the JSON-RPC ``error`` object the Kiro engine (KAS) sends for an
  HTTP 402 (:func:`kas_402_error`). It names no window and no reset. A frame that
  also carries the service's reason for a spent window
  (:func:`window_402_error`, :data:`WINDOW_LIMIT_REASON`) reads the same: KAS does
  not forward that reason today, and nothing reads it;
- a usage answer: a GetUsageLimits body without windows (:func:`usage_today`), with
  the plan pool's windows (:func:`usage_new_shape`), and with windows and money
  amounts (:func:`usage_with_amounts`).

``python test/usage_limit_fakes.py write DIR`` writes one JSON file per fake into
DIR: each 402 as a reply script for the packaged fake ACP backend
(``KIROCREW_FAKE_ACP_SCRIPT``), which fails the first chat turn of every session
with it; each usage body for ``kiro_crew.usage_limit_dev_fakes``; and ``engine``: a
fake KAS engine root (``kiro_crew.testing.fake_kas_engine``) that runs the packaged
fake ACP backend, for ``KIROCREW_BUNDLED_KAS_DIR`` (recipe:
``docs/guides/worktree-verification-recipes.md``).
"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path
from typing import Any

from kiro_crew import usage_limit_contract as contract

#: The ``data.errorType`` KAS sends for a quota refusal whose reason it knows.
KAS_LIMIT_ERROR_TYPE = "UsageLimitReachedError"
#: The service's reason for a spent window. KAS does not forward it; a frame that
#: carries it must read like one that does not.
WINDOW_LIMIT_REASON = "WINDOW_LIMIT_EXCEEDED"

#: A KAS limit sentence. Like every KAS limit sentence, it carries no "resets" clause.
LIMIT_MESSAGE = "You've reached your usage limit."
#: The request id every fake carries, in the service's UUID form, which the chat
#: card shows once.
REQUEST_ID = "00000000-0000-4000-8000-000000000402"
#: The account the fake usage body names: an account with an e-mail, which the
#: credit refresh needs before it publishes a reading.
FAKE_WHOAMI = {"accountType": "BuilderId", "email": "dev-fake@example.com"}
#: The user id the fake usage body names, the one the account panel offers to copy.
FAKE_USER_ID = "d-0000000000.00000000-0000-0000-0000-dev0fake0000"

#: The windows :func:`usage_new_shape` reports: name, percent used, seconds to reset.
FAKE_WINDOWS = (("5-hour limit", 100.0, 2 * 3600), ("Weekly limit", 62.5, 3 * 86400))


def kas_402_error(message: str = LIMIT_MESSAGE) -> dict[str, Any]:
    """The KAS 402 ``error`` object: the type, and no window or reset field."""
    return {
        "code": -32000,
        "message": f"{message} (Request ID: {REQUEST_ID})",
        "data": {
            "errorType": KAS_LIMIT_ERROR_TYPE,
            "retryErrorType": "CLIENT_ERROR",
            "requestId": REQUEST_ID,
            "actions": ["enableOverages", "upgradePlan"],
        },
    }


def window_402_error(message: str = LIMIT_MESSAGE) -> dict[str, Any]:
    """:func:`kas_402_error` that also carries the service's spent-window reason."""
    error = kas_402_error(message)
    error["data"]["reason"] = WINDOW_LIMIT_REASON
    return error


def usage_today(used: float = 120.5, plan: float = 1000.0) -> dict[str, Any]:
    """A GetUsageLimits body with no windows: one credit pool with its amount."""
    return {
        "usageBreakdownList": [
            {
                "resourceType": "CREDIT",
                "currentUsageWithPrecision": used,
                "usageLimitWithPrecision": plan,
            }
        ],
        "subscriptionInfo": {"subscriptionTitle": "KIRO PRO"},
        # The signed-in account, which the ARN-less read asks for (isEmailRequired).
        "userInfo": {"email": FAKE_WHOAMI["email"], "userId": FAKE_USER_ID},
    }


def usage_new_shape(now: float) -> dict[str, Any]:
    """A GetUsageLimits body whose plan pool carries :data:`FAKE_WINDOWS`.

    The 5-hour window is spent and resets two hours after *now* (epoch seconds);
    the weekly one is at 62.5% and resets three days after *now*.
    """
    body = usage_today()
    body["usageBreakdownList"][0][contract.USAGE_WINDOWS_KEY] = [
        {
            contract.WINDOW_NAME_KEY: name,
            contract.WINDOW_PERCENT_KEY: percent,
            contract.WINDOW_RESET_KEY: int(now + ahead),
        }
        for name, percent, ahead in FAKE_WINDOWS
    ]
    return body


def usage_with_amounts(now: float) -> dict[str, Any]:
    """:func:`usage_new_shape` with money: USD, add-on totals and amounts, a bonus with amounts."""
    body = usage_new_shape(now)
    pool = body["usageBreakdownList"][0]
    pool[contract.CURRENCY_KEY] = "USD"
    pool[contract.ADD_ON_METADATA_KEY] = {
        contract.ADD_ON_TOTAL_USED_KEY: 150.0,
        contract.ADD_ON_TOTAL_LIMIT_KEY: 500.0,
        contract.ADD_ON_TOTAL_USED_AMOUNT_KEY: 6.0,
        contract.ADD_ON_TOTAL_LIMIT_AMOUNT_KEY: 20.0,
    }
    pool["bonuses"] = [
        {
            "bonusCode": "WELCOME",
            "displayName": "Welcome bonus",
            "currentUsage": 25.0,
            "usageLimit": 100.0,
            "status": "ACTIVE",
            contract.USED_AMOUNT_KEY: 1.0,
            contract.LIMIT_AMOUNT_KEY: 4.0,
        }
    ]
    return body


def reply_script(error: dict[str, Any]) -> dict[str, Any]:
    """A fake ACP backend reply script failing each session's first chat turn with *error*."""
    return {"replies": [{"error": error}]}


def write(directory: Path, now: float) -> dict[str, Path]:
    """Write every fake into *directory*; returns the files by name."""
    fakes = {
        "kas-402-script.json": reply_script(kas_402_error()),
        "window-402-script.json": reply_script(window_402_error()),
        "usage-today.json": usage_today(),
        "usage-windows.json": usage_new_shape(now),
        "usage-amounts.json": usage_with_amounts(now),
    }
    directory.mkdir(parents=True, exist_ok=True)
    paths = {}
    for name, body in fakes.items():
        path = directory / name
        path.write_text(json.dumps(body, indent=2) + "\n", encoding="utf-8")
        paths[name] = path
    from kiro_crew.testing.fake_kas_engine import fake_kas_engine_root

    paths["engine"] = fake_kas_engine_root(directory / "engine")
    return paths


if __name__ == "__main__":
    if len(sys.argv) != 3 or sys.argv[1] != "write":
        sys.exit("usage: python test/usage_limit_fakes.py write DIR")
    for written in write(Path(sys.argv[2]), time.time()).values():
        print(written)
