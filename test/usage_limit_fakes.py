"""Fake usage-limit bodies, kept in one place for every test and the dev switches.

Each body is built from ``kiro_crew.usage_limit_contract``, so a change to an
assumed field name there changes every fake here with it. Two kinds:

- a spent limit: the JSON-RPC ``error`` object the Kiro engine (KAS) sends for an
  HTTP 402, in today's shape (:func:`kas_402_error`) and in the assumed new
  shape that names its window and reset (:func:`new_shape_402_error`);
- a usage answer: a GetUsageLimits body in today's shape (:func:`usage_today`)
  and in the assumed new shape (:func:`usage_new_shape`), with or without the
  credit amount.

``python test/usage_limit_fakes.py write DIR`` writes one JSON file per fake into
DIR: each 402 as a reply script for the packaged fake ACP backend
(``KIROCREW_FAKE_ACP_SCRIPT``), which fails the first chat turn of every session
with it; each usage body for ``kiro_crew.usage_limit_dev_fakes``; and ``kiro-cli``: the
packaged fake ACP backend behind a launcher whose ``whoami`` names a fake signed-in
account, so the credit refresh publishes the fake usage answer with no real
sign-in (recipe: ``docs/guides/worktree-verification-recipes.md``). POSIX only.
"""

from __future__ import annotations

import json
import shlex
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from kiro_crew.usage_limit_contract import (
    LIMIT_REASON_KEY,
    LIMIT_RESET_KEY,
    USAGE_WINDOW_PERCENT_KEY,
    USAGE_WINDOW_RESET_KEY,
    USAGE_WINDOW_TYPE_KEY,
    USAGE_WINDOWS_KEY,
    WIRE_WINDOWS,
    UsageWindow,
)

#: The ``data.errorType`` KAS sends for an HTTP 402 today.
KAS_LIMIT_ERROR_TYPE = "UsageLimitReachedError"

#: ASSUMED: the sentence KAS would send for a spent 5-hour window. Today's KAS has
#: no 5-hour reason, so this text is a guess; it carries no "resets" clause, like
#: every KAS limit sentence today.
FIVE_HOUR_MESSAGE = "You've reached your 5-hour usage limit."
#: The request id every fake carries.
REQUEST_ID = "dev-fake-request"
#: What the fake ``kiro-cli whoami --format json`` prints: an account with an e-mail,
#: which the credit refresh needs before it publishes a reading.
FAKE_WHOAMI = {"accountType": "BuilderId", "email": "dev-fake@example.com"}
#: The user id the fake usage body names, the one the account panel offers to copy.
FAKE_USER_ID = "d-0000000000.00000000-0000-0000-0000-dev0fake0000"


def wire_reason(window: UsageWindow) -> str:
    """The first wire reason the contract maps to *window*."""
    return next(name for name, w in WIRE_WINDOWS.items() if w is window)


def _iso(at: float) -> str:
    return datetime.fromtimestamp(at, tz=timezone.utc).isoformat().replace("+00:00", "Z")


def kas_402_error(message: str = FIVE_HOUR_MESSAGE) -> dict[str, Any]:
    """Today's KAS 402 ``error`` object: the type, and no window or reset field."""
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


def new_shape_402_error(
    reset_at: float,
    window: UsageWindow = UsageWindow.FIVE_HOUR,
    message: str = FIVE_HOUR_MESSAGE,
) -> dict[str, Any]:
    """The assumed new 402 ``error`` object: today's, plus the window and its reset."""
    error = kas_402_error(message)
    error["data"][LIMIT_REASON_KEY] = wire_reason(window)
    error["data"][LIMIT_RESET_KEY] = _iso(reset_at)
    return error


def usage_today(used: float = 120.5, plan: float = 1000.0) -> dict[str, Any]:
    """Today's GetUsageLimits body: one credit pool with its amount."""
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


def usage_new_shape(now: float, *, with_credits: bool = True) -> dict[str, Any]:
    """The assumed new GetUsageLimits body: one entry per window under the contract key.

    *with_credits* False drops the credit amount (``usageLimit``) and keeps only
    the used figure, the case where the service shows percentages only.
    """
    body = usage_today()
    if not with_credits:
        del body["usageBreakdownList"][0]["usageLimitWithPrecision"]
    windows = ((UsageWindow.FIVE_HOUR, 100.0, 2 * 3600), (UsageWindow.WEEKLY, 62.5, 3 * 86400))
    body[USAGE_WINDOWS_KEY] = [
        {
            USAGE_WINDOW_TYPE_KEY: wire_reason(window),
            USAGE_WINDOW_PERCENT_KEY: percent,
            USAGE_WINDOW_RESET_KEY: _iso(now + ahead),
        }
        for window, percent, ahead in windows
    ]
    return body


def reply_script(error: dict[str, Any]) -> dict[str, Any]:
    """A fake ACP backend reply script failing each session's first chat turn with *error*."""
    return {"replies": [{"error": error}]}


def write(directory: Path, now: float) -> dict[str, Path]:
    """Write every fake into *directory*; returns the files by name."""
    fakes = {
        "kas-402-script.json": reply_script(kas_402_error()),
        "new-402-script.json": reply_script(new_shape_402_error(now + 2 * 3600)),
        "usage-today.json": usage_today(),
        "usage-new.json": usage_new_shape(now),
        "usage-new-percent-only.json": usage_new_shape(now, with_credits=False),
    }
    directory.mkdir(parents=True, exist_ok=True)
    paths = {}
    for name, body in fakes.items():
        path = directory / name
        path.write_text(json.dumps(body, indent=2) + "\n", encoding="utf-8")
        paths[name] = path
    from kiro_crew.testing import fake_acp_backend

    launcher = directory / "kiro-cli"
    launcher.write_text(
        "#!/bin/sh\n"
        f'if [ "$1" = whoami ]; then echo {shlex.quote(json.dumps(FAKE_WHOAMI))}; exit 0; fi\n'
        f'exec {shlex.quote(sys.executable)} {shlex.quote(fake_acp_backend.__file__)} "$@"\n',
        encoding="utf-8",
    )
    launcher.chmod(0o755)
    paths["kiro-cli"] = launcher
    return paths


if __name__ == "__main__":
    if len(sys.argv) != 3 or sys.argv[1] != "write":
        sys.exit("usage: python test/usage_limit_fakes.py write DIR")
    for written in write(Path(sys.argv[2]), time.time()).values():
        print(written)
