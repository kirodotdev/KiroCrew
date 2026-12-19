"""A Bot's own goal and milestone changes, applied without a card when its owner allows it.

The owner lists, per Bot, the ``kirocrew-mate`` requests that need no card:
``agents.<name>.self_apply``, values from
:data:`kiro_crew.config.sections_agent_fields.SELF_APPLY_REQUESTS` only (``goal``,
``key_results``). Empty, the default, keeps every request a card the owner presses.

* **Who sets it.** ``GET`` and ``PUT /api/members/{slug}/self-apply`` answer the
  machine owner's own dashboard session and nobody else: an App token gets 404, as
  on every member route; an internal-secret caller (an agent, an MCP tool) and a
  Shared Crew teammate get 403. ``config.json`` is the other writer, which a Bot's
  sandbox cannot write. No change card kind and no ``kirocrew-mate`` request names
  the setting, so a Bot cannot ask for it either.
* **What happens.** :func:`propose_and_apply` runs from
  ``POST /api/member/self/propose`` (:mod:`handlers.member_self`) after the
  caller is known to be the Bot's own thread. The card is proposed exactly as
  before; then, in a turn nobody sent (a Heartbeat or check-in turn; a turn
  the owner sent keeps its card), when the request is listed and the organisation policy leaves
  ``capabilities.bot_self_apply`` on, the gateway applies the card's first step
  itself: one critical SEL row first, then the write through the same function,
  lock and compare-and-set the owner's goal routes use
  (:func:`handlers.member_goals.locked_goal_write`). No owner request is made or
  imitated. The card is then stored ``applied`` with ``self_applied: true`` and the
  Undo the card would have had, so the owner takes it back from the chat the same
  way, after a restart too. A goal card's Heartbeat step is never run: turning a
  Heartbeat on spends credits and stays the owner's choice.
* **Falls back to the card.** An audit row that cannot be written, a card someone
  else is already applying, a record changed since the card was built, or a write
  that is refused leaves the card pending for the owner, as it is today.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from aiohttp import web

from kiro_crew import change_card_catalog as catalog
from kiro_crew import member_goals
from kiro_crew.change_card_catalog_plans import GOAL_HEARTBEAT_FIELD
from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.config.sections_agent_fields import SELF_APPLY_REQUESTS, clean_self_apply

logger = logging.getLogger(__name__)

#: The audited operation of a change a Bot applied to itself.
OP_SELF_APPLY = "member.self_apply"
#: The organisation policy row that can turn every Bot's self-apply off.
POLICY_SCOPE = "capabilities.bot_self_apply"
#: What the Bot hears once its change is made.
APPLIED_NEXT = (
    "This change is already made: your owner lets you make it without asking. The "
    "owner sees it in this chat with an Undo. Say in one short line what you changed; "
    "do not offer to undo it yourself."
)
#: What the Bot hears when the change is made but the gateway could not confirm it
#: when it read the record back (another edit, or a failed read), so the card keeps
#: no Undo: an Undo then could erase a newer edit.
NO_UNDO_NEXT = (
    "This change is saved, but it has no Undo in the chat. Say in one short line what "
    "you changed."
)
#: Added to the Bot's reply after a goal it applied while its Heartbeat is off and the
#: owner never answered the offer: the Heartbeat is offered in plain words when a goal
#: is saved, in this same turn (no extra turn is started), and stays the owner's choice.
HEARTBEAT_ASK = (
    " Your Heartbeat is off: in this same reply, ask your owner in one plain line "
    "whether to turn it on so you keep working on this goal by yourself (each run uses "
    "credits). Do not turn it on yourself."
)


def _heartbeat_unanswered(member: str) -> bool:
    """Whether *member*'s Heartbeat is off and its offer never answered. File IO."""
    from kiro_crew import members as members_mod

    try:
        rec = member_goals.read_goals(members_mod.member_slug(member), member)
    except Exception:
        return False
    return not (rec.get("schedules") or {}).get(member_goals.CADENCE_HEARTBEAT) and (
        rec.get("heartbeat_offer") not in member_goals.HEARTBEAT_OFFER_ANSWERS
    )


#: What the Bot hears when the owner pressed Undo before this reply was sent.
UNDONE_NEXT = (
    "This change was made, and your owner already took it back with Undo. Say so in "
    "one short line, and do not make it again unless they ask."
)
#: What the Bot hears when the change is made but its card could not be saved.
UNRECORDED_NEXT = (
    "This change is made, but Kiro Crew could not save its card, so it has no Undo in "
    "the chat. Tell your owner in one line what you changed and that it cannot be "
    "undone from the chat."
)


