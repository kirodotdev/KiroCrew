"""A Bot's writing style record: ``GET``, ``PUT`` and ``DELETE /api/members/{slug}/writing-style``.

The one write path of :mod:`kiro_crew.member_writing_style`. Stricter than the Soul's
routes: app tokens are refused, and only the machine owner passes
(``is_host_owner_dashboard_request``), so a Shared Crew teammate who passes the owner
gate is refused too. The request names the exact Bot the slug belongs to, and a slug
two Bots share is refused rather than guessed. A PUT or DELETE makes its whole change in
one hold of the record's write lock: it reads the record it replaces, checks the Bot
again right before the change, and a PUT then reads the roster again and removes the
record only when a clean read shows no Bot holds the slug. No other save or delete in
this process lands inside that hold, so a request that resolved the Bot before a rename
changes nothing and answers ``member_changed``, and a PUT's removal takes only the
record that PUT wrote. When another Bot, or a changed one, holds the slug after the
write, the record stays and the PUT answers ``member_changed``. Each read and write is a
SEL row with the slug and counts, never the text.

When a change puts the record in or out of use, which is what decides whether the
Bot's desk line names ``restyle_as_owner``, the Bot's chat is flagged to re-inject its
member section, so its next turn carries the line or drops it. The record it compares
is the one read in the change's own hold.

Served through :mod:`kiro_crew.dashboard.handlers.members`, which callers and tests
import and patch; this module never imports it. The facade declares it a lazy owner, so
it loads on the first read or write of one of its names, never at gateway start, and a
new name bound here joins that declaration.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from typing import Any, Literal

from aiohttp import web

from kiro_crew import member_writing_style as style_mod
from kiro_crew import members as members_mod
from kiro_crew.config.loader import DEGRADED_WHOLE_CONFIG, KiroCrewConfig
from kiro_crew.dashboard.handlers._shared import require_owner_dashboard_request
from kiro_crew.dashboard.handlers.members_access import (
    _deny_app_caller,
    _member_names_for_slug,
    _sel,
)
from kiro_crew.members import MemberSlugError

_logger = logging.getLogger("kiro_crew.dashboard.handlers.members")


def _refusal(error: str, code: str, status: int = 400) -> web.Response:
    return web.json_response({"error": error, "code": code}, status=status)


def _audit(request: web.Request, operation: str, outcome: str, resources: str) -> None:
    try:
        _sel().log_api_access(
            caller=str(request.get("user") or request.remote or ""),
            operation=operation,
            outcome=outcome,
            source="dashboard",
            resources=resources,
        )
    except Exception:  # pragma: no cover - audit must never change the outcome
        _logger.debug("SEL audit for %s failed", operation, exc_info=True)


async def _gate(request: web.Request, operation: str) -> web.Response | None:
    """The refusal for anyone but the machine owner, or ``None``."""
    denied = await _deny_app_caller(request, "members.writing_style")
    if denied is not None:
        return denied
    owner_denied = await require_owner_dashboard_request(request, operation)
    if owner_denied is not None:
        return owner_denied
    from kiro_crew.dashboard.handlers.source_providers import is_host_owner_dashboard_request

    if not is_host_owner_dashboard_request(request):
        _audit(request, operation, "denied", "not_machine_owner")
        return _refusal(
            "only the machine owner can use a Bot's writing style",
            "machine_owner_only",
            status=403,
        )
    return None


def _slug(request: web.Request) -> str | None:
    slug = request.match_info["slug"]
    try:
        members_mod.validate_slug(slug)
    except MemberSlugError:
        return None
    return slug


def _crew_is_shared_for(request: web.Request) -> bool:
    """Whether the Crew is shared, as the machine owner's request reads it; an error is yes."""
    from kiro_crew.shared_crew.memory_changes import crew_is_shared_strict, writer_principal

    state = request.app["state"]
    try:
        return crew_is_shared_strict(state, writer_principal(request, state, ""))
    except Exception:  # noqa: BLE001 - a mode that cannot be read keeps the switch off
        _logger.debug("writing style: the Crew's sharing mode is unreadable", exc_info=True)
        return True


