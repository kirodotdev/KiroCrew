"""Settings → Messaging Channels → Slack → Share Slack access: the switch and its list.

``slack.shared_access`` lets the Slack users the owner lists drive this Crew as
the owner (:mod:`kiro_crew.slack.shared_access`). These routes are how the owner
turns it on, off, and edits the list:

* ``GET /api/slack/shared-access`` -- the switch, ``verify_with_slack``, and each
  listed id with whether it is admitted and why: ``listed`` (on the list, Slack
  not asked, the default) or, with ``verify_with_slack`` on, the name Slack gives
  it and whether Slack confirmed it. Each listed person but the owner also
  carries the role and name the owner stored for them and their permission lines
  (``slack.people``, ``slack.permission_store``); ``everyone`` holds the lines
  for every listed person and ``limits`` the size limits. A list that does not
  load whole is sent empty with its ``ok`` flag false.
* ``PUT /api/slack/shared-access`` -- ``{"enabled": bool}``. Turning it on also
  needs ``"confirm": true``, which the page sends only after its warning dialog.
* ``POST /api/slack/shared-access/users`` -- ``{"user_id": "U..."}`` or
  ``{"email": "..."}`` (looked up with ``users.lookupByEmail``; the list keeps the
  member id). Refused while no owner id is saved, for the owner's own id and, with
  ``verify_with_slack`` on, unless Slack confirms the id now (same workspace as the
  bot, a person, not deactivated).
  A newly listed person starts as a nameless guest with no lines.
* ``PUT /api/slack/shared-access/users/{user_id}`` -- ``{"role": "member" |
  "guest"}`` or ``{"name": "..."}`` for one listed person. A change to
  ``member`` also needs ``"confirm": true``, which the page sends only after its
  confirm dialog. It writes the people record only, never config.json.
* ``DELETE /api/slack/shared-access/users/{user_id}``. Removes access and drops
  the person's role, name and lines too; 503 ``record_write_failed`` means access
  is revoked but record cleanup needs a retry.

The Bots page's Slack dialog reads the same records through :func:`bot_sender_views`
(``GET /api/members/{slug}/channels``): each sender's owner-given name, role and why
that role does or does not reach the Bot. It writes nothing.

Every route is the dashboard owner's (``require_owner_dashboard_request``). Writes
are accepted only from this machine's own browser (like the rest of the Slack
settings) and never from an app token or an internal caller. A write answers once
the gateway's live config holds it, or 409 ``not_applied`` when the watcher
deferred it, or 503 ``config_busy`` when another program held config.json past the
replace retry (nothing was written; the page retries). Each write is audited with the id it names; no message text exists
here to log.
"""

from __future__ import annotations

import asyncio
import logging
from types import SimpleNamespace
from typing import Any

from aiohttp import web

from kiro_crew.config.sections_slack import is_slack_user_id, shared_user_ids
from kiro_crew.dashboard.origin import is_direct_local_request
from kiro_crew.sel import sel
from kiro_crew.slack import people, permission_store, shared_access

logger = logging.getLogger(__name__)

#: Parallel Slack lookups on a GET; the list itself has no limit.
_LOOKUP_CONCURRENCY = 4


def _deny(caller: str, operation: str, msg: str, *, code: str, status: int = 400) -> web.Response:
    sel().log_api_access(
        caller=caller, operation=operation, outcome="denied", source="dashboard", error=msg
    )
    return web.json_response({"error": msg, "code": code}, status=status)


def _write_refusal(request: web.Request) -> str:
    """Why this caller may not change shared access, or ``""``."""
    if request.get("internal_auth") is True or request.get("app"):
        return "owner only"
    if not is_direct_local_request(request):
        return "read-only from remote sessions (local machine only)"
    return ""


async def _slack_identity() -> tuple[str, str]:
    """``(bot token, owner id)`` from the stored credentials, read off the loop."""
    from kiro_crew.config.loader import CRED_OWNER_ID, CRED_SLACK_BOT_TOKEN, KiroCrewConfig

    cfg = await asyncio.to_thread(KiroCrewConfig.load)
    creds = await asyncio.to_thread(cfg.load_credentials, propagate=False)
    return creds.get(CRED_SLACK_BOT_TOKEN, ""), creds.get(CRED_OWNER_ID, "")