def _deny(status: int, code: str, message: str) -> web.Response:
    return web.json_response({"error": message, "code": code}, status=status)


def _audit_denied(request: web.Request, operation: str, error: str) -> None:
    from kiro_crew.sel import sel

    try:
        sel().log_api_access(
            caller=str(request.get("user") or "unknown"),
            operation=operation,
            outcome="denied",
            source="dashboard",
            resources="/api/members/self-apply",
            error=error,
        )
    except Exception:  # pragma: no cover - an audit must never change the outcome
        logger.debug("SEL audit for %s failed", operation, exc_info=True)


def policy_permits(session_key: str = "", agent: str = "") -> bool:
    """Whether the policy leaves Bot self-apply on for this caller. Fails closed.

    Every answer, allowed or denied, is a governance row in the security log
    (``vet_and_audit``), so a change the policy sent back to the owner's card is
    told apart from a Bot that was never allowed one.
    """
    try:
        from kiro_crew.platform.governance_profiles import vet_and_audit

        decision = vet_and_audit(
            POLICY_SCOPE,
            "",
            session_key=session_key,
            tool_name=OP_SELF_APPLY,
            agent=agent,
            log_warning=False,
            fail_closed=True,
        )
        return bool(getattr(decision, "permitted", False))
    except Exception:
        logger.warning("could not read the %s policy; asking the owner", POLICY_SCOPE)
        return False


def _listed_now(member: str, request_name: str) -> bool:
    """:func:`listed` from a fresh read of the config files. File IO."""
    from kiro_crew.config.loader import _invalidate_config_cache

    _invalidate_config_cache()
    return listed(KiroCrewConfig.load(), member, request_name)


def listed(cfg: KiroCrewConfig, member: str, request_name: str) -> bool:
    """Whether *member*'s owner lets it make *request_name* without a card.

    A config file the load could not read is no grant: ``config.local.json`` may be
    where the owner took it back.
    """
    if getattr(cfg, "_base_unreadable", False) or getattr(cfg, "_overlay_unreadable", False):
        return False
    entry = cfg.agents.get(member)
    kept, _dropped = clean_self_apply(getattr(entry, "self_apply", None))
    return request_name in kept


# ── the owner's setting ──


async def _owner_member(
    request: web.Request, operation: str, member: Any
) -> tuple[str, str, str] | web.Response:
    """``(slug, member, member_id)`` for the machine owner's own request, or the refusal."""
    from kiro_crew import members as members_mod
    from kiro_crew.dashboard.handlers.members_access import _deny_app_caller
    from kiro_crew.dashboard.handlers.source_providers import is_host_owner_dashboard_request

    denied = await _deny_app_caller(request, operation)
    if denied is not None:
        return denied
    # The owner's own browser only: an agent's internal call, whatever it claims,
    # and a Shared Crew teammate who passes the ordinary owner gate are refused.
    if request.get("internal_auth") is True or not is_host_owner_dashboard_request(request):
        _audit_denied(request, operation, "not the owner")
        return _deny(403, "owner_only", "only the owner can change what a Bot does without asking")
    slug = request.match_info["slug"]
    try:
        members_mod.validate_slug(slug)
    except members_mod.MemberSlugError:
        return _deny(400, "invalid_member_slug", "invalid member slug")
    if not members_mod.is_dispatchable_member_name(member):
        return _deny(400, "missing_member", "member is required")
    cfg = await asyncio.to_thread(KiroCrewConfig.load)
    try:
        if member not in cfg.agents or members_mod.member_slug(member, cfg) != slug:
            raise members_mod.MemberSlugError(str(member))
    except members_mod.MemberSlugError:
        return _deny(404, "member_not_found", "no Bot for this slug")
    return slug, str(member), str(getattr(cfg.agents[member], "member_id", "") or "")


def _view(slug: str, member: str) -> dict[str, Any]:
    """The setting as the gateway reads it now. File IO."""
    from kiro_crew.config.loader import _invalidate_config_cache

    _invalidate_config_cache()
    entry = KiroCrewConfig.load().agents.get(member)
    kept, _dropped = clean_self_apply(getattr(entry, "self_apply", None))
    return {
        "slug": slug,
        "member": member,
        "self_apply": kept,
        "allowed": list(SELF_APPLY_REQUESTS),
    }


