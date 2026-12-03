"""A restore gives each app's chats back to its job, by app and job name (#46767).

A chat an app's cron opened records ``created_by: cron:<job id>``. On another host the
app's install gives that job a new id, so its cron is refused on its own chats
(``not_creator``). A slot an app's job opens now records the app and job instead
(``identity.app_cron_creator``); this rewrites the chats opened before that, once, from
the ids in the bundle's own ``crons.json``. Nothing is kept after the restore.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path

from kiro_crew.cron_service.identity import app_cron_creator

logger = logging.getLogger(__name__)


def app_job_creators(crons_json: Path) -> dict[str, str]:
    """``{"cron:<id>": <app and job creator>}`` for each app job in *crons_json*.

    A file that is missing or unreadable names none: the restore has already judged the
    bundle's ``crons.json`` it installs, and a chat it cannot map keeps its creator.
    """
    try:
        jobs = json.loads(crons_json.read_text(encoding="utf-8")).get("jobs")
    except (OSError, ValueError, AttributeError):
        return {}
    creators: dict[str, str] = {}
    for job in jobs if isinstance(jobs, list) else ():
        if not isinstance(job, dict) or not isinstance(job.get("id"), str) or not job["id"]:
            continue
        creator = app_cron_creator(job.get("created_by"), job.get("name"))
        if creator:
            creators[f"cron:{job['id']}"] = creator
    return creators


def _live_job_creators(crons_json: Path) -> dict[str, str]:
    """``{"cron:<id>": creator}`` for every job in *crons_json*: its app and job, or ``""``."""
    try:
        jobs = json.loads(crons_json.read_text(encoding="utf-8")).get("jobs")
    except (OSError, ValueError, AttributeError):
        return {}
    return {
        f"cron:{job['id']}": app_cron_creator(job.get("created_by"), job.get("name"))
        for job in (jobs if isinstance(jobs, list) else ())
        if isinstance(job, dict) and isinstance(job.get("id"), str) and job["id"]
    }


def reassign_app_chats(snap: Path, mc: Path) -> int:
    """Rewrite each chat in *mc* an app job of the bundle *snap* opened; return how many.

    Called only when the restore installed the bundle's crons. A chat moves only to an
    app job this host's ``crons.json`` holds after the restore, and an id that store
    gives to a different job is left alone, so a bundle cannot hand a chat to a job the
    restore refused or to another app. Reads the chats
    the data home holds now (no component carries ``sessions/``, so an archive of them is
    unpacked by hand before the restore). Each rewrite goes through the transcript
    writers' own lock and is made only while the line still names the old id.
    """
    live = _live_job_creators(mc / "crons.json")
    # Only an identity this host's crons now hold: the bundle's job as installed (a
    # merge gives an imported job a new id, keeping its app and name), or this host's
    # own job of that app and name, which a merge keeps in its place. A bundle record
    # the restore did not take names no live job, so its chats keep their creator.
    accepted = set(live.values()) - {""}
    creators = {
        old: new
        for old, new in app_job_creators(snap / "crons.json").items()
        if new in accepted and live.get(old, new) == new
    }
    if not creators:
        return 0
    from kiro_crew.history import SESSIONS_DIR_NAME, ConversationLog

    sessions = mc / SESSIONS_DIR_NAME
    if not sessions.is_dir():
        return 0
    log = ConversationLog(base_dir=sessions)
    rewritten = 0
    for row in log.list_sessions():
        old = row.get("created_by")
        new = creators.get(old) if isinstance(old, str) else None
        key = row.get("key")
        if not new or not isinstance(key, str):
            continue

        def _still_old(meta: dict, old: str = str(old)) -> bool:
            return meta.get("created_by") == old

        try:
            if log.update_metadata_if(
                key,
                {"created_by": new},
                _still_old,
                require_existing=True,
                require_write=True,
            ):
                rewritten += 1
        except OSError as exc:
            # One chat that cannot be written keeps its old creator; the rest still move.
            logger.warning("could not give chat %s back to its app job: %s", key, exc)
    return rewritten
