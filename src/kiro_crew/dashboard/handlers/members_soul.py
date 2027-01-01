"""A Bot's own Soul: ``GET`` and ``PUT /api/members/{slug}/soul``.

The owner-gated read and the one write path for the Soul layer
(:func:`kiro_crew.members.write_member_soul`): the values the Bot chooses by where
its rules leave it a choice. Same gates as the
permanent rules (:mod:`kiro_crew.dashboard.handlers.members_rules`): app tokens
are refused, only the owner reads or writes, the body names the exact Bot the slug
belongs to, and a slug two Bots share is refused rather than guessed.

Served through :mod:`kiro_crew.dashboard.handlers.members`, which callers and tests
import and patch; this module never imports it.
"""

from __future__ import annotations

import asyncio
import logging

from aiohttp import web

from kiro_crew import members as members_mod
from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.dashboard.handlers._shared import require_owner_dashboard_request
from kiro_crew.dashboard.handlers.members_access import (
    _deny_app_caller,
    _member_names_for_slug,
    _sel,
)
from kiro_crew.dashboard.state import DashboardState
from kiro_crew.members import MemberSlugError

_soul_logger = logging.getLogger("kiro_crew.dashboard.handlers.members")


def _soul_refusal(error: str, code: str, status: int = 400) -> web.Response:
    return web.json_response({"error": error, "code": code}, status=status)


def _soul_audit(request: web.Request, operation: str, slug: str) -> None:
    try:
        _sel().log_api_access(
            caller=request.remote or "",
            operation=operation,
            outcome="allowed",
            source="dashboard",
            resources=f"slug={slug}",
        )
    except Exception:  # pragma: no cover - audit must never change the outcome
        _soul_logger.debug("SEL audit for %s failed", operation, exc_info=True)


async def api_member_soul_get(request: web.Request) -> web.Response:
    """GET /api/members/{slug}/soul?member=<name> — the Bot's own Soul.

    ``member`` (query, REQUIRED) is the exact Bot name, as on the rules read: the
    slug is lossy, and the name-scoped read keeps a colliding slug from showing
    another Bot's Soul. No Soul reads as ``{"soul": "", "enabled": null}``.
    ``enabled`` is the owner's Focus switch, ``null`` when never set, which then
    takes ``enabled_default``; ``default_soul`` is the default Focus, which a Bot
    with its switch on and no text of its own follows.
    """
    denied = await _deny_app_caller(request, "members.soul")
    if denied is not None:
        return denied
    owner_denied = await require_owner_dashboard_request(request, "members.soul.read")
    if owner_denied is not None:
        return owner_denied
    slug = request.match_info["slug"]
    try:
        members_mod.validate_slug(slug)
    except MemberSlugError:
        return _soul_refusal("invalid member slug", "invalid_member_slug")
    member = request.query.get("member", "")
    if not members_mod.is_dispatchable_member_name(member):
        return _soul_refusal("member query parameter required", "missing_member")
    from kiro_crew.context_assembly.member import FOCUS_ON_WHEN_UNSET, default_member_soul

    soul, enabled = await asyncio.to_thread(members_mod.read_member_soul, slug, member)
    _soul_audit(request, "members.soul.read", slug)
    return web.json_response(
        {
            "slug": slug,
            "soul": soul,
            "enabled": enabled,
            "enabled_default": FOCUS_ON_WHEN_UNSET,
            "default_soul": default_member_soul(),
            "max_chars": members_mod.MEMBER_SOUL_MAX_CHARS,
        }
    )