async def api_member_self_apply_get(request: web.Request) -> web.Response:
    """GET /api/members/{slug}/self-apply?member=<name> — the owner's per-Bot list."""
    who = await _owner_member(request, "members.self_apply.read", request.query.get("member", ""))
    if isinstance(who, web.Response):
        return who
    view = await asyncio.to_thread(_view, who[0], who[1])
    from kiro_crew.sel import sel

    try:
        # The dashboard's middleware logs no GET: this owner-only read logs itself,
        # without the list it returns.
        await asyncio.to_thread(
            lambda: sel().log_api_access(
                caller=str(request.get("user") or "owner"),
                operation="members.self_apply.read",
                outcome="ok",
                source="dashboard",
                resources=f"/api/members/{who[0]}/self-apply",
            )
        )
    except Exception:  # pragma: no cover - an audit must never change the outcome
        logger.debug("SEL audit for self_apply read failed", exc_info=True)
    return web.json_response(view)


class _NotInConfigFile(Exception):
    """The Bot's record is not in ``config.json`` (``config.local.json`` only)."""


class _IdentityChanged(Exception):
    """The record under this name is another Bot than the one the request checked."""


class _SetInLocalConfig(Exception):
    """``config.local.json`` sets (or may set) this Bot's ``self_apply``."""


def _local_sets(member: str) -> bool:
    """Whether ``config.local.json`` names *member*'s ``self_apply``; True when unreadable."""
    import json

    from kiro_crew.config.loader_locations import config_local_path, read_endorsed_config_text

    path = config_local_path()
    try:
        # As the loader reads it: a sealed overlay reads as its endorsed copy.
        text = read_endorsed_config_text(path)
    except FileNotFoundError:
        return False
    except (OSError, UnicodeDecodeError):
        return True
    try:
        # A blank file is one the loader cannot read either (``_overlay_unreadable``).
        data = json.loads(text)
    except ValueError:
        return True
    if not isinstance(data, dict):
        return True
    agents = data.get("agents")
    entry = agents.get(member) if isinstance(agents, dict) else None
    return isinstance(entry, dict) and "self_apply" in entry


def _write(member: str, member_id: str, values: list[str]) -> None:
    """Store *values* as *member*'s ``self_apply`` in ``config.json``. File IO.

    Only while the record still carries *member_id*: a Bot deleted and made again
    under the same name meanwhile is another Bot, and gets nothing.
    """
    from kiro_crew.config.loader import _invalidate_config_cache, update_config_locked

    def mutate(data: dict) -> dict:
        # Checked inside the locked write: a value the overlay sets would hide this
        # one, and a refused change must leave nothing behind for later.
        if _local_sets(member):
            raise _SetInLocalConfig(member)
        agents = data.get("agents")
        entry = agents.get(member) if isinstance(agents, dict) else None
        if not isinstance(entry, dict):
            raise _NotInConfigFile(member)
        if str(entry.get("member_id") or "") != member_id:
            raise _IdentityChanged(member)
        if values:
            entry["self_apply"] = list(values)
        else:
            entry.pop("self_apply", None)
        return data

    update_config_locked(mutate=mutate)
    _invalidate_config_cache()


