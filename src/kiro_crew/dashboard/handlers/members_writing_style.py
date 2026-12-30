"""A Bot's writing style record: ``GET``, ``PUT`` and ``DELETE /api/members/{slug}/writing-style``.

The one write path of :mod:`kiro_crew.member_writing_style`. Stricter than the Soul's
routes: app tokens are refused, and only the machine owner passes, since the
``members.writing_style`` row of ``shared_crew.teammate_rules.OWNER_RULES`` holds every
method of these routes for the owner, so a Shared Crew teammate is refused by the teammate
gate and by the owner gate. The request names the exact Bot the slug belongs to, and a slug
two Bots share is refused rather than guessed. A PUT or DELETE makes its whole change in
one hold of the record's write lock: right before the change it checks the Bot again
and reads the record it replaces, and a PUT then reads the roster again and removes the
record only when a clean read shows no Bot holds the slug. No other save or delete in
this process lands inside that hold, so a request that resolved the Bot before a rename
changes nothing and answers ``member_changed``, and a PUT's removal takes only the
record that PUT wrote. When another Bot, or a changed one, holds the slug after the
write, the record stays and the PUT answers ``member_changed``. The GET hands out the
record's revision
(:func:`kiro_crew.member_writing_style.read_writing_style_with_revision`), and a PUT or
DELETE sends back the one its page read. The check in that hold reads the record as the
GET does and compares that revision, so a change made from an older read, such as a
second tab's, changes nothing and answers ``stale_revision`` with the current one, and a
record the GET refuses changes nothing and answers ``writing_style_unreadable``. Each
read and write is a SEL row with the slug and counts, never the text.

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
from typing import Any, Literal

from aiohttp import web

from kiro_crew import member_writing_style as style_mod
from kiro_crew import members as members_mod
from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.dashboard.handlers._shared import require_owner_dashboard_request
from kiro_crew.dashboard.handlers.members_access import (
    _deny_app_caller,
    _sel,
)
from kiro_crew.members import MemberSlugError

_logger = logging.getLogger("kiro_crew.dashboard.handlers.members")


def _refusal(error: str, code: str, status: int = 400) -> web.Response:
    return web.json_response({"error": error, "code": code}, status=status)


async def _audit(request: web.Request, operation: str, outcome: str, resources: str) -> None:
    caller = str(request.get("user") or request.remote or "")

    def write() -> None:
        try:
            _sel().log_api_access(
                caller=caller,
                operation=operation,
                outcome=outcome,
                source="dashboard",
                resources=resources,
            )
        except Exception:  # pragma: no cover - audit must never change the outcome
            _logger.debug("SEL audit for %s failed", operation, exc_info=True)

    from kiro_crew.sel import sel_is_warm

    # A warm log only enqueues. A cold one retries its start, with file reads, on the
    # first write, so that write goes through a thread, off the event loop.
    if sel_is_warm():
        write()
    else:
        await asyncio.to_thread(write)


async def _gate(request: web.Request, operation: str) -> web.Response | None:
    """The refusal for anyone but the machine owner, or ``None``.

    A Shared Crew teammate is held by the ``members.writing_style`` row of
    ``shared_crew.teammate_rules.OWNER_RULES``, which this owner gate reads too.
    """
    denied = await _deny_app_caller(request, "members.writing_style")
    if denied is not None:
        return denied
    return await require_owner_dashboard_request(request, operation)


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


def _answer(
    slug: str, style: style_mod.WritingStyle | None, shared: bool, revision: str
) -> dict[str, Any]:
    style = style or style_mod.WritingStyle(enabled=False, profile="", examples=())
    return {
        "slug": slug,
        "revision": revision,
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
    reads as off with no profile. A record that exists and cannot be read answers 503
    ``writing_style_unreadable``, so the editor shows no blank form to save over it.
    ``shared`` says the Crew is shared, where the switch cannot be turned on.
    ``revision`` is the stored record's (``""`` with none), which a PUT or DELETE sends back.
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
    try:
        style, revision = await asyncio.to_thread(
            style_mod.read_writing_style_with_revision, slug, member
        )
    except style_mod.WritingStyleUnreadable:
        _logger.warning("writing style for %r cannot be read", slug)
        return _refusal(
            "could not read the saved writing style", "writing_style_unreadable", status=503
        )
    shared = await asyncio.to_thread(_crew_is_shared_for, request)
    await _audit(request, "members.writing_style.read", "allowed", f"slug={slug}")
    return web.json_response(_answer(slug, style, shared, revision))


def _agents_are_readable(cfg: KiroCrewConfig) -> bool:
    """Whether this load read the Bot roster without discarding it.

    Judged from this load's own markers (``bot_rows_unreadable``), never the
    process-wide one an earlier unreadable file leaves, so a repaired file is read again.
    """
    from kiro_crew.dashboard.slot_ownership import bot_rows_unreadable

    return not bot_rows_unreadable(cfg)


def _names_on_slug(cfg: KiroCrewConfig, slug: str) -> list[str]:
    """Every roster row on *slug*, without the name grammar, as crew removal asks.

    A name the roster grammar rejects can still be a live Bot, so a check that skipped
    it would let another Bot on the slug replace or remove that Bot's record.
    """
    names: list[str] = []
    for name in cfg.agents:
        try:
            if members_mod.member_slug(name, cfg) == slug:
                names.append(name)
        except MemberSlugError:
            continue
    return names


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
    if _names_on_slug(cfg, slug) != [member]:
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
        on_slug = _names_on_slug(cfg, slug)
        if (
            current is not None
            and str(current.member_id or "") == member_id
            and on_slug == [member]
        ):
            return "same"
        return "changed" if on_slug else "gone"
    except Exception:  # noqa: BLE001 - an unreadable config is not proof of removal
        return "unreadable"


class _BotChanged(Exception):
    """At the commit point the slug belongs to another Bot than the one the request resolved."""

    def __init__(self, found: str) -> None:
        super().__init__(found)
        self.found = found


class _StaleRevision(Exception):
    """At the commit point the record is not the one the request's page read."""

    def __init__(self, current: str) -> None:
        super().__init__(current)
        self.current = current


