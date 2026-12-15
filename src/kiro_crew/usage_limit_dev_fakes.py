"""Developer switches that fake a spent usage limit and a usage answer locally.

Two switches, each an environment variable naming a JSON file. Unset, which is
every ordinary run, each one costs one environment lookup and changes nothing.

- :data:`ENV_FAKE_402_FILE` names a file holding one JSON-RPC ``error`` object.
  Every ``session/prompt`` reply the ACP transports read (a frame whose
  ``result`` carries ``stopReason``) is replaced by that error, as if the engine
  had answered the turn with an HTTP 402. The turn still runs on the engine; only
  its reply is swapped, after the raw frame recorder saw the real one.
- :data:`ENV_FAKE_USAGE_FILE` names a file holding one GetUsageLimits response
  body. At gateway start the two usage reads the credit pill calls are replaced
  by ones that answer with that body, through the real request mapping, and with
  no credential and no network call.

Both switches also need ``KIROCREW_HOME`` set to a path that is not one of the
real data homes (``seed._protected_homes``), the same rule
``gateway --approval yolo`` follows. A switch set on a real home is ignored with
one warning, so a stray variable in a user's shell cannot fake their limit.

The fake bodies live in one place, ``test/usage_limit_fakes.py``, built from
``kiro_crew.usage_limit_contract``; its ``write`` command writes the files these
switches read. The recipe is in ``docs/guides/worktree-verification-recipes.md``.
"""

from __future__ import annotations

import json
import logging
import os
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

#: A JSON file holding the JSON-RPC ``error`` object every prompt reply becomes.
ENV_FAKE_402_FILE = "KIROCREW_DEV_FAKE_402_FILE"
#: A JSON file holding the GetUsageLimits body the usage reads answer with.
ENV_FAKE_USAGE_FILE = "KIROCREW_DEV_FAKE_USAGE_FILE"

#: The bearer the faked usage reads hand to the request function. Only the fake
#: answers it; it never reaches the network (see :func:`install_usage_fake`).
_FAKE_TOKEN = "kirocrew-dev-fake-usage"  # noqa: S105 - not a credential

_warned: set[str] = set()


def _isolated_home() -> bool:
    """Whether ``KIROCREW_HOME`` is set to a path that is not a real data home."""
    raw = os.environ.get("KIROCREW_HOME", "").strip()
    if not raw:
        return False
    from kiro_crew.seed import _protected_homes  # lazy: only reached when a switch is set

    try:
        return Path(raw).expanduser().resolve() not in _protected_homes()
    except (OSError, RuntimeError):
        return False


def _armed_file(var: str) -> Path | None:
    """The file *var* names, or ``None`` when the switch is off or not allowed."""
    value = os.environ.get(var, "").strip()
    if not value:
        return None
    if not _isolated_home():
        if var not in _warned:
            _warned.add(var)
            logger.warning(
                "%s is ignored: it needs KIROCREW_HOME set to an isolated data home", var
            )
        return None
    return Path(value).expanduser()


def _load(path: Path) -> dict[str, Any] | None:
    """The JSON object in *path*, or ``None`` with a warning when it cannot be read."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        logger.warning("Dev fake file %s could not be read: %s", path, exc)
        return None
    if not isinstance(data, dict):
        logger.warning("Dev fake file %s does not hold a JSON object", path)
        return None
    return data


def fake_prompt_reply(data: dict[str, Any]) -> dict[str, Any]:
    """*data*, or the faked 402 error frame when it is a prompt reply and the switch is on.

    Called by both ACP readers on each inbound frame, after the frame recorder.
    """
    if not os.environ.get(ENV_FAKE_402_FILE):
        return data
    result = data.get("result")
    if data.get("method") or not isinstance(result, dict) or "stopReason" not in result:
        return data
    path = _armed_file(ENV_FAKE_402_FILE)
    error = _load(path) if path is not None else None
    if error is None:
        return data
    logger.warning(
        "Dev fake: answering prompt reply id=%r with the error in %s", data.get("id"), path
    )
    return {"jsonrpc": "2.0", "id": data.get("id"), "error": error}


def install_usage_fake() -> bool:
    """Replace the credit pill's two usage reads when the switch is on. Returns whether it did.

    Called once at gateway start. The replacements call the usage client's own
    ``_get_usage``, so the body goes through the same mapping a real answer does;
    only the request function is answered locally, and only for the fake bearer.
    Every other request keeps the real request function.
    """
    armed = _armed_file(ENV_FAKE_USAGE_FILE)
    if armed is None:
        return False
    path: Path = armed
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