async def api_member_self_apply_put(request: web.Request) -> web.Response:
    """PUT /api/members/{slug}/self-apply — ``{member, self_apply: [...]}``, the whole list.

    Each value is one of :data:`SELF_APPLY_REQUESTS`; any other is refused (400
    ``invalid_self_apply``) and nothing is written. The answer is the list as the
    gateway reads it after the write. A value ``config.local.json`` sets for this
    Bot wins over ``config.json``, so a write that does not take effect there
    answers 409 ``set_in_local_config``.
    """
    try:
        body = await request.json()
    except Exception:
        return _deny(400, "invalid_json", "invalid JSON body")
    if not isinstance(body, dict):
        return _deny(400, "invalid_json", "invalid JSON body")
    who = await _owner_member(request, "members.self_apply.write", body.get("member"))
    if isinstance(who, web.Response):
        return who
    slug, member, member_id = who
    raw = body.get("self_apply")
    kept, dropped = clean_self_apply(raw)
    if not isinstance(raw, list) or dropped:
        return _deny(
            400,
            "invalid_self_apply",
            "self_apply is a list of: " + ", ".join(SELF_APPLY_REQUESTS),
        )
    from kiro_crew.dashboard.handlers import member_goals as goal_routes

    try:
        # Under the goal writer's per-Bot lock: a Bot's change already past its last
        # permission check commits first, and none starts until this one is saved.
        async with goal_routes._schedule_lock(slug):
            await asyncio.to_thread(_write, member, member_id, kept)
    except _NotInConfigFile:
        return _deny(409, "member_not_writable", "this Bot's settings cannot be changed here")
    except _IdentityChanged:
        return _deny(409, "member_changed", "this Bot was replaced; reload and try again")
    except _SetInLocalConfig:
        return _deny(
            409, "set_in_local_config", "config.local.json sets this for the Bot; change it there"
        )
    except Exception:
        logger.warning("self_apply write failed for %r", slug, exc_info=True)
        return _deny(500, "config_write_failed", "could not save the setting")
    from kiro_crew.sel import sel

    try:
        sel().log_api_access(
            caller=str(request.get("user") or "owner"),
            operation="members.self_apply.write",
            outcome="ok",
            source="dashboard",
            resources=f"/api/members/{slug}/self-apply {','.join(kept) or '-'}",
        )
    except Exception:  # pragma: no cover - an audit must never change the outcome
        logger.debug("SEL audit for self_apply write failed", exc_info=True)
    # The list this write committed; the overlay check inside the write already
    # refused one that ``config.local.json`` would hide.
    return web.json_response(
        {
            "ok": True,
            "slug": slug,
            "member": member,
            "self_apply": kept,
            "allowed": list(SELF_APPLY_REQUESTS),
        }
    )


# ── the Bot's own change ──


def _audit_row(
    sk: str, member: str, public: dict[str, Any], request_name: str, unattended: bool
) -> dict[str, Any]:
    return {
        "session_key": sk,
        "agent": member,
        "source": "dashboard",
        "tool_name": OP_SELF_APPLY,
        "resources": f"/api/cards/{public.get('id') or ''} {public.get('kind') or ''}",
        "metadata": {
            "reason": "self_apply",
            "member": member,
            "request": request_name,
            "card_id": public.get("id"),
            "kind": public.get("kind"),
            # The change lines the card shows the owner: what was there and what is
            # now. Not the goal card's Heartbeat row: that step never runs here.
            "changes": [
                c
                for c in public.get("changes") or []
                if not (isinstance(c, dict) and c.get("field") == GOAL_HEARTBEAT_FIELD)
            ],
            "turn": "unattended" if unattended else "user",
        },
    }


class _CardUnsaved(Exception):
    """A card handed back to the owner could not be saved as pending; nothing was written."""


class _NotAllowedNow(Exception):
    """The owner's list or the policy does not allow the change when read under the lock."""


def _still_allowed(sk: str, member: str, request_name: str) -> None:
    """Raise :class:`_NotAllowedNow` unless *member* may still make *request_name*. File IO.

    *sk* is the verified caller's session, so the policy is read for the same
    caller as the checks before the lock.
    """
    if not (_listed_now(member, request_name) and policy_permits(sk, member)):
        raise _NotAllowedNow(request_name)


def _unchanged_now(card: dict[str, Any], member: str) -> None:
    """Refuse the write when the goal record reads other than the card's preview.

    Run under the goal writer's lock, right before the commit. The write's own
    ``expected`` accepts the scrubbed form an owner page shows, so an owner edit of
    only a hidden part would pass it; the raw preview (``cards._goal_state``) does not.
    """
    from kiro_crew.dashboard import change_cards as cards
    from kiro_crew.dashboard.handlers import change_cards as card_routes

    try:
        now = cards._goal_state(member, card["kind"])
    except catalog.CardCatalogError as exc:
        # Unreadable now: nothing is written, and the card waits for the owner.
        raise member_goals.GoalError(exc.code, "the goals cannot be read now") from None
    if not card_routes.unchanged_since_preview(card, now):
        raise member_goals.GoalError(
            "changed_since_preview", "the goals were changed since this was shown"
        )


def _left_state(card: dict[str, Any], member: str) -> Any:
    """What the write left, read under the goal writer's lock; ``{}`` when unreadable.

    The card's Undo compares against it, so it is the record this write made, never a
    later owner edit (``handlers.change_cards.read_after`` reads the same state).
    """
    from kiro_crew.dashboard import change_cards as cards

    try:
        return cards._goal_state(member, card["kind"])
    except Exception:
        logger.debug("post-apply read failed for card %s", card["id"], exc_info=True)
        return {}