def _web_client(token: str, proxy: str | None = None) -> Any:
    from kiro_crew.slack.web_api import async_web_client, relay_mode

    # Relay mode needs no bot token: the client calls the relay on the host token.
    # *proxy* is ``system_proxy_off_loop``'s answer; ``None`` reads the settings here.
    if not (token or relay_mode()):
        return None
    return async_web_client(token, timeout=10, proxy=proxy)


async def _proxy() -> str:
    """The Web API client's proxy, with the system settings read off the event loop."""
    from kiro_crew.slack.web_api import system_proxy_off_loop

    return await system_proxy_off_loop()


def _user_view(verdict: shared_access.Verdict) -> dict[str, Any]:
    return {
        "user_id": verdict.user_id,
        "name": verdict.name,
        "confirmed": verdict.ok,
        "reason": verdict.reason,
    }


def _person_key(user_id: str) -> str:
    return people.person_key(people.CHANNEL_SLACK, user_id)


def _listed_view(user_ids: list[str]) -> Any:
    """A config on which every id in *user_ids* counts as listed, also while the switch is off.

    The records' look-ups read a role only for a person on the list of a config
    whose switch is on. The page shows and sets roles before the owner turns
    sharing on, so it asks them with the live list and the switch taken as on.
    """
    shared = SimpleNamespace(enabled=True, user_ids=list(user_ids))
    return SimpleNamespace(slack=SimpleNamespace(shared_access=shared))


def _stored_people(user_ids: list[str], owner_id: str) -> tuple[dict[str, dict], dict]:
    """What the two records hold for the page: each person's keys, and the ``everyone`` block.

    The owner's own id has no role and gets no keys. Reads files: call off the loop.
    """
    view = _listed_view(user_ids)
    everyone = permission_store.everyone_lines()
    by_id: dict[str, dict] = {}
    for user_id in user_ids:
        person = people.resolve(view, _person_key(user_id))
        if person is None or shared_access.is_owner_id(user_id, owner_id):
            continue
        lines = permission_store.lines_for(view, _person_key(user_id))
        by_id[user_id] = {
            "role": person.role,
            "stored_name": person.name,
            "lines": list(lines.own),
            # shortcut: while the everyone list does not load, a person's own bad
            # list is not marked; it is once the everyone list loads again. Both
            # bad at once takes two hand edits, as no write stores a bad list.
            "lines_ok": lines.checkable or everyone is None,
        }
    return by_id, {"lines": list(everyone or ()), "ok": everyone is not None}


#: Why a listed sender's role does or does not reach the Bot (``senders[].status``).
SENDER_OWNER = "owner"
SENDER_APPLIED = "applied"
#: Not on Settings → Messaging Channels → Slack → Share Slack access: a guest with no name.
SENDER_NOT_SHARED = "not_shared"
#: On that list, but its switch is off: a guest with no name until it is on.
SENDER_SHARING_OFF = "sharing_off"
#: Neither the built-in Slack is connected nor the entry names its owner, so the
#: people record is not read at all.
SENDER_BUILTIN_OFF = "builtin_off"


def bot_sender_views(ids: list[str], entry_owner: str = "") -> list[dict[str, str]]:
    """Each sender a Bot's Slack app listens to, as the Bots page shows them. Blocking.

    A name, a role and why that role does or does not reach the Bot.

    The same reads a Bot turn makes (``channel_host.deliver._role_block``): the
    built-in Slack's owner id and workspace, the owner id the Bot's own entry holds
    (*entry_owner*), and the people record for someone on Share Slack access. ``name`` is the one the owner gave in that record, kept
    even when the role is not applied, so the dialog shows a name over an id.
    shortcut: the Bot app's own workspace is not known here, so a sender of a Bot
    app in another workspace reads as applied; the dialog says roles need the same
    workspace. Upgrade once the host records the workspace its server signed in to.
    """
    from kiro_crew.slack import enterprise, handler

    builtin = bool(enterprise.validated_workspace())
    entry_owned = is_slack_user_id(entry_owner)
    connected = builtin or entry_owned
    cfg = handler.slack_cfg()
    _, saved = shared_access._settings(cfg)
    views: list[dict[str, str]] = []
    for user_id in ids:
        if user_id == "*":
            continue  # everyone in the Bot's channels: no one person's row
        key = people.person_key(people.CHANNEL_SLACK, user_id)
        person = people.resolve(cfg, key)
        given = person or people.resolve(_listed_view(saved + [user_id]), key)
        name = given.name if given else ""
        if not connected:
            role, status = people.ROLE_GUEST, SENDER_BUILTIN_OFF
        elif (builtin and handler.is_owner(user_id)) or (
            entry_owned and shared_access.is_owner_id(user_id, entry_owner)
        ):
            role, status = SENDER_OWNER, SENDER_OWNER
        else:
            role = person.role if person else people.ROLE_GUEST
            if person:
                status = SENDER_APPLIED
            else:
                status = SENDER_SHARING_OFF if user_id in saved else SENDER_NOT_SHARED
        views.append({"id": user_id, "name": name, "role": role, "status": status})
    return views