def _answer(slug: str, style: style_mod.WritingStyle | None, shared: bool) -> dict[str, Any]:
    style = style or style_mod.WritingStyle(enabled=False, profile="", examples=())
    return {
        "slug": slug,
        "enabled": style.enabled,
        "profile": style.profile,
        "examples": list(style.examples),
        "shared": shared,
        "limits": {
            "profile_max_chars": style_mod.PROFILE_MAX_CHARS,
            "examples_max": style_mod.EXAMPLES_MAX,
            "example_min_chars": style_mod.EXAMPLE_MIN_CHARS,
            "example_max_chars": style_mod.EXAMPLE_MAX_CHARS,
        },
    }


async def api_member_writing_style_get(request: web.Request) -> web.Response:
    """GET /api/members/{slug}/writing-style?member=<name> — the Bot's writing style.

    ``member`` (query, REQUIRED) is the exact Bot name, as on the Soul read. No record
    reads as off with no profile. ``shared`` says the Crew is shared, where the switch
    cannot be turned on.
    """
    denied = await _gate(request, "members.writing_style.read")
    if denied is not None:
        return denied
    slug = _slug(request)
    if slug is None:
        return _refusal("invalid member slug", "invalid_member_slug")
    member = request.query.get("member", "")
    if not members_mod.is_dispatchable_member_name(member):
        return _refusal("member query parameter required", "missing_member")
    style = await asyncio.to_thread(style_mod.read_writing_style, slug, member)
    shared = await asyncio.to_thread(_crew_is_shared_for, request)
    _audit(request, "members.writing_style.read", "allowed", f"slug={slug}")
    return web.json_response(_answer(slug, style, shared))


def _agents_are_readable(cfg: KiroCrewConfig) -> bool:
    """Whether this load read the Bot roster without discarding it."""
    return not ({"agents", DEGRADED_WHOLE_CONFIG} & cfg.degraded_sections)


async def _resolve_member(
    request: web.Request, slug: str, member: Any
) -> tuple[str, web.Response | None]:
    """The Bot's member ID and no refusal, or an empty ID and the refusal."""
    if not members_mod.is_dispatchable_member_name(member):
        return "", _refusal("member field required", "missing_member")
    try:
        cfg = await asyncio.to_thread(KiroCrewConfig.load)
    except Exception:  # noqa: BLE001 - an unreadable roster cannot authorize a write
        return "", _refusal("the Bot list could not be read", "config_unreadable", status=503)
    if not _agents_are_readable(cfg):
        return "", _refusal("the Bot list could not be read", "config_unreadable", status=503)
    try:
        if members_mod.member_slug(member, cfg) != slug:
            return "", _refusal("member does not match slug", "member_slug_mismatch")
    except MemberSlugError:
        return "", _refusal("member does not match slug", "member_slug_mismatch")
    if member not in cfg.agents:
        return "", _refusal("no Bot for this slug", "member_not_found", status=404)
    if _member_names_for_slug(cfg, slug) != [member]:
        return "", _refusal(
            "multiple Bots share this slug; the writing style would be ambiguous",
            "writing_style_slug_ambiguous",
            status=409,
        )
    return str(cfg.agents[member].member_id or ""), None


def _member_after_write(
    slug: str, member: str, member_id: str
) -> Literal["same", "gone", "changed", "unreadable"]:
    """What a fresh roster read shows for *slug*, at a write's commit point or after it.

    ``same`` is *member* with *member_id*, alone on the slug. ``gone`` is a clean read
    where no Bot holds the slug. ``changed`` is a clean read where a Bot holds it that
    is not provably that one: a second Bot on the slug, or a renamed or recreated one.
    """
    try:
        cfg = KiroCrewConfig.load()
        if not _agents_are_readable(cfg):
            return "unreadable"
        current = cfg.agents.get(member)
        if (
            current is not None
            and str(current.member_id or "") == member_id
            and _member_names_for_slug(cfg, slug) == [member]
        ):
            return "same"
        # Every row, without the name grammar, as crew removal asks: a name the roster
        # grammar rejects can still be a live Bot.
        for name in cfg.agents:
            try:
                if members_mod.member_slug(name, cfg) == slug:
                    return "changed"
            except MemberSlugError:
                continue
        return "gone"
    except Exception:  # noqa: BLE001 - an unreadable config is not proof of removal
        return "unreadable"


