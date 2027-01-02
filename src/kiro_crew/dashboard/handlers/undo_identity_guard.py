"""Request-scoped identity guards for a change card's Undo.

A card's Undo of ``crewmate.create`` (DELETE) or ``crewmate.update`` (PUT) is
addressed by name, so on its own it would hit a crewmate re-made under that name
since the apply. The card records the immutable ``member_id``, the parent puts it
on the request under the key below, and the route compares it with the live one
under the lock it writes under.

The Undo of a ``schedule.update``, a ``denied_command`` add, a ``trust.app``, a
``workflow.save`` and a ``hook.create`` is guarded the same way by a fingerprint:
the card's post-apply read records one (the functions below), the parent arms it
(:data:`REQ_CARD_UNDO_FINGERPRINT`, or the cron key for a schedule), and the route
recomputes it under its write lock and answers :func:`changed_since_apply` when the
schedule, rule, grant, workflow or hook changed since the apply. An app card's
step that removes or switches an installed app, and a skill card's delete, are
guarded the same way: an Undo against the read after its apply, an Apply against
the read its preview made (:data:`REQ_CARD_PREVIEW_FINGERPRINT`,
:func:`changed_since_preview`). An absent
key leaves every route unchanged.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
from typing import Any

from aiohttp import web

#: The error code and client message the armed Undo route returns on a mismatch,
#: identical to the schedule-create Undo guard so the dashboard renders one
#: outcome.
UNDO_IDENTITY_CHANGED_CODE = "changed_since_apply"
UNDO_IDENTITY_CHANGED_MESSAGE = "this changed after the card was applied; undo refused"

#: ``request[...]`` key the parent sets before dispatching the destructive
#: crewmate-create Undo step. Its value is the immutable ``member_id`` the card's
#: own ``POST /api/agents`` create response returned (the card's
#: ``after["member_id"]``). ``crew_removal.api_kirocrew_agent_delete`` re-reads
#: the live crew's ``member_id`` under the config deletion lock and refuses the
#: Undo delete when it differs, so an owner who deleted and recreated the same
#: name between apply and Undo keeps the replacement crewmate and its crew log.
REQ_CARD_UNDO_CREWMATE_EXPECT = "card_undo_crewmate_expect"

#: The value an Owner route arms when the Bot it resolved has no ``member_id``
#: (a legacy Bot): the write goes ahead only while the record still has none, so
#: a Bot re-made under the name since the read, which gets an id, is refused. It
#: is not a member id, and unlike ``""`` (a card that recorded none) it does not
#: refuse every write.
EXPECT_NO_MEMBER_ID = "\x00no-member-id"

#: ``request[...]`` key for the ``source`` the record must still hold when it is
#: written. Set beside the key above for an ``owner_remote`` credential alone, which
#: may write only the Bots it made: ``source`` can change while ``member_id`` stays.
REQ_CREWMATE_EXPECT_SOURCE = "crewmate_expect_source"

#: ``request[...]`` key for a callable the create, the update and the delete of a Bot run
#: under the lock on the config file, right before they change it. What it raises refuses
#: the write and reaches the caller of the route. Set for an ``owner_remote`` credential
#: alone (``crew_api_owner_bot_config.run_twin``), whose grant may end meanwhile.
REQ_CREWMATE_BEFORE_WRITE = "crewmate_before_write"


def identity_mismatch(expected: Any, current: Any) -> bool:
    """Whether a recorded identity and the live one disagree enough to refuse.

    Returns ``False`` — proceed with the delete — only when the two are a
    confident, exact match. ``None`` on either side is "no evidence", which must
    NOT clear the guard: a member_id the card never recorded, or one a locked
    read could not find now, cannot prove the on-disk crew is still the card's,
    so a mismatch is reported and the destructive step is refused rather than
    guessing.

    Lists compare element-wise after coercing each element to its own value, so a
    value carried through JSON (where it arrives as a list) matches a tuple read
    back live without the container type mattering.

    ``EXPECT_NO_MEMBER_ID`` matches only a live record with no id (``None``);
    the caller refuses a missing record itself.
    """
    if expected == EXPECT_NO_MEMBER_ID:
        return current is not None
    if expected is None or current is None:
        return True
    if isinstance(expected, (list, tuple)) and isinstance(current, (list, tuple)):
        return list(expected) != list(current)
    return expected != current


#: ``request[...]`` key for the fingerprint an armed Undo's target must still have:
#: the denied-command rule, trusted app, saved workflow or script hook a card made.
#: Set only on an owner-authed card Undo step (``change_cards_step_keys``).
REQ_CARD_UNDO_FINGERPRINT = "card_undo_fingerprint"

#: What the parent arms when the card recorded no fingerprint: nothing produces it,
#: so the route refuses rather than removing unconditionally.
FINGERPRINT_MISSING = "\x00no-fingerprint"

#: What a script hook's fingerprint covers: every field the Hooks tab edits, never
#: the run record (last run, status, error, count) a firing updates.
_HOOK_FIELDS = (
    "id",
    "name",
    "event",
    "matcher",
    "matcher_mode",
    "command",
    "skills",
    "timeout",
    "enabled",
    "scope_bot",
    "scope_folder",
)


#: ``request[...]`` key for the fingerprint an Apply's target must still have: the app
#: or skill folder the card's preview read. Set only on an owner-authed card step.
REQ_CARD_PREVIEW_FINGERPRINT = "card_preview_fingerprint"

#: What an app's fingerprint covers: which install it is and whether it is on;
#: :func:`app_fingerprint` adds the agent tools approved on it.
_APP_FIELDS = ("version", "source", "installedAt", "enabled")


class UndoTargetChanged(Exception):
    """Raised under a store's lock when an armed Undo's target differs from the apply's."""