async def _write_step(
    state: Any,
    cfg: KiroCrewConfig,
    kind: str,
    slug: str,
    member: str,
    body: dict[str, Any],
    request_name: str,
    sk: str,
    card: dict[str, Any],
) -> tuple[dict[str, Any], list[dict[str, Any]] | None, Any]:
    """Run the card's first step's write itself. ``(route-shaped answer, replaced, left)``.

    *left* is :func:`_left_state`, read under the same lock as the write.

    The same write the owner's goal routes make for that body, through the same
    lock and compare-and-set. Raises what :func:`member_goals_routes.locked_goal_write`
    raises.
    """
    from kiro_crew.dashboard.handlers import member_goals as goal_routes

    saved: dict[str, Any] = {}

    if kind == catalog.KIND_CREWMATE_GOAL:

        def fn(s: str, m: str) -> dict[str, Any]:
            # Read again under the goal writer's lock, right before the commit.
            _still_allowed(sk, m, request_name)
            _unchanged_now(card, m)
            # Never ``heartbeat_offer``: that is the owner's answer to the card's
            # Heartbeat checkbox, which nobody gave.
            result = member_goals.set_goal(
                s,
                m,
                body["long_term"],
                by=member_goals.BY_CREWMATE,
                goal_id=body.get("goal_id"),
                expected=body.get("expected"),
            )
            saved.update(goal_id=result["goal_id"], before=result["before"], after=result["after"])
            saved["left"] = _left_state(card, m)
            return result["record"]

        await goal_routes.locked_goal_write(state, slug, member, cfg, fn)
        return {k: saved[k] for k in ("goal_id", "before", "after")}, None, saved["left"]

    def fn_kr(s: str, m: str) -> dict[str, Any]:
        _still_allowed(sk, m, request_name)
        _unchanged_now(card, m)
        result = member_goals.set_key_results(
            s,
            m,
            body["items"],
            expected=body.get("expected"),
            expected_ids=body.get("expected_ids"),
            expected_links=body.get("expected_links"),
        )
        saved["before"] = result["before"]
        saved["left"] = _left_state(card, m)
        return result["record"]

    rec = await goal_routes.locked_goal_write(state, slug, member, cfg, fn_kr)
    return {"key_results": rec.get("key_results") or []}, saved.get("before"), saved["left"]


