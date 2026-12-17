"""A developer switch that makes the credit pill read a fake usage answer locally.

``KIROCREW_DEV_FAKE_USAGE_FILE`` names a file holding one GetUsageLimits response
body. At gateway start, :func:`install_usage_fake` replaces the two usage reads
the credit refresh calls with ones that answer with that body, through the usage
client's own request mapping, with no credential and no network call. Unset,
which is every ordinary run, nothing is replaced.

The switch also needs ``KIROCREW_HOME`` set to a path that is not one of the real
data homes (``seed._protected_homes``), the same rule ``gateway --approval yolo``
follows. Set on a real home it is ignored with a warning, so a stray variable in
a user's shell cannot fake their balance.

The fake bodies live in one place, ``test/usage_limit_fakes.py``, built from
``kiro_crew.usage_limit_contract``; its ``write`` command writes the file this
switch reads, and the reply scripts that make the packaged fake ACP backend
answer a turn with a usage-limit error. The recipe is in
``docs/guides/worktree-verification-recipes.md``.
"""

from __future__ import annotations

import json
import logging
import os
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

#: A JSON file holding the GetUsageLimits body the usage reads answer with.
ENV_FAKE_USAGE_FILE = "KIROCREW_DEV_FAKE_USAGE_FILE"

#: The bearer the faked usage reads hand to the request function. Only the fake
#: answers it; it never reaches the network (see :func:`install_usage_fake`).
_FAKE_TOKEN = "kirocrew-dev-fake-usage"  # noqa: S105 - not a credential


def _isolated_home() -> bool:
    """Whether ``KIROCREW_HOME`` is set to a path that is not a real data home."""
    raw = os.environ.get("KIROCREW_HOME", "").strip()
    if not raw:
        return False
    from kiro_crew.seed import _protected_homes  # lazy: only reached when the switch is set

    try:
        return Path(raw).expanduser().resolve() not in _protected_homes()
    except (OSError, RuntimeError):
        return False


def _load(path: Path) -> dict[str, Any] | None:
    """The JSON object in *path*, or ``None`` with a warning when it cannot be read.

    Read through the sensitive-path gate (``hooks.safe_read_file``), as the fake
    backend's reply script is: a refused path is no answer.
    """
    from kiro_crew.hooks import safe_read_file  # lazy: only reached when the switch is on

    try:
        data = json.loads(safe_read_file(str(path)))
    except (OSError, ValueError) as exc:
        logger.warning("Dev fake file %s could not be read: %s", path, exc)
        return None
    if not isinstance(data, dict):
        logger.warning("Dev fake file %s does not hold a JSON object", path)
        return None
    return data


def install_usage_fake() -> bool:
    """Replace the credit refresh's two usage reads when the switch is on. Returns whether it did.

    Called once at gateway start. The replacements call the usage client's own
    ``_get_usage``, so the body goes through the same mapping a real answer does;
    only the request function is answered locally, and only for the fake bearer.
    Every other request keeps the real request function. The file is read on each
    refresh, so an edit to it shows on the next one.
    """
    value = os.environ.get(ENV_FAKE_USAGE_FILE, "").strip()
    if not value:
        return False
    if not _isolated_home():
        logger.warning(
            "%s is ignored: it needs KIROCREW_HOME set to an isolated data home",
            ENV_FAKE_USAGE_FILE,
        )
        return False
    path = Path(value).expanduser()
    from kiro_crew.dashboard.handlers import kiro_usage_api as api

    real_post = api._post

    def post(token: str, target: str, payload: dict, **kwargs: Any) -> Any:
        if token != _FAKE_TOKEN:
            return real_post(token, target, payload, **kwargs)
        body = _load(path) if target == api._TARGET_GET_USAGE else None
        if body is None:
            raise api._RequestError("dev fake: no answer for this request")
        return api._Resp(200, json.dumps(body))

    def fetch_usage_limits(expected_arn: str | None) -> Any:
        attempt = api._get_usage(
            _FAKE_TOKEN,
            expected_arn,
            name_anchor=expected_arn,
            endpoint=api._usage_endpoint(expected_arn),
            # As the real ARN-less read does, so a body's userInfo names the account.
            want_email=expected_arn is None,
        )
        return attempt.result or api.UsageResult(None, api.AUTH_OTHER)

    def fetch_usage_limits_with_credential(
        token: str, profile_arn: str | None, *, token_type: str = ""
    ) -> Any:
        return fetch_usage_limits(profile_arn)

    api._post = post
    api.fetch_usage_limits = fetch_usage_limits
    api.fetch_usage_limits_with_credential = fetch_usage_limits_with_credential
    logger.warning("Dev fake: the Kiro usage reads answer with %s", path)
    return True