class _RecordUnreadable(Exception):
    """At the commit point the record cannot be read the way the owner's GET reads it."""


class _CommitCheck:
    """The check a record change runs under the write lock, right before the change.

    It checks that the Bot still holds *slug*, then reads the record as the owner's GET
    does (:func:`kiro_crew.member_writing_style.read_writing_style_with_revision`) and
    compares its revision with the *revision* the request's page read. Under that lock
    no other save or delete of the record can land between the check and the change, so
    a request that resolved the Bot before a rename, or whose page read an older record,
    cannot replace or remove a record saved after it, and a record the GET refuses is
    never replaced or removed. ``replaced_in_use`` is then whether that record was in use.
    """

    def __init__(
        self, slug: str, member: str, member_id: str, revision: str, *, gone_ok: bool = False
    ) -> None:
        self._slug, self._member, self._member_id = slug, member, member_id
        self._revision, self._gone_ok = revision, gone_ok
        self.replaced_in_use = False

    def __call__(self) -> None:
        found = _member_after_write(self._slug, self._member, self._member_id)
        if found != "same" and not (self._gone_ok and found == "gone"):
            raise _BotChanged(found)
        try:
            style, current = style_mod.read_writing_style_with_revision(self._slug, self._member)
        except style_mod.WritingStyleUnreadable as exc:
            raise _RecordUnreadable() from exc
        if current != self._revision:
            raise _StaleRevision(current)
        self.replaced_in_use = style is not None and style.in_use


def _write_for_existing_member(
    slug: str, member: str, member_id: str, style: style_mod.WritingStyle, revision: str
) -> tuple[Literal["same", "gone", "changed", "unreadable"], bool]:
    """Write *style* while the Bot still holds *slug*, then read the roster again.

    One hold of the record's write lock covers the commit check, which reads the record
    it replaces, the write, the roster read after it and the removal that read calls for,
    so no other save or delete lands between what it read and what it changed. Returns
    what that roster read showed and whether the replaced record was in use. Raises
    :class:`_BotChanged`, :class:`_RecordUnreadable` or :class:`_StaleRevision` when
    nothing was written. A record it wrote is removed only when a clean read shows no Bot
    holds *slug*.
    """
    check = _CommitCheck(slug, member, member_id, revision)
    with style_mod.writing_style_locked():
        try:
            style_mod.write_writing_style(
                slug, member=member, member_id=member_id, style=style, guard=check
            )
        except OSError:
            if _member_after_write(slug, member, member_id) == "gone":
                style_mod.delete_writing_style(slug)
            raise
        found = _member_after_write(slug, member, member_id)
        if found == "gone":
            style_mod.delete_writing_style(slug)
    return found, check.replaced_in_use


def _delete_for_member(slug: str, member: str, member_id: str, revision: str) -> tuple[bool, bool]:
    """Delete the record while the Bot holds *slug*, or no Bot does; whether one was there.

    Also returns whether the record was in use, as the commit check read it in the same
    hold of the write lock as the delete. Raises :class:`_BotChanged`,
    :class:`_RecordUnreadable` or :class:`_StaleRevision` when nothing was deleted.
    """
    # A record no Bot holds any more is the owner's to delete, so only a changed or an
    # unreadable roster stops it.
    check = _CommitCheck(slug, member, member_id, revision, gone_ok=True)
    return style_mod.delete_writing_style(slug, guard=check), check.replaced_in_use