async def _apply(
    request: web.Request,
    public: dict[str, Any],
    *,
    sk: str,
    member: str,
    request_name: str,
    unattended: bool,
) -> dict[str, Any] | None:
    """Apply the just-proposed card *public* for its Bot; its new public record, or ``None``.

    ``None`` leaves the card as proposed, for the owner. A record carrying
    ``checkpoint_failed: true`` was written but its card could not be saved.
    """
    from kiro_crew import members as members_mod
    from kiro_crew.dashboard import change_cards as cards
    from kiro_crew.dashboard.handlers import change_cards as card_routes
    from kiro_crew.dashboard.handlers import member_goals as goal_routes
    from kiro_crew.dashboard.handlers.members import _member_names_for_slug
    from kiro_crew.sel import sel

    state = request.app["state"]
    store = cards.card_store_for(state)
    try:
        rec = store.get(public.get("id"))
    except cards.CardError:
        return None
    kind = rec["kind"]
    plan = (rec.get("plan") or {}).get("apply") or []
    before = rec.get("before")
    slug = str(before.get("slug") or "") if isinstance(before, dict) else ""
    if (
        not plan
        or not slug
        or rec["status"] != cards.STATUS_PENDING
        or rec["revision"] != public.get("revision")
    ):
        # An owner already acting on it, or a card edited since it was raised,
        # is the owner's card.
        return None
    cfg = await asyncio.to_thread(KiroCrewConfig.load)
    if (
        _member_names_for_slug(cfg, slug) != [member]
        or members_mod.member_slug(member, cfg) != slug
    ):
        # Several Bots share this name: the owner's goal routes refuse the write too.
        return None
    # Audit-or-ask: nobody sees this change happen, so its record comes first. A
    # critical row is written and flushed now, so it is written off the loop.
    row = _audit_row(sk, member, public, request_name, unattended)
    try:
        await asyncio.to_thread(
            lambda: sel().log_tool_invocation(**row, outcome="self_apply_started", critical=True)
        )
    except Exception:  # noqa: BLE001 - an unrecorded change is left to the owner's card
        logger.warning("a Bot's own change could not be recorded; leaving it as a card")
        return None
    if rec["status"] != cards.STATUS_PENDING or rec.get("inflight"):
        # The owner acted on the card during the audit write: it is theirs.
        await _not_applied(row, "owner_acted")
        return None
    revert = store.snapshot(rec)
    try:
        # The revision the Bot's proposal produced: an owner's edit since then is
        # refused here (``stale_revision``) and the card stays theirs.
        admitted = store.begin_step(
            rec, revision=public.get("revision"), op=catalog.OP_APPLY, index=0
        )
    except cards.CardError:
        await _not_applied(row, "card_busy")
        return None
    if admitted.get("replay") or not isinstance(admitted.get("step"), dict):
        # Nothing was admitted (the card is already past its Apply): never restore
        # a snapshot over what the owner did with it.
        await _not_applied(row, "owner_acted")
        return None

    async def back_to_card(code: str) -> None:
        # Nothing was written: the card waits for the owner as it would have.
        # Persist-before-you-publish: the pending card is on disk before memory shows
        # it, so no owner press acts on a pending state that was never saved.
        try:
            await store.save_restored(rec, revert)
        except cards.CardError:
            # Disk and memory both still hold the admission, so nobody reads the
            # card as pending. The Bot hears it (:class:`_CardUnsaved`).
            logger.warning("card %s could not be saved back as pending", rec["id"])
            await _not_applied(row, code)
            raise _CardUnsaved(rec["id"]) from None
        # Owner views were told it runs: they hear it waits for them again.
        await card_routes.send_card_update(state, store.public(rec))
        await _not_applied(row, code)

    try:
        # The same check the card hook makes before an Apply's first write.
        current = await cards.read_state(kind, rec["params"], [], state=state, app=request.app)
        if not card_routes.unchanged_since_preview(rec, current):
            await back_to_card("changed_since_preview")
            return None
        # Persist-before-you-publish: the admission is on disk before the write,
        # and every owner view learns it runs, so none offers a press over it.
        await store.flush(strict=True)
        await card_routes.send_card_update(state, store.public(rec))
    except (cards.CardError, catalog.CardCatalogError) as exc:
        await back_to_card(exc.code)
        return None
    # The owner may have taken the permission back, or the policy turned it off,
    # while this card was raised and audited: read both again just before the write.
    try:
        allowed = await asyncio.to_thread(_listed_now, member, request_name) and (
            await asyncio.to_thread(policy_permits, sk, member)
        )
    except Exception:
        await back_to_card("config_unreadable")
        return None
    if not allowed:
        await back_to_card("not_allowed_now")
        return None
    body = (admitted.get("step") or {}).get("body")
    try:
        cfg = await asyncio.to_thread(KiroCrewConfig.load)
    except Exception:
        await back_to_card("config_unreadable")
        return None
    if not isinstance(body, dict):
        await back_to_card("invalid_step")
        return None
    try:
        data, replaced, after = await _write_step(
            state, cfg, kind, slug, member, body, request_name, sk, rec
        )
    except _NotAllowedNow:
        await back_to_card("not_allowed_now")
        return None
    except member_goals.GoalError as exc:
        await back_to_card(exc.code)
        return None
    except (member_goals.GoalsUnreadable, OSError):
        logger.warning("a Bot's own goal write failed for %r", slug, exc_info=True)
        await back_to_card("goals_write_failed")
        return None
    except goal_routes.ScheduleFailed:
        await back_to_card("schedule_failed")
        return None
    except BaseException:
        # Cut off after the write may have started: never replayed, never pending.
        await card_routes._settle_cut_off(request, rec)
        raise
    # *after* was read under the write's own lock, so an owner edit saved since never
    # becomes the Undo's baseline. The step's record and the card's completion
    # follow with no await in between: a save another card makes meanwhile never
    # stores this card half-recorded.
    card_routes.record_step_result(
        store, rec, op=catalog.OP_APPLY, index=0, data=data, pre_write=replaced
    )
    rec["self_applied"] = True
    # Only the first step ran (a goal card's Heartbeat step is the owner's), so the
    # card is complete here, with the Undo of exactly that write.
    await card_routes._complete(request, rec, partial=False, after=after)
    unrecorded = await card_routes._publish_committed(request, rec)
    try:
        await asyncio.to_thread(
            lambda: sel().log_tool_invocation(
                **row, outcome="self_applied" if unrecorded is None else "self_applied_unrecorded"
            )
        )
    except Exception:  # noqa: BLE001 - the first row already names the change
        logger.warning("a Bot's own change was made but its second audit row was not written")
    if unrecorded is not None:
        logger.warning("a Bot's own change on card %s could not be saved", rec["id"])
        return {**store.public(rec), "checkpoint_failed": True}
    await card_routes._expire_made(state, rec["slot_key"], kind, rec["params"])
    return store.public(rec)