def changed_since_apply() -> web.Response:
    """The 409 an armed Undo route answers when its target changed since the apply."""
    return web.json_response(
        {"error": UNDO_IDENTITY_CHANGED_MESSAGE, "code": UNDO_IDENTITY_CHANGED_CODE},
        status=409,
    )


def cron_mismatch_answer(kwargs: dict[str, Any], exc: BaseException) -> web.Response:
    """The answer to a cron write its store refused as changed (*exc*): an armed Undo's
    409 (:func:`arm_cron_update` set ``expect_revision``), or *exc* again for any other."""
    if "expect_revision" not in kwargs:
        raise exc
    return changed_since_apply()


def changed_since_preview(what: str) -> web.Response:
    """The 409 an armed Apply route answers when *what* changed since the card's preview."""
    return web.json_response(
        {"error": f"{what} changed since the card listed it", "code": "changed_since_preview"},
        status=409,
    )


def expected_fingerprint(request: Any, key: str = REQ_CARD_UNDO_FINGERPRINT) -> str | None:
    """The fingerprint an armed card step carries under *key*, or ``None`` for any other call."""
    getter = getattr(request, "get", None)
    value = getter(key) if callable(getter) else None
    return value if isinstance(value, str) else None


def app_fingerprint(info: Any) -> str | None:
    """An installed app record (``apps.manager.get_app``), or ``None`` when it is gone."""
    if not isinstance(info, dict):
        return None
    fields = {k: info.get(k) for k in _APP_FIELDS}
    # An uninstall's Undo gives these tool approvals back, so a revoke is a change.
    approved = info.get("approvedGrants")
    tools = approved.get("agentTools") if isinstance(approved, dict) else None
    fields["agentTools"] = sorted(t for t in tools or [] if isinstance(t, str))
    return fingerprint(fields)