def _reset_person(user_id: str, *, fresh: bool) -> str:
    """Drop *user_id*'s role, name and lines; *fresh* leaves a new guest entry.

    Answers ``people.WRITE_FAILED`` when a write failed, else ``people.OK``: an
    unreadable record already reads as a guest with no lines.
    """
    key = _person_key(user_id)
    answers = (
        people.add_person(key) if fresh else people.remove_person(key),
        permission_store.set_lines(key, ()),
    )
    return people.WRITE_FAILED if people.WRITE_FAILED in answers else people.OK


async def api_shared_access_get(request: web.Request) -> web.Response:
    """GET /api/slack/shared-access.

    Reads the live config Slack admits on, not the saved file: after a write the
    gateway did not apply (409 ``not_applied``), the page shows who still has access.
    """
    from kiro_crew.dashboard.handlers._shared import require_owner_dashboard_request

    gate_refusal = await require_owner_dashboard_request(request, "slack.shared_access.read")
    if gate_refusal is not None:
        return gate_refusal
    shared = _live_shared()
    verify = shared.verify_with_slack
    token, owner_id = await _slack_identity()
    client = _web_client(token, await _proxy())
    gate = asyncio.Semaphore(_LOOKUP_CONCURRENCY)

    async def _one(user_id: str) -> dict[str, Any]:
        async with gate:
            verdict = await shared_access.lookup(client, user_id, owner_id=owner_id, verify=verify)
            return _user_view(verdict)

    users = await asyncio.gather(*(_one(uid) for uid in shared.user_ids))
    stored, everyone = await asyncio.to_thread(_stored_people, list(shared.user_ids), owner_id)
    return web.json_response(
        {
            "enabled": shared.enabled,
            "verify_with_slack": verify,
            "users": [{**user, **stored.get(user["user_id"], {})} for user in users],
            "read_only": bool(_write_refusal(request)),
            "everyone": everyone,
            "limits": {
                "name": people.NAME_MAX,
                "person_lines": permission_store.PERSON_LINES_MAX,
                "person_chars": permission_store.PERSON_CHARS_MAX,
                "everyone_lines": permission_store.EVERYONE_LINES_MAX,
                "everyone_chars": permission_store.EVERYONE_CHARS_MAX,
            },
        }
    )


async def _commit(mutate_shared: Any) -> dict[str, Any]:
    """Apply *mutate_shared* to ``slack.shared_access`` as re-read under both locks.

    Returns the stored section. The live config is updated before this returns, so
    the next Slack event already sees the change.
    """
    from kiro_crew.config import loader
    from kiro_crew.config.loader_document import update_config_locked
    from kiro_crew.dashboard.chat_utils_awaits import run_config_write
    from kiro_crew.dashboard.handlers.core import _hot_apply_after_write

    result: dict[str, Any] = {}

    def _mutate(doc: dict) -> dict:
        raw_slack = doc.get("slack")
        slack: dict[str, Any] = raw_slack if isinstance(raw_slack, dict) else {}
        raw_current = slack.get("shared_access")
        current: dict[str, Any] = raw_current if isinstance(raw_current, dict) else {}
        section = {
            "enabled": current.get("enabled") is True,
            "user_ids": shared_user_ids(current.get("user_ids")),
        }
        # Kept as the owner wrote it: an edit here never drops it.
        if "verify_with_slack" in current:
            section["verify_with_slack"] = current.get("verify_with_slack") is True
        for key in ("trust", "trust_by_user"):  # the trust level, as written
            if key in current:
                section[key] = current[key]
        mutate_shared(section)
        slack["shared_access"] = section
        doc["slack"] = slack
        result.update(section)
        return doc

    def _write() -> None:
        update_config_locked(loader.config_path(), mutate=_mutate)

    await run_config_write(_write)
    await _hot_apply_after_write()
    return result