class _BotChanged(Exception):
    """At the commit point the slug belongs to another Bot than the one the request resolved."""

    def __init__(self, found: str) -> None:
        super().__init__(found)
        self.found = found


def _require_bot(
    slug: str, member: str, member_id: str, *, gone_ok: bool = False
) -> Callable[[], None]:
    """The guard a record change runs under the write lock: the Bot still holds *slug*.

    Under that lock no other save or delete of the record can land between the check
    and the change, so a request that resolved the Bot before a rename cannot replace
    or remove a record saved after it.
    """

    def guard() -> None:
        found = _member_after_write(slug, member, member_id)
        if found != "same" and not (gone_ok and found == "gone"):
            raise _BotChanged(found)

    return guard


def _in_use(slug: str, member: str) -> bool:
    style = style_mod.read_writing_style(slug, member)
    return style is not None and style.in_use


def _write_for_existing_member(
    slug: str, member: str, member_id: str, style: style_mod.WritingStyle
) -> tuple[Literal["same", "gone", "changed", "unreadable"], bool]:
    """Write *style* while the Bot still holds *slug*, then read the roster again.

    One hold of the record's write lock covers the read of the record it replaces, the
    Bot check, the write, the roster read after it and the removal that read calls for,
    so no other save or delete lands between what it read and what it changed. Returns
    what that roster read showed and whether the replaced record was in use. Raises
    :class:`_BotChanged` when nothing was written. A record it wrote is removed only
    when a clean read shows no Bot holds *slug*.
    """
    guard = _require_bot(slug, member, member_id)
    with style_mod.writing_style_locked():
        before = _in_use(slug, member)
        try:
            style_mod.write_writing_style(slug, member=member, style=style, guard=guard)
        except OSError:
            if _member_after_write(slug, member, member_id) == "gone":
                style_mod.delete_writing_style(slug)
            raise
        found = _member_after_write(slug, member, member_id)
        if found == "gone":
            style_mod.delete_writing_style(slug)
    return found, before


def _delete_for_member(slug: str, member: str, member_id: str) -> tuple[bool, bool]:
    """Delete the record while the Bot holds *slug*, or no Bot does; whether one was there.

    Also returns whether the record was in use, read in the same hold of the write lock
    as the delete. Raises :class:`_BotChanged` when nothing was deleted.
    """
    # A record no Bot holds any more is the owner's to delete, so only a changed or an
    # unreadable roster stops it.
    guard = _require_bot(slug, member, member_id, gone_ok=True)
    with style_mod.writing_style_locked():
        before = _in_use(slug, member)
        return style_mod.delete_writing_style(slug, guard=guard), before


def _change_refused(request: web.Request, operation: str, slug: str, found: str) -> web.Response:
    """The answer when the commit-point check found the Bot gone, changed or unreadable."""
    _audit(request, operation, "denied", f"slug={slug} member_{found}")
    if found == "gone":
        return _refusal("no Bot for this slug", "member_not_found", status=404)
    if found == "changed":
        return _refusal(
            "the Bot list changed before the change was made; nothing changed, so check "
            "the Bot and try again",
            "member_changed",
            status=409,
        )
    return _refusal("the Bot list could not be read", "config_unreadable", status=503)


async def _refresh_desk_line(request: web.Request, slug: str) -> None:
    """Flag the Bot's own chat to re-inject its member section, desk line included.

    Best-effort: the write has landed, and the Bot's next session reads the record
    anyway. The binding read is file and config IO, and the flag's session-map copy
    waits on the map's lock, which a worker can hold across a whole-map write, so
    both run off the loop.
    """
    try:
        binding = await asyncio.to_thread(members_mod.read_dm_binding, slug)
        if binding is None:
            return
        await asyncio.to_thread(
            request.app["state"].sessions.mark_needs_reinjection,
            members_mod.member_thread_session_alias(slug, binding.get("memory_store", "")),
        )
    except Exception:
        _logger.debug(
            "could not refresh the Bot's desk line after a writing style change", exc_info=True
        )