async def app_card_refusal(request: Any, name: str) -> web.Response | None:
    """The 409 for an armed app card step whose app changed since the card read it.

    An Undo step compares with the read after the apply (:func:`changed_since_apply`),
    an Apply step with its preview's read (:func:`changed_since_preview`); any other
    call gets ``None``. Called under ``app_lifecycle_lock(name)``, before the route's
    first write, so an App Store reinstall cannot land between the compare and it.
    """
    undo = expected_fingerprint(request)
    expected = (
        undo if undo is not None else expected_fingerprint(request, REQ_CARD_PREVIEW_FINGERPRINT)
    )
    if expected is None:
        return None
    from kiro_crew.apps.manager import get_app

    current = app_fingerprint(await asyncio.to_thread(get_app, name, grant_rows=False))
    if current == expected:
        return None
    return changed_since_apply() if undo is not None else changed_since_preview("the app")


def fingerprint(fields: dict[str, Any]) -> str:
    """A short digest of *fields*, the same for the same values in any order."""
    text = json.dumps(fields, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def denied_rule_fingerprint(entry: Any, scope: str = "") -> str:
    """A user denied-command rule as the Security page edits it, with its *scope* stop.

    Read the way ``build_denied_commands_snapshot`` lists it, so a stored entry and
    its row in the snapshot give the same value. The stop is stored beside the rule
    (``scope``), and moving the rule to another stop is an edit too.
    """
    from kiro_crew.hooks import _coerce_bool

    rule = entry if isinstance(entry, dict) else {}
    return fingerprint(
        {
            "id": str(rule.get("id", "")),
            "pattern": str(rule.get("pattern", "")),
            "note": str(rule.get("note", "") or ""),
            "enabled": _coerce_bool(rule.get("enabled", True), default=True),
            "scope": scope,
        }
    )


def hook_fingerprint(hook: Any) -> str:
    """A script hook (a ``ScriptHook`` or its ``to_dict``) as the Hooks tab edits it."""
    data = hook if isinstance(hook, dict) else hook.to_dict()
    return fingerprint({k: data.get(k) for k in _HOOK_FIELDS})


def workflow_fingerprint(definition: Any) -> str:
    """A saved workflow's current revision and who may run it: a later save, or letting
    apps run it, gives another."""
    from kiro_crew.workflows.library import APPS_ALLOWED_KEY

    d = definition if isinstance(definition, dict) else {}
    fields = {k: d.get(k) for k in ("id", "revision", "content_hash")}
    return fingerprint({**fields, APPS_ALLOWED_KEY: d.get(APPS_ALLOWED_KEY) or 0})


def trusted_grant_fingerprint(name: str) -> str | None:
    """The trust grant *name* holds now, or ``None`` with no grant. Blocking (config read).

    Covers how it is bound (a repository, or a local app), so a grant bound since to
    other code reads differently from the one a card made. One revoked and made again
    with the same binding reads the same.
    """
    from kiro_crew.config.loader import KiroCrewConfig

    agent = KiroCrewConfig.load().agent
    granted = getattr(agent, "apps_trusted", [])
    if not isinstance(granted, list) or name not in granted:
        return None
    repositories = getattr(agent, "apps_trusted_repositories", {})
    local = getattr(agent, "apps_trusted_local", [])
    return fingerprint(
        {
            "name": name,
            "repository": repositories.get(name) if isinstance(repositories, dict) else None,
            "local": isinstance(local, list) and name in local,
        }
    )


def arm_cron_update(request: Any, kwargs: dict[str, Any]) -> None:
    """Make an armed ``schedule.update`` Undo's PATCH a compare-and-set.

    The cron store writes the fields back only while the job still fingerprints to
    what the card's apply left (``cron_job_revision``), read under its lock.
    """
    from kiro_crew.dashboard.handlers.change_cards import REQ_CARD_UNDO_CRON_EXPECT

    expected = request.get(REQ_CARD_UNDO_CRON_EXPECT)
    if isinstance(expected, str):
        from kiro_crew.dashboard.change_cards import cron_job_revision

        kwargs["expect_revision"] = expected
        kwargs["revision_of"] = cron_job_revision