def _live_shared() -> Any:
    """``slack.shared_access`` as the gateway's live config holds it (what Slack admits on)."""
    from kiro_crew.slack import handler

    return handler.slack_cfg().slack.shared_access


def _live_matches(stored: dict[str, Any]) -> bool:
    """Whether the gateway's live config now holds *stored*.

    False when the gateway kept the earlier value: config.local.json overrides it,
    or this process read the ``slack`` section as unreadable (the watcher defers
    until a restart). A removal the caller is told about has then not taken effect.
    """
    live = _live_shared()
    return live.enabled == stored["enabled"] and list(live.user_ids) == stored["user_ids"]


def _unread() -> list[str]:
    """``["slack"]`` when this process once read the ``slack`` section as unreadable, else [].

    That is the one observation the Slack watcher waits on (its applier defers while
    ``slack`` is degraded), and the loader keeps it until the gateway restarts. A whole-
    file marker is left out: the watcher does not consult it, and it can be the memory
    of a tear since repaired. Names only, never a value.
    """
    from kiro_crew.config.resolution import observed_degraded_sections

    return ["slack"] if "slack" in observed_degraded_sections() else []


def _not_applied(caller: str, operation: str) -> web.Response:
    # Its own literal body, not _deny's: it carries `unread` beside the code.
    msg = (
        "saved, but the gateway has not applied it: config.local.json overrides it,"
        " or the slack section was unreadable (restart to apply)"
    )
    sel().log_api_access(
        caller=caller, operation=operation, outcome="denied", source="dashboard", error=msg
    )
    return web.json_response({"error": msg, "code": "not_applied", "unread": _unread()}, status=409)


def _config_busy(caller: str, operation: str) -> web.Response:
    """config.json stayed held past ``replace_with_retry``; nothing was written, so a retry converges.

    Call this inside the ``except`` block, where ``exc_info`` still sees it.
    """
    logger.warning("%s: config.json stayed held after retries", operation, exc_info=True)
    return _deny(caller, operation, "config is busy; retry", code="config_busy", status=503)


async def api_shared_access_put(request: web.Request) -> web.Response:
    """PUT /api/slack/shared-access -- turn shared access on or off."""
    caller = request.get("user", "dashboard")
    op = "slack.shared_access.switch"
    from kiro_crew.dashboard.handlers._shared import require_owner_dashboard_request

    gate_refusal = await require_owner_dashboard_request(request, op)
    if gate_refusal is not None:
        return gate_refusal
    refusal = _write_refusal(request)
    if refusal:
        return _deny(caller, op, refusal, code="write_refused", status=403)
    try:
        body = await request.json()
    except Exception:
        return _deny(caller, op, "invalid JSON", code="invalid_json")
    if not isinstance(body, dict) or not isinstance(body.get("enabled"), bool):
        return _deny(caller, op, "enabled must be a boolean", code="invalid_enabled")
    enabled = body["enabled"]
    if enabled and body.get("confirm") is not True:
        return _deny(caller, op, "turning shared access on needs confirm", code="confirm_required")

    def _set(section: dict) -> None:
        # Turned on with the key unnamed: store the default, so the next load does
        # not take this for an install that predates the key (it would write true).
        if enabled and not section["enabled"] and "verify_with_slack" not in section:
            section["verify_with_slack"] = False
        section["enabled"] = enabled

    try:
        stored = await _commit(_set)
    except PermissionError:
        return _config_busy(caller, op)
    if not _live_matches(stored):
        return _not_applied(caller, op)
    sel().log_api_access(
        caller=caller,
        operation=op,
        outcome="ok",
        source="dashboard",
        resources="enabled" if enabled else "disabled",
    )
    return web.json_response({"ok": True, "enabled": stored["enabled"]})