async def _not_applied(row: dict[str, Any], code: str) -> None:
    """The second row of a change the first row named that went to the owner's card."""
    from kiro_crew.sel import sel

    try:
        await asyncio.to_thread(
            lambda: sel().log_tool_invocation(
                **{**row, "metadata": {**row["metadata"], "left_to_owner": code}},
                outcome="self_apply_declined",
            )
        )
    except Exception:  # noqa: BLE001 - the card is the owner's either way
        logger.warning("a Bot's own change left to its card was not recorded")


async def propose_and_apply(
    request: web.Request,
    slot_key: str,
    sk: str,
    *,
    member: str,
    request_name: str,
    kind: str,
    params: Any,
    reason: Any,
    unattended: bool,
) -> web.Response | None:
    """The card for *request_name*, applied when the owner lets *member* skip it.

    ``None`` when the request is not listed for this Bot or the policy turns self-apply
    off: the caller then proposes the card exactly as it always did.
    """
    if request_name not in SELF_APPLY_REQUESTS or not unattended:
        # A turn the owner sent (asking for a goal to approve, say) keeps its card:
        # the owner is there to press it. Only a turn nobody sent skips it.
        return None
    cfg = await asyncio.to_thread(KiroCrewConfig.load)
    if not listed(cfg, member, request_name):
        return None
    if not await asyncio.to_thread(policy_permits, sk, member):
        return None
    from kiro_crew.dashboard.handlers import change_cards as card_routes
    from kiro_crew.dashboard.handlers.change_cards_propose import propose_in_slot

    if kind == catalog.KIND_CREWMATE_GOAL and isinstance(params, dict):
        # The card's Heartbeat checkbox starts unticked: turning a Heartbeat on spends
        # credits and stays the owner's choice, so the card the gateway applies never
        # shows it ticked, and a card left to the owner lets them tick it.
        params = {**params, "heartbeat": False}
    try:
        public = await propose_in_slot(
            request.app["state"],
            slot_key,
            sk,
            kind=kind,
            params=params,
            reason=reason,
            app=request.app,
        )
    except (card_routes.CardError, catalog.CardCatalogError) as exc:
        return card_routes._refusal(exc)
    try:
        applied = await _apply(
            request,
            public,
            sk=sk,
            member=member,
            request_name=request_name,
            unattended=unattended,
        )
    except _CardUnsaved:
        return _deny(
            503,
            "card_not_returned",
            "The card is in the chat, but Kiro Crew could not hand it back to your owner. "
            "Nothing changed.",
        )
    if applied is None:
        # The card as it stands now: an owner who acted on it meanwhile (declined,
        # applied, edited) is what the Bot hears about, not the first proposal.
        from kiro_crew.dashboard import change_cards as cards

        try:
            store = cards.card_store_for(request.app["state"])
            now = store.public(store.get(public.get("id")))
        except cards.CardError:
            now = public
        return web.json_response({**now, "delivered_clients": public.get("delivered_clients", 0)})
    unrecorded = applied.pop("checkpoint_failed", False) is True
    if applied.get("status") == "undone":
        next_text = UNDONE_NEXT
    elif unrecorded:
        next_text = UNRECORDED_NEXT
    elif not (applied.get("plan") or {}).get("undo"):
        next_text = NO_UNDO_NEXT
    else:
        next_text = APPLIED_NEXT
    if (
        kind == catalog.KIND_CREWMATE_GOAL
        and applied.get("status") == "applied"
        and isinstance(params, dict)
        and await asyncio.to_thread(_heartbeat_unanswered, member)
    ):
        next_text += HEARTBEAT_ASK
    return web.json_response(
        {
            **applied,
            "delivered_clients": public.get("delivered_clients", 0),
            "self_applied": True,
            "next": next_text,
        }
    )