async def api_member_writing_style_put(request: web.Request) -> web.Response:
    """PUT /api/members/{slug}/writing-style — write a Bot's writing style.

    Body ``{"member": <exact name>, "enabled": <bool>, "profile": <text>,
    "examples": [<text>, ...]}``. ``profile`` is required (absent is not empty). A
    value outside a cap is refused with 400, never cut. A record that is off with no
    profile and no examples is deleted. Turning the switch on is refused on a Shared
    Crew.
    """
    # Every gate before any input validation, as on the Soul PUT: a caller who is not
    # the machine owner gets a uniform refusal, never a 400 that tells which slugs
    # validate.
    denied = await _gate(request, "members.writing_style.write")
    if denied is not None:
        return denied
    slug = _slug(request)
    if slug is None:
        return _refusal("invalid member slug", "invalid_member_slug")
    try:
        body = await request.json()
    except Exception:
        return _refusal("invalid JSON body", "invalid_json")
    if not isinstance(body, dict):
        return _refusal("invalid JSON body", "invalid_json")
    member = body.get("member", "")
    if not members_mod.is_dispatchable_member_name(member):
        return _refusal("member field required", "missing_member")
    try:
        style = style_mod.validate(body)
    except style_mod.WritingStyleInvalid as exc:
        return _refusal(str(exc), exc.code)
    member_id, refused = await _resolve_member(request, slug, member)
    if refused is not None:
        return refused
    if style.enabled and await asyncio.to_thread(_crew_is_shared_for, request):
        return _refusal(
            "writing style works only on a Crew one person uses",
            "writing_style_shared",
            status=409,
        )
    try:
        # Marked on the event loop, around the whole thread hop: a rewrite's check on
        # the loop sees the change before its file I/O starts and until after it ends.
        with style_mod.writing_style_change(slug):
            found, before = await asyncio.to_thread(
                _write_for_existing_member, slug, member, member_id, style
            )
    except _BotChanged as changed:
        return _change_refused(request, "members.writing_style.write", slug, changed.found)
    except OSError:
        _logger.warning("writing style write failed for %r", slug)
        return _refusal("could not save the writing style", "writing_style_write_failed", 500)
    if found == "gone":
        _audit(request, "members.writing_style.write", "denied", f"slug={slug} member_not_found")
        return _refusal("no Bot for this slug", "member_not_found", status=404)
    _audit(
        request,
        "members.writing_style.write",
        "allowed",
        f"slug={slug} enabled={style.enabled} profile_chars={len(style.profile)} "
        f"examples={len(style.examples)}" + (" member_changed" if found == "changed" else ""),
    )
    if style.in_use != before:
        await _refresh_desk_line(request, slug)
    if found == "changed":
        return _refusal(
            "the Bot list changed during the save; the writing style was kept, so check it",
            "member_changed",
            status=409,
        )
    return web.json_response({"slug": slug, "ok": True})


async def api_member_writing_style_delete(request: web.Request) -> web.Response:
    """DELETE /api/members/{slug}/writing-style?member=<name> — remove the record.

    The switch, the profile and the examples go together. Deleting a record that is
    not there answers ``removed: false``.
    """
    denied = await _gate(request, "members.writing_style.delete")
    if denied is not None:
        return denied
    slug = _slug(request)
    if slug is None:
        return _refusal("invalid member slug", "invalid_member_slug")
    member = request.query.get("member", "")
    member_id, refused = await _resolve_member(request, slug, member)
    if refused is not None:
        return refused
    try:
        with style_mod.writing_style_change(slug):
            removed, before = await asyncio.to_thread(_delete_for_member, slug, member, member_id)
    except _BotChanged as changed:
        return _change_refused(request, "members.writing_style.delete", slug, changed.found)
    except OSError:
        _logger.warning("writing style delete failed for %r", slug)
        return _refusal("could not delete the writing style", "writing_style_write_failed", 500)
    _audit(request, "members.writing_style.delete", "allowed", f"slug={slug} removed={removed}")
    if before:
        await _refresh_desk_line(request, slug)
    return web.json_response({"slug": slug, "ok": True, "removed": removed})