async def api_shared_access_add(request: web.Request) -> web.Response:
    """POST /api/slack/shared-access/users -- add one Slack user, once Slack confirms it."""
    caller = request.get("user", "dashboard")
    op = "slack.shared_access.add"
    from kiro_crew.dashboard.handlers._shared import require_owner_dashboard_request

    gate_refusal = await require_owner_dashboard_request(request, op)
    if gate_refusal is not None:
        return gate_refusal
    refusal = _write_refusal(request)
    if refusal:
        return _deny(caller, op, refusal, code="write_refused", status=403)
    try:
        body = await request.json()
    except Exception:
        return _deny(caller, op, "invalid JSON", code="invalid_json")
    fields = body if isinstance(body, dict) else {}
    raw = fields.get("user_id")
    user_id = raw.strip() if isinstance(raw, str) else ""
    raw_email = fields.get("email")
    email = raw_email.strip() if isinstance(raw_email, str) else ""
    if bool(user_id) == bool(email) or (user_id and not is_slack_user_id(user_id)):
        return _deny(
            caller,
            op,
            "send one of user_id (a Slack member ID, starts with U or W) or email",
            code=shared_access.REASON_MALFORMED,
        )
    if email and not shared_access.is_email(email):
        return _deny(
            caller, op, "email is not an email address", code=shared_access.REASON_MALFORMED
        )
    token, owner_id = await _slack_identity()
    # Without a saved owner id the owner's own id would pass as someone else's.
    if not owner_id:
        return _deny(
            caller,
            op,
            "save the owner Slack member ID first",
            code=shared_access.REASON_OWNER_UNSET,
        )
    client = _web_client(token, await _proxy())
    if email:
        # The audit names the member id Slack returns, never the email.
        user_id, reason = await shared_access.find_by_email(client, email)
        if not user_id:
            return _deny(caller, op, "Slack did not find that email", code=reason)
    verdict = await shared_access.lookup(
        client,
        user_id,
        owner_id=owner_id,
        verify=_live_shared().verify_with_slack,
        refresh=True,
    )
    if not verdict.ok:
        return _deny(caller, op, f"Slack did not confirm {user_id}", code=verdict.reason)
    # A person new to the list starts as a guest with no lines, whatever an
    # earlier listing left behind. Written before the list, while nothing reads it.
    if user_id not in _live_shared().user_ids:
        if await asyncio.to_thread(_reset_person, user_id, fresh=True) != people.OK:
            return _deny(
                caller, op, "could not save; retry", code="record_write_failed", status=503
            )

    def _add(section: dict) -> None:
        if user_id not in section["user_ids"]:
            section["user_ids"].append(user_id)

    try:
        stored = await _commit(_add)
    except PermissionError:
        return _config_busy(caller, op)
    if not _live_matches(stored):
        return _not_applied(caller, op)
    sel().log_api_access(
        caller=caller, operation=op, outcome="ok", source="dashboard", resources=user_id
    )
    return web.json_response({"ok": True, "user": _user_view(verdict)})


def drop_shared_user(section: dict, user_id: str) -> None:
    """Take *user_id* off ``slack.shared_access`` *section*, with their trust override:
    a person added again starts at the default level, not the one they had."""
    section["user_ids"] = [u for u in section["user_ids"] if u != user_id]
    by_user = section.get("trust_by_user")
    if isinstance(by_user, dict):
        # The loader trims each key, so an entry written with spaces is theirs too.
        kept = {
            k: v for k, v in by_user.items() if not (isinstance(k, str) and k.strip() == user_id)
        }
        if len(kept) != len(by_user):
            section["trust_by_user"] = kept


