"""A learned skill's saved versions: list them, show one, and put one back.

An approved update to a live ``auto/<slug>`` skill saves the text it replaces as
``.versions/v<N>-SKILL.md``. ``GET /api/skills/{name}/-/versions`` lists those
copies and ``GET /api/skills/{name}/-/versions/{version}`` returns one with the diff
its restore writes. Both read the way the skill's own detail route does, with no
owner gate. ``POST /api/skills/-/restore-version`` writes, so it is owner-only and
holds the one skill write lock, like the restore of a deleted built-in skill.
"""

from __future__ import annotations

import asyncio
import logging
import re

from aiohttp import web

from kiro_crew.dashboard.state import DashboardState
from kiro_crew.executors import discovery_executor
from kiro_crew.skills import MAX_SKILL_VERSION_NUMBER, FileTooLargeError

from ._shared import _get_skills, body_not_object_error, string_field_error
from .prompts import (
    _deny_non_owner_skill_operation,
    _is_path_too_long_error,
    _skill_name_too_long,
    _under_skill_write_lock,
)

logger = logging.getLogger("kiro_crew.dashboard.handlers.skills_versions")

#: A version number as a path segment: a positive decimal with no leading zero.
_VERSION_SEGMENT = re.compile(r"[1-9][0-9]*")


def _version_in_range(number: int) -> bool:
    """Within ``MAX_SKILL_VERSION_NUMBER``, the one bound the version listing and
    every snapshot writer use, so a listed version can always be opened."""
    return 1 <= number <= MAX_SKILL_VERSION_NUMBER


#: A sha256 as the version read hands out ``base_hash`` and ``restored_hash``.
_SHA256 = re.compile(r"[0-9a-f]{64}")

#: A restore refusal reason -> (status, code). ``content_changed`` answers the code the
#: skill PUT gives the same case.
_REFUSALS = {
    "not_found": (404, "skill_version_not_found"),
    "content_changed": (409, "content_conflict"),
    "too_large": (413, "skill_too_large"),
    "version_overflow": (409, "version_overflow"),
    "write_failed": (500, "restore_failed"),
}


def _sel():
    """Late-binding sel() — allows monkeypatching at parent package level."""
    import kiro_crew.dashboard.handlers as _pkg

    return _pkg.sel()


def _audit_restore(outcome: str, metadata: dict) -> None:
    try:
        _sel().log_tool_invocation(
            session_key="",
            agent="api",
            source="dashboard",
            tool_name="api_skill_restore_version",
            tool_kind="skill",
            outcome=outcome,
            metadata=metadata,
        )
    except Exception:  # noqa: BLE001 — never 500 on an audit write
        logger.debug("Could not audit skill version restore outcome", exc_info=True)


async def api_skill_versions(request: web.Request) -> web.Response:
    """GET /api/skills/{name}/-/versions — a live learned skill's saved versions."""
    state: DashboardState = request.app["state"]
    name = request.match_info["name"]

    def _list_versions():
        return _get_skills(state).list_auto_skill_versions(name)

    try:
        listing = await asyncio.get_running_loop().run_in_executor(
            discovery_executor(), _list_versions
        )
    except OSError as exc:
        # The coded answer ``GET /api/skills/{name}`` gives a name the filesystem
        # refuses for its length.
        if not _is_path_too_long_error(exc):
            raise
        return _skill_name_too_long(name, "api_skill_versions")
    if listing is None:
        return web.json_response(
            {"error": "not a live learned skill", "code": "skill_not_found"}, status=404
        )
    return web.json_response(listing)