async def _change_refused(
    request: web.Request, operation: str, slug: str, found: str
) -> web.Response:
    """The answer when the commit-point check found the Bot gone, changed or unreadable."""
    await _audit(request, operation, "denied", f"slug={slug} member_{found}")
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


async def _unreadable_refused(request: web.Request, operation: str, slug: str) -> web.Response:
    """The answer when the commit check could not read the record, which stays as it is."""
    _logger.warning("writing style for %r cannot be read", slug)
    await _audit(request, operation, "denied", f"slug={slug} writing_style_unreadable")
    return _refusal(
        "could not read the saved writing style; nothing changed",
        "writing_style_unreadable",
        status=503,
    )


async def _stale_refused(
    request: web.Request, operation: str, slug: str, current: str
) -> web.Response:
    """The answer when the record changed after the request's page read it."""
    await _audit(request, operation, "denied", f"slug={slug} stale_revision")
    return web.json_response(
        {
            "error": "the writing style changed after this page read it; nothing changed",
            "code": "stale_revision",
            "revision": current,
        },
        status=409,
    )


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
    "examples": [<text>, ...], "revision": <the GET's revision>}``. ``profile`` is
    required (absent is not empty). A value outside a cap is refused with 400, never cut.
    A record that is off with no profile and no examples is deleted. Turning the switch
    on is refused on a Shared Crew. A ``revision`` that is not the stored record's
    answers 409 ``stale_revision`` and writes nothing, and a stored record the GET
    cannot read answers 503 ``writing_style_unreadable`` and stays.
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
    if style.enabled and not style.profile.strip():
        # A rewrite needs a profile (WritingStyle.in_use), so the switch saves on only
        # with one. Off, a record without one saves as it is.
        return _refusal("turning the writing style on needs a profile", "profile_required")
    revision = body.get("revision")
    if not isinstance(revision, str):
        return _refusal("revision field required", "revision_required")
    member_id, refused = await _resolve_member(request, slug, member)
    if refused is not None:
        return refused
    if style.enabled and await asyncio.to_thread(_crew_is_shared_for, request):
        await _audit(
            request, "members.writing_style.write", "denied", f"slug={slug} writing_style_shared"
        )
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
                _write_for_existing_member, slug, member, member_id, style, revision
            )
    except _BotChanged as changed:
        return await _change_refused(request, "members.writing_style.write", slug, changed.found)
    except _RecordUnreadable:
        return await _unreadable_refused(request, "members.writing_style.write", slug)
    except _StaleRevision as stale:
        return await _stale_refused(request, "members.writing_style.write", slug, stale.current)
    except OSError:
        _logger.warning("writing style write failed for %r", slug)
        return _refusal("could not save the writing style", "writing_style_write_failed", 500)
    if found == "gone":
        await _audit(
            request, "members.writing_style.write", "denied", f"slug={slug} member_not_found"
        )
        return _refusal("no Bot for this slug", "member_not_found", status=404)
    await _audit(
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
    """DELETE /api/members/{slug}/writing-style?member=<name>&revision=<rev> — remove it.

    The switch, the profile and the examples go together. Deleting a record that is
    not there answers ``removed: false``. ``revision`` is the GET's: one that is not the
    stored record's answers 409 ``stale_revision`` and deletes nothing, and a stored
    record the GET cannot read answers 503 ``writing_style_unreadable`` and stays.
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
    revision = request.query.get("revision")
    if revision is None:
        return _refusal("revision query parameter required", "revision_required")
    try:
        with style_mod.writing_style_change(slug):
            removed, before = await asyncio.to_thread(
                _delete_for_member, slug, member, member_id, revision
            )
    except _BotChanged as changed:
        return await _change_refused(request, "members.writing_style.delete", slug, changed.found)
    except _RecordUnreadable:
        return await _unreadable_refused(request, "members.writing_style.delete", slug)
    except _StaleRevision as stale:
        return await _stale_refused(request, "members.writing_style.delete", slug, stale.current)
    except OSError:
        _logger.warning("writing style delete failed for %r", slug)
        return _refusal("could not delete the writing style", "writing_style_write_failed", 500)
    await _audit(
        request, "members.writing_style.delete", "allowed", f"slug={slug} removed={removed}"
    )
    if before:
        await _refresh_desk_line(request, slug)
    return web.json_response({"slug": slug, "ok": True, "removed": removed})