async def api_shared_access_remove(request: web.Request) -> web.Response:
    """DELETE /api/slack/shared-access/users/{user_id} -- applies to the next event."""
    caller = request.get("user", "dashboard")
    op = "slack.shared_access.remove"
    from kiro_crew.dashboard.handlers._shared import require_owner_dashboard_request

    gate_refusal = await require_owner_dashboard_request(request, op)
    if gate_refusal is not None:
        return gate_refusal
    refusal = _write_refusal(request)
    if refusal:
        return _deny(caller, op, refusal, code="write_refused", status=403)
    user_id = request.match_info.get("user_id", "")
    if not is_slack_user_id(user_id):
        return _deny(caller, op, "invalid user ID", code=shared_access.REASON_MALFORMED)

    try:
        stored = await _commit(lambda section: drop_shared_user(section, user_id))
    except PermissionError:
        return _config_busy(caller, op)
    # A re-listed id is checked with Slack again, not admitted from the cache.
    shared_access.forget(user_id)
    if not _live_matches(stored):
        return _not_applied(caller, op)
    # Access stays revoked even if cleanup needs another attempt.
    if await asyncio.to_thread(_reset_person, user_id, fresh=False) == people.WRITE_FAILED:
        return _deny(
            caller,
            op,
            "The person is off the list, but their saved role, name or lines"
            " could not be cleared; retry.",
            code="record_write_failed",
            status=503,
        )
    sel().log_api_access(
        caller=caller, operation=op, outcome="ok", source="dashboard", resources=user_id
    )
    return web.json_response({"ok": True})


async def api_shared_access_person(request: web.Request) -> web.Response:
    """PUT /api/slack/shared-access/users/{user_id} -- one listed person's role or name."""
    caller = request.get("user", "dashboard")
    op = "slack.shared_access.set_person"
    from kiro_crew.dashboard.handlers._shared import require_owner_dashboard_request

    gate_refusal = await require_owner_dashboard_request(request, op)
    if gate_refusal is not None:
        return gate_refusal
    refusal = _write_refusal(request)
    if refusal:
        return _deny(caller, op, refusal, code="write_refused", status=403)
    user_id = request.match_info.get("user_id", "")
    if not is_slack_user_id(user_id):
        return _deny(caller, op, "invalid user ID", code=shared_access.REASON_MALFORMED)
    try:
        body = await request.json()
    except Exception:
        return _deny(caller, op, "invalid JSON", code="invalid_json")
    fields = body if isinstance(body, dict) else {}
    if ("role" in fields) == ("name" in fields):
        return _deny(caller, op, "send one of role or name", code="invalid_change")
    role: str = ""
    name: str = ""
    if "role" in fields:
        raw_role = fields["role"]
        if not isinstance(raw_role, str) or raw_role not in people.ROLES:
            return _deny(caller, op, "role must be member or guest", code="invalid_role")
        if raw_role == people.ROLE_MEMBER and fields.get("confirm") is not True:
            return _deny(caller, op, "making a member needs confirm", code="confirm_required")
        role = raw_role
    else:
        raw_name = fields["name"]
        if not isinstance(raw_name, str) or (raw_name != "" and people.name_problem(raw_name)):
            return _deny(caller, op, "that name cannot be stored", code="invalid_name")
        name = raw_name
    _, owner_id = await _slack_identity()
    listed = list(_live_shared().user_ids)
    if user_id not in listed or shared_access.is_owner_id(user_id, owner_id):
        return _deny(caller, op, f"{user_id} is not on the list", code="not_listed", status=404)

    def _write() -> tuple[str, people.Person | None]:
        view, key = _listed_view(listed), _person_key(user_id)
        person = people.resolve(view, key)
        # The entry the look-up reads: the person's own, or the one theirs points at.
        target = person.key if person else key
        if role:
            answer = people.set_role(target, role)
        else:
            answer = people.set_name(target, name)
        return answer, people.resolve(view, key)

    answer, person = await asyncio.to_thread(_write)
    if answer != people.OK or person is None:
        status = 503 if answer == people.WRITE_FAILED else 409
        return _deny(caller, op, "the change was not saved", code=f"record_{answer}", status=status)
    sel().log_api_access(
        caller=caller,
        operation=op,
        outcome="ok",
        source="dashboard",
        resources=f"{user_id} role={role}" if role else f"{user_id} name",
    )
    return web.json_response(
        {"ok": True, "user_id": user_id, "role": person.role, "stored_name": person.name}
    )


def register(app: web.Application) -> None:
    """Register the shared-access routes (called from the messaging route slice)."""
    app.router.add_get("/api/slack/shared-access", api_shared_access_get)
    app.router.add_put("/api/slack/shared-access", api_shared_access_put)
    app.router.add_post("/api/slack/shared-access/users", api_shared_access_add)
    app.router.add_put("/api/slack/shared-access/users/{user_id}", api_shared_access_person)
    app.router.add_delete("/api/slack/shared-access/users/{user_id}", api_shared_access_remove)