async def api_skill_version(request: web.Request) -> web.Response:
    """GET /api/skills/{name}/-/versions/{version} — one saved version and its restore diff."""
    state: DashboardState = request.app["state"]
    name = request.match_info["name"]
    raw = request.match_info["version"]
    # The length first, so int() never reads a segment longer than the bound has digits.
    if (
        _VERSION_SEGMENT.fullmatch(raw) is None
        or len(raw) > len(str(MAX_SKILL_VERSION_NUMBER))
        or not _version_in_range(int(raw))
    ):
        return web.json_response(
            {"error": "version must be a positive whole number", "code": "invalid_version"},
            status=400,
        )

    def _read_version():
        return _get_skills(state).read_auto_skill_version(name, int(raw))

    try:
        detail = await asyncio.get_running_loop().run_in_executor(
            discovery_executor(), _read_version
        )
    except FileTooLargeError:
        return web.json_response(
            {"error": "the saved or live skill text is over 1 MiB", "code": "skill_too_large"},
            status=413,
        )
    except OSError as exc:
        if not _is_path_too_long_error(exc):
            raise
        return _skill_name_too_long(name, "api_skill_version", version=raw)
    if detail is None:
        return web.json_response(
            {"error": "no such saved version", "code": "skill_version_not_found"}, status=404
        )
    return web.json_response(detail)


async def api_skill_restore_version(request: web.Request) -> web.Response:
    """POST /api/skills/-/restore-version — body {name, version, base_hash, restored_hash}.

    Saves the current text as a new version, then puts saved version *version* back.
    ``base_hash`` and ``restored_hash`` are the ones the version read returned with its
    diff: when the live text or the text to write changed since, nothing is written and
    the answer is 409 ``content_conflict``. Every refusal after the owner check is audited.
    """
    denied = _deny_non_owner_skill_operation(request, "skill_restore_version")
    if denied is not None:
        return denied
    state: DashboardState = request.app["state"]
    try:
        body = await request.json()
    except Exception:
        body = {}
    if (not_object := body_not_object_error(body)) is not None:
        _audit_restore("rejected", {"reason": "body_not_object"})
        return not_object
    if (bad_name := string_field_error("name", body.get("name", ""))) is not None:
        _audit_restore("rejected", {"reason": "invalid_field_type"})
        return bad_name
    name = str(body.get("name", "")).strip()
    version = body.get("version")
    base_hash = body.get("base_hash")
    restored_hash = body.get("restored_hash")
    reason = ""
    if not name:
        reason = "name_required"
    elif isinstance(version, bool) or not isinstance(version, int):
        reason = "invalid_version"
    elif not _version_in_range(version):
        reason = "invalid_version"
    elif not isinstance(base_hash, str) or _SHA256.fullmatch(base_hash) is None:
        reason = "base_hash_required"
    elif not isinstance(restored_hash, str) or _SHA256.fullmatch(restored_hash) is None:
        reason = "restored_hash_required"
    if reason:
        _audit_restore("rejected", {"name": name, "reason": reason})
        return web.json_response({"error": "invalid restore request", "code": reason}, status=400)

    def _restore_version():
        skills = _get_skills(state)
        return _under_skill_write_lock(
            skills.restore_auto_skill_version,
            name,
            version,
            base_hash,
            restored_hash,
        )

    try:
        result = await asyncio.get_running_loop().run_in_executor(
            discovery_executor(), _restore_version
        )
    except Exception as exc:
        if _is_path_too_long_error(exc):
            return _skill_name_too_long(name, "api_skill_restore_version")
        logger.exception("Restoring version %s of skill %s failed", version, name)
        _audit_restore("error", {"name": name, "version": version})
        return web.json_response({"error": "internal error", "code": "internal_error"}, status=500)
    refused = result.get("refused")
    if refused:
        status, code = _REFUSALS.get(refused, (500, "restore_failed"))
        _audit_restore(
            "error" if status == 500 else "rejected",
            {"name": name, "version": version, "reason": refused},
        )
        return web.json_response(
            {"error": f"restore refused: {refused}", "code": code}, status=status
        )
    _audit_restore(
        "ok",
        {"name": name, "version": version, "saved_as": result["saved_as"], "to": result["version"]},
    )
    return web.json_response({"ok": True, **result})