async def api_member_soul_put(request: web.Request) -> web.Response:
    """PUT /api/members/{slug}/soul — write a Bot's own Soul.

    Body ``{"member": <exact name>, "soul": <text>, "enabled": <bool or null>}``.
    ``soul`` is required (absent is not empty); ``""`` with no ``enabled`` choice
    clears the Soul, and the Bot reads its folder's ``SOUL.md`` again. Over-cap text is refused
    with 400, never cut. A body with no ``enabled`` key (a client that predates the
    switch) keeps the stored switch, empty text included, so it never turns an
    explicit off back into the default. A ``voice`` field, which such a client still
    sends, is ignored: a Focus never sets how the Bot talks.
    """
    denied = await _deny_app_caller(request, "members.soul")
    if denied is not None:
        return denied
    # Owner gate before any input validation, as on the rules PUT: a non-owner
    # gets a uniform 401/403, never a 400 that tells which slugs validate.
    owner_denied = await require_owner_dashboard_request(request, "members.soul.write")
    if owner_denied is not None:
        return owner_denied
    slug = request.match_info["slug"]
    try:
        members_mod.validate_slug(slug)
    except MemberSlugError:
        return _soul_refusal("invalid member slug", "invalid_member_slug")
    try:
        body = await request.json()
    except Exception:
        return _soul_refusal("invalid JSON body", "invalid_json")
    if not isinstance(body, dict):
        return _soul_refusal("invalid JSON body", "invalid_json")
    member = body.get("member", "")
    if not members_mod.is_dispatchable_member_name(member):
        return _soul_refusal("member field required", "missing_member")
    if "soul" not in body:
        return _soul_refusal("soul field required", "missing_soul")
    soul = body["soul"]
    # null: the owner made no choice, and the shipped default decides. Absent: a
    # client that predates the switch. It keeps the stored switch, and is refused
    # if that switch changes before the write.
    keep_enabled = "enabled" not in body
    if keep_enabled:
        _stored_text, enabled = await asyncio.to_thread(members_mod.read_member_soul, slug, member)
    else:
        enabled = body.get("enabled")
    if not isinstance(soul, str):
        return _soul_refusal("soul must be a string", "invalid_soul")
    if enabled is not None and not isinstance(enabled, bool):
        return _soul_refusal("enabled must be true, false or null", "invalid_enabled")
    if len(soul) > members_mod.MEMBER_SOUL_MAX_CHARS:
        return _soul_refusal(
            f"soul exceeds {members_mod.MEMBER_SOUL_MAX_CHARS} characters", "soul_too_long"
        )
    try:
        soul.encode("utf-8")
    except UnicodeEncodeError:
        return _soul_refusal(
            "soul contains characters that cannot be encoded", "soul_not_encodable"
        )
    cfg = await asyncio.to_thread(KiroCrewConfig.load)
    try:
        if members_mod.member_slug(member, cfg) != slug:
            return _soul_refusal("member does not match slug", "member_slug_mismatch")
    except MemberSlugError:
        return _soul_refusal("member does not match slug", "member_slug_mismatch")
    if member not in cfg.agents:
        return _soul_refusal("no Bot for this slug", "member_not_found", status=404)
    if _member_names_for_slug(cfg, slug) != [member]:
        return _soul_refusal(
            "multiple Bots share this slug; the Focus would be ambiguous",
            "soul_slug_ambiguous",
            status=409,
        )
    from kiro_crew.config.loader import resolve_agent_bindings
    from kiro_crew.member_essential_context import MemberEssentialContextError

    def validate_essentials() -> None:
        bindings = resolve_agent_bindings(cfg, member)
        record = cfg.memory_stores.get(bindings.memory_store_name)
        if record is None or record.memory_version != 2 or not record.owner_member:
            return
        state: DashboardState = request.app["state"]
        builder = state.context_builder
        if builder is None:
            raise MemberEssentialContextError("The member context cannot be validated right now")
        builder._build_v2_essentials(
            bindings.memory_store_name,
            member=record.owner_member_id,
            project=str(bindings.workspace_dir),
            # An empty override dict makes this the validator pass: the largest
            # envelope any harness can build, as a profile save measures.
            profile_overrides={},
            soul_override=(soul.strip(), enabled),
        )

    try:
        await asyncio.to_thread(validate_essentials)
    except MemberEssentialContextError as exc:
        return _soul_refusal(str(exc), "essential_context_invalid")
    try:
        await asyncio.to_thread(
            members_mod.write_member_soul,
            slug,
            member=member,
            text=soul,
            enabled=enabled,
            keep_enabled=keep_enabled,
        )
    except members_mod.MemberSoulChanged:
        return _soul_refusal(
            "the Focus switch changed while saving; reload and save again",
            "soul_changed",
            status=409,
        )
    except ValueError:
        return _soul_refusal(
            f"soul exceeds {members_mod.MEMBER_SOUL_MAX_CHARS} characters", "soul_too_long"
        )
    except OSError:
        _soul_logger.warning("member soul write failed for %r", slug, exc_info=True)
        return _soul_refusal("could not save the Focus", "soul_write_failed", status=500)
    _soul_audit(request, "members.soul.write", slug)
    # A warm thread injected its member section at session start; flag it so the
    # next turn re-injects the section with the new Soul. A no-op when no session
    # is warm.
    try:
        state: DashboardState = request.app["state"]
        binding = await asyncio.to_thread(members_mod.read_dm_binding, slug)
        if binding is not None:
            state.sessions.mark_needs_reinjection(
                members_mod.member_thread_session_alias(slug, binding.get("memory_store", ""))
            )
    except Exception:
        # Best-effort: the write landed, and a cold session reads the new Soul.
        _soul_logger.debug("could not flag member session for reinjection", exc_info=True)
    return web.json_response({"slug": slug, "ok": True})
