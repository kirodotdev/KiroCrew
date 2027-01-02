"""API handlers for multi-provider skill discovery.

Provides ``/api/skills/-/discover`` (search) and extends the existing
``/api/skills/-/install`` to support provider-based installation.

The provider registry carries the built-in catalog plus any providers the
composed edition contributes (``SkillDiscoveryProvider`` seam), each admitted
through the same discovery policy.
"""

from __future__ import annotations

import asyncio
import errno
import hashlib
import json
import logging
import os
import re
import secrets
import shutil
import stat
import threading
from pathlib import Path

from aiohttp import web

from kiro_crew import edition, platform_compat
from kiro_crew.atomic_write import rename_with_retry
from kiro_crew.constants import WINDOWS_DEVICE_STEMS
from kiro_crew.dashboard.handlers._shared import _get_skills
from kiro_crew.discovery_featured import featured_entries
from kiro_crew.extension_governance import extensions_off, skill_package_denied
from kiro_crew.external_text import redact_external_text as _redact_external
from kiro_crew.frontmatter import SKILL_LOADER, parse_frontmatter
from kiro_crew.security import redact, redact_credentials, redact_exfiltration_urls
from kiro_crew.sel import sel as _sel
from kiro_crew.skill_providers.base import (
    INSTALL_RECORD,
    ProviderRegistry,
    SkillProvider,
    SkillProviderError,
    SkillSearchResponse,
    SkillSearchResult,
    provider_available,
)
from kiro_crew.skill_providers.skillsh import SkillsShConfig, SkillsShProvider
from kiro_crew.skills import SkillsLoader
from kiro_crew.skills import skills_dir as _skills_dir
from kiro_crew.skills_body_reads import _decode_skill_text

from .prompts import _deny_non_owner_skill_operation, api_skills

logger = logging.getLogger(__name__)

# Cap on a provider's reason before it reaches the dashboard. The reason is
# provider-authored text, so it is scrubbed AND bounded: one sentence fits easily,
# and a provider cannot use the field to push a page of text into the UI.
_MAX_REASON_CHARS = 300

# HTTP status for an install the provider refused or could not serve: the
# upstream did not give us the skill, whatever its reason.
_REASON_STATUS = 502


def _safe_reason(message: object) -> str:
    """A provider's reason, scrubbed and capped for the dashboard.

    Capped AFTER the scrub, for the same reason the preview body is: cutting
    first can split a credential into fragments no redaction pattern matches.
    """
    if not isinstance(message, str):
        return ""
    return _redact_external(message)[:_MAX_REASON_CHARS]


def _bundle_sha256(bundle: list[tuple[str, str]]) -> str:
    """sha256 over a bundle's (path, contents) pairs in served order; json escapes any text."""
    pairs = [[path, text] for path, text in bundle]
    return hashlib.sha256(json.dumps(pairs).encode("ascii")).hexdigest()


# Slug validation for skill installation (filesystem safety).
_SAFE_SLUG_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9._-]{0,127}$")

# The GitHub provider's identity, spelled out so the discovery policy can be
# consulted BEFORE the module is imported (see ``_build_registry``). Pinned against
# the provider's own ``name``/``api_base`` by a test, so this cannot drift into
# gating one identity while registering another.
_GITHUB_NAME = "github"
_GITHUB_API_BASE = "https://api.github.com"


def _build_registry() -> ProviderRegistry:
    """Build the provider registry with all available providers.

    Called once at handler setup time. Providers check their own
    availability dynamically (config flags, auth state, etc.).

    A provider the composed ``discovery`` policy refuses is never registered, so a
    managed deployment that must source installable content only from its own
    registry sees no rows from it and has no install path left to gate. The public
    default admits everything.
    """
    registry = ProviderRegistry()

    # skills.sh — public API, no auth. Registered unless the discovery policy
    # refuses it. The provider is asked for its OWN name and base URL rather than
    # passing literals, so an allowlist is written against the same identity the
    # provider reports everywhere else.
    from kiro_crew.dashboard.handlers._shared import admits_registry

    skillsh = SkillsShProvider(SkillsShConfig(enabled=True))
    if admits_registry("skill", skillsh.name, skillsh.api_base):
        registry.register(skillsh)

    # GitHub repositories -- the user's own skills, addressed as
    # ``owner/repo[@ref][:path]`` rather than searched, and imported pinned to the
    # resolved commit. It is a built-in for the same reason skills.sh is: a provider
    # registered here inherits the human-only install gate, the bundle writer's
    # containment checks and the discovery policy, none of which an independent
    # import path would.
    #
    # Imported INSIDE the policy check, not at module scope: a deployment whose
    # discovery policy refuses GitHub then never imports the module at all, so an
    # optional subsystem costs a refused deployment nothing on the gateway's import
    # path. The identity handed to the gate is spelled here rather than read off an
    # instance, because reading it would require the import this defers;
    # ``test_the_gated_identity_matches_the_provider`` pins both literals against
    # the provider's own values so they cannot drift.
    if admits_registry("skill", _GITHUB_NAME, _GITHUB_API_BASE):
        from kiro_crew.skill_providers.github import GitHubRepoProvider

        registry.register(GitHubRepoProvider(), name=_GITHUB_NAME)

    # Edition-contributed providers (CPP seam). Each passes through the same
    # discovery-policy gate as the built-in provider, so a managed allowlist
    # applies uniformly regardless of which edition supplied a provider. Read
    # fail-closed: an adapter failure yields no extra providers rather than
    # breaking discovery for the built-in catalog. Deferred import so this
    # module never imports the platform package at module load.
    from kiro_crew.platform.context import current_context, safe_context_call

    extras: list[SkillProvider] = safe_context_call(
        lambda: list(current_context().skill_discovery.skill_providers()),
        fallback_factory=list,
        log_message="edition skill_providers lookup failed; using none",
    )
    for provider in extras:
        try:
            name = str(provider.name)
            # ``api_base`` is the identity an allowlist is written against; a
            # provider that exposes none is gated on an empty base rather than
            # skipped, so a deny policy still sees it.
            api_base = str(getattr(provider, "api_base", "") or "")
            # The name becomes the first path segment of an installed skill's
            # key (``<provider>/<slug>`` under the skills root), so it must
            # satisfy the same separator-free shape the install handler demands
            # of the slug — otherwise a path-like name could resolve outside
            # the skills root.
            if not _SAFE_SLUG_RE.fullmatch(name):
                logger.warning("Skipping edition skill provider with unsafe name %r", name)
                continue
            # Structural check: a provider missing part of the protocol (say,
            # ``is_available``) would otherwise register fine and then break
            # the aggregate search for every catalog, not just its own rows.
            # Inside the try block deliberately: on Python 3.10/3.11 a
            # runtime-checkable protocol isinstance EXECUTES properties, so a
            # raising property must skip this provider, not crash discovery.
            if not isinstance(provider, SkillProvider):
                logger.warning(
                    "Skipping edition skill provider %r: does not satisfy SkillProvider", name
                )
                continue
        except Exception:
            logger.warning("Skipping malformed edition skill provider", exc_info=True)
            continue
        if registry.get(name) is not None:
            # ADD-only: the built-in catalog wins a name collision, so an
            # edition cannot silently replace an identity the policy admitted.
            logger.warning(
                "Edition skill provider %r collides with a registered provider; skipping",
                name,
            )
            continue
        if admits_registry("skill", name, api_base):
            # Register under the vetted name: ``provider.name`` is a property,
            # and a second read could differ from what the gate checked.
            registry.register(provider, name=name)

    return registry


# Module-level singleton — cheap to build, providers are stateless.
_registry: ProviderRegistry | None = None


def _get_registry() -> ProviderRegistry:
    """Lazy-init the global provider registry."""
    global _registry
    if _registry is None:
        _registry = _build_registry()
    return _registry


def _featured_response(
    registry: ProviderRegistry, provider_filter: str | None, limit: int
) -> SkillSearchResponse:
    """The bundled featured skills, as a search response with no provider calls.

    Only rows whose provider is registered AND available are kept, so a
    discovery policy that refuses a provider also hides its featured rows.
    """
    admitted = set(registry.available_provider_names)
    rows = [
        SkillSearchResult(
            id=e["id"],
            name=e["name"],
            description=e.get("description", ""),
            provider=e["provider"],
            repo_url=e.get("repo_url", ""),
            author=e.get("author", ""),
        )
        for e in featured_entries("skills")
        if e["provider"] in admitted
        and (provider_filter is None or e["provider"] == provider_filter)
    ]
    return SkillSearchResponse(results=rows[:limit], provider_outcomes=[])


async def api_skills_discover(request: web.Request) -> web.Response:
    """GET /api/skills/-/discover?q=<query>[&provider=<name>][&limit=N][&featured=1]

    Multi-provider skill search. Fans out to all available providers
    (or a specific one if ``provider`` param is given) and returns
    merged results with provider badges.

    Response shape:
    {
      "results": [
        {"id": "...", "name": "...", "description": "...", "provider": "skillsh",
         "display_provider": "skills.sh", "repo_url": "...", "author": "...",
         "installed": false, "tags": [...]}
      ],
      "providers": ["skillsh"],
      "provider_outcomes": [{"name": "skillsh", "status": "ok"}]
    }

    An outcome with ``status: "error"`` may also carry ``message`` (the
    provider's reason, scrubbed): the provider could not search, which is not the
    same answer as zero results. ``display_name`` labels the provider for that
    notice. The reason's code stays in the audit log.
    """
    if request.query.get("scope") == "installed":
        # The existing agent-facing READ route also serves local discovery.
        # It reuses the catalog's session/trust gates; no auth path is widened.
        return await api_skills(request)
    query = request.query.get("q", "").strip()
    provider_filter = request.query.get("provider", "").strip() or None
    try:
        # Clamp BOTH ends: an upper-only min() would let limit<=0 through, where
        # merged[:limit] / items[:limit] silently drop results (limit=-1) or
        # return nothing (limit=0), and &limit=-1 would hit the provider URL.
        limit = max(1, min(int(request.query.get("limit", "20")), 50))
    except ValueError:
        limit = 20

    # ``featured=1`` with no query asks for the dialog's starting list.
    # Without the flag an empty query keeps its old empty answer, so no other
    # caller of this route changes behavior.
    featured = not query and request.query.get("featured") == "1"
    if not query and not featured:
        return web.json_response({"results": [], "providers": []})

    registry = await asyncio.to_thread(_get_registry)

    # Mark installed skills so the UI can show an "Installed" badge.
    # list_skills() walks the skills directory synchronously -- offload it.
    state = request.app["state"]
    skills = _get_skills(state)
    all_skills = await asyncio.to_thread(skills.list_skills)
    local_keys = {s["key"] for s in all_skills}

    if featured:
        search_response = await asyncio.to_thread(
            _featured_response, registry, provider_filter, limit
        )
    else:
        search_response = await registry.search_with_outcomes(
            query, provider=provider_filter, limit=limit
        )

    # Resolve installed state and build response items.
    registered_names = set(registry.provider_names)
    items = []
    for r in search_response.results:
        # A result's ``provider`` field is provider-supplied data. Only a
        # vetted registration identity may pass through verbatim — anything
        # else is blanked, so a row cannot render an arbitrary provenance
        # string (installing it would 404 on the unknown provider anyway).
        provider_id = (
            r.provider if isinstance(r.provider, str) and r.provider in registered_names else ""
        )
        # Check if a skill with a matching provider/slug key is already installed.
        # Use exact key match only — no suffix matching to avoid false positives
        # (e.g. "my-team/docker" matching a remote "docker" skill).
        # Same derivation the install path uses, or the badge would point at a
        # different key than installing would create.
        provider = registry.get(provider_id)
        slug = _install_slug(provider, r.id, r.id or r.name)
        expected_key = f"{provider_id}/{slug}" if slug and provider_id else ""
        legacy = _legacy_slug(provider, r.id)
        own = bool(r.installed or (expected_key and expected_key in local_keys))
        # Installed only under its earlier key: Reinstall writes a new copy beside it.
        earlier_key = f"{provider_id}/{legacy}" if legacy and not own else ""
        if earlier_key not in local_keys:
            earlier_key = ""
        installed = own or bool(earlier_key)
        # All provider-sourced fields are attacker-controllable -- redact
        # before surfacing. Benign ids (owner/repo/slug) pass unchanged;
        # an id that trips the credential/exfiltration scanners would only
        # break install for that (malicious) entry, which is acceptable.
        items.append(
            {
                "id": _redact_external(r.id),
                "name": _redact_external(r.name),
                "description": _redact_external(r.description),
                "provider": provider_id,
                "display_provider": _display_name(registry, provider_id),
                "repo_url": _redact_external(r.repo_url),
                "author": _redact_external(r.author),
                "installed": installed,
                # Defense-in-depth: providers should hand back a list[str] (see
                # SkillsShProvider.search), but a non-list/None or non-string tag
                # from any provider must not TypeError here and 500 the whole
                # search response for every provider.
                "tags": [
                    _redact_external(t)
                    for t in (r.tags if isinstance(r.tags, list) else [])
                    if isinstance(t, str)
                ],
                "installs": r.installs,
                **({"earlier_key": _redact_external(earlier_key)} if earlier_key else {}),
            }
        )

    active_providers = await asyncio.to_thread(lambda: registry.available_provider_names)
    provider_outcomes = []
    for outcome in search_response.provider_outcomes:
        entry = {
            "name": _redact_external(outcome.name),
            "display_name": _display_name(registry, outcome.name),
            "status": outcome.status,
        }
        reason = _safe_reason(outcome.message)
        if reason:
            entry["message"] = reason
        provider_outcomes.append(entry)
    failed_provider_count = sum(outcome["status"] != "ok" for outcome in provider_outcomes)
    # The machine code of each explained failure goes to the audit log, not the
    # wire: an operator can count rate limits without parsing the user's prose.
    failure_codes = ",".join(
        f"{outcome.name}:{outcome.code}"
        for outcome in search_response.provider_outcomes
        if outcome.code
    )

    # The featured list reads a bundled file and calls no provider: nothing to audit.
    if not featured:
        _sel().log_tool_invocation(
            session_key=request.get("session_key", "dashboard"),
            tool_name="discover_skills",
            tool_kind="skill_provider_search",
            outcome="success",
            metadata={
                "query": query,
                "provider_filter": provider_filter or "all",
                "result_count": str(len(items)),
                "failed_provider_count": str(failed_provider_count),
                **({"failure_codes": failure_codes} if failure_codes else {}),
            },
        )
    return web.json_response(
        {
            "results": items,
            "providers": active_providers,
            "provider_outcomes": provider_outcomes,
        }
    )


class _InstallRefused(Exception):
    """A governance refusal raised from inside the bundle write, before the publish."""


class _OverwriteRefused(Exception):
    """The folder at the key holds another skill when the publish comes to replace it."""


# Held by every bundle install's publish, from asking which skill the folder at the key holds
# to the publish itself, so an install that published there during another install's
# fetch is seen before the folder is moved aside.
_PUBLISH_LOCK = threading.Lock()


def _skill_name(raw: bytes, catalog_key: str) -> str:
    """One skill's name as the loader reads it: frontmatter ``name``, else its
    catalog key (``<provider>/<slug>[/<folder>...]``, ``listing.py``)."""
    meta = SkillsLoader._parse_frontmatter_text(_decode_skill_text(raw, strict=False))
    return str(meta.get("name") or "").strip() or catalog_key


def _staged_skill_names(stage: Path, key: str) -> list[str]:
    """The skill names a staged bundle holds, read from what was written.

    Read from the staged tree, not the bundle's own paths, so the names are the ones
    the publish would install: ``./AGENTS.md`` or ``SKILL.md/`` land as plain files,
    and an ``AGENTS.md`` copied to ``SKILL.md`` is read as that copy. Every file
    named ``SKILL.md`` in any case, at any depth, is one skill, named as the loader
    reads it; the top-level one is published as catalog key *key*, a nested one
    under it. Symlinks are skipped (the writer
    writes none). Empty when none is readable.
    """
    names: list[str] = []
    for path in sorted(stage.rglob("*")):
        if path.name.lower() != "skill.md" or path.is_symlink() or not path.is_file():
            continue
        rel = path.relative_to(stage)
        catalog_key = "/".join((key, *rel.parts[:-1]))
        try:
            names.append(_skill_name(path.read_bytes(), catalog_key))
        except OSError:
            names.append("")  # unreadable: skill_package_denied refuses it
    return names


def _install_exists(
    request: web.Request, provider_name: str, conflict_key: str, refused: str
) -> web.Response:
    """The 409 for an install that would replace *conflict_key*, with the audit row."""
    # Permission decision: refuse to clobber an existing install without explicit
    # user consent, or one not recorded as this skill -- audit the denial.
    _sel().log_tool_invocation(
        session_key=request.get("session_key", "dashboard"),
        tool_name="install_skill_from_provider",
        tool_kind="skill_provider_install",
        outcome="denied",
        downstream_service=provider_name,
        resources=f"key={conflict_key}",
        error=refused,
    )
    return web.json_response(
        {
            "error": f"Skill '{conflict_key}' is already installed",
            "code": "exists",
            "key": conflict_key,
        },
        status=409,
    )


def _install_blocked(request: web.Request, provider_name: str, reason: str) -> web.Response:
    """The 403 a governance refusal of a Discover install answers (LTS only)."""
    _sel().log_tool_invocation(
        session_key=request.get("session_key", "dashboard"),
        tool_name="install_skill_from_provider",
        tool_kind="skill_provider_install",
        outcome="denied",
        downstream_service=provider_name,
        error="blocked_by_policy",
    )
    return web.json_response(
        {
            "error": _redact_external(f"Blocked by governance policy: {reason}"),
            "code": "blocked_by_policy",
        },
        status=403,
    )


async def api_skills_discover_install(request: web.Request) -> web.Response:
    """POST /api/skills/-/discover/install — install a skill from a provider.

    Request body:
    {
      "provider": "skillsh",
      "skill_id": "my-awesome-skill",
      "name": "optional-custom-slug"
    }

    Fetches the SKILL.md content from the provider and writes it to the
    local skills directory. Returns the installed skill's key.

    Human-only. ``/api/skills/-/discover`` is on
    ``_MIXED_INTERNAL_API_PATHS`` so the read-only ``skill_discover`` /
    ``skill_fetch`` MCP tools can reach it, and that admission is
    prefix-matched — it reaches this route too. Installing writes
    third-party files (including scripts) into the skills dir, where they
    join the agent's own catalog, so refuse the internal-secret caller and
    keep it a deliberate dashboard action. The agent can still READ any
    registry skill via ``skill_fetch``; it just cannot persist one.

    And owner-only among dashboard callers, through the same helper as every
    mutating skill route in ``prompts``: an installed skill joins the catalog the
    agent loads exactly as a created one does, so a non-owner session (a
    Slack-allowlisted user's dashboard token) must not reach here the write
    ``POST /api/skills`` refuses it.
    """
    if request.get("internal_auth"):
        _sel().log_tool_invocation(
            session_key=request.get("session_key", "mcp"),
            tool_name="install_skill_from_provider",
            tool_kind="skill_provider_install",
            outcome="denied",
            error="internal_secret_caller_not_allowed",
        )
        return web.json_response(
            {
                "error": (
                    "Installing a registry skill is a user action — do it from "
                    "Customize → Skills → Add Skill. Use skill_fetch to read a "
                    "skill without installing it."
                ),
                "code": "human_only",
            },
            status=403,
        )
    # After the internal-secret refusal, which keeps its own ``human_only`` answer,
    # and ahead of the body read and the provider lookup.
    denied = _deny_non_owner_skill_operation(request, "skill_discover_install")
    if denied is not None:
        return denied
    try:
        body = await request.json()
    except Exception:
        return web.json_response({"error": "Invalid JSON body", "code": "invalid_json"}, status=400)
    # Shape validation: valid JSON like `[]` has no .get(), and a non-string
    # field ({"provider": 1}) has no .strip() — either would 500. 400 instead.
    if not isinstance(body, dict):
        return web.json_response(
            {"error": "Request body must be a JSON object", "code": "body_not_object"},
            status=400,
        )
    for _field in ("provider", "skill_id", "name", "bundle_sha256"):
        if not isinstance(body.get(_field, ""), str) and body.get(_field) is not None:
            return web.json_response(
                {"error": f"'{_field}' must be a string", "code": "invalid_field_type"},
                status=400,
            )

    provider_name = (body.get("provider") or "").strip()
    skill_id = (body.get("skill_id") or "").strip()
    custom_name = (body.get("name") or "").strip()
    # The preview's ``bundle_sha256``, when the dashboard read one.
    previewed_sha = body.get("bundle_sha256") or ""
    # overwrite gates a destructive rmtree of an existing install, so demand a
    # real JSON boolean: bool("false") is True in Python, which would turn an
    # explicitly false-like value into consent to delete local edits.
    overwrite_raw = body.get("overwrite", False)
    if not isinstance(overwrite_raw, bool):
        return web.json_response(
            {"error": "'overwrite' must be a boolean", "code": "invalid_field_type"},
            status=400,
        )
    overwrite = overwrite_raw

    if not provider_name or not skill_id:
        return web.json_response(
            {
                "error": "Both 'provider' and 'skill_id' are required",
                "code": "provider_and_skill_id_required",
            },
            status=400,
        )

    registry = await asyncio.to_thread(_get_registry)
    provider = registry.get(provider_name)
    if provider is None or not await asyncio.to_thread(provider_available, provider):
        return web.json_response(
            {
                "error": f"Provider '{provider_name}' is not available",
                "code": "provider_unavailable",
            },
            status=404,
        )

    if edition.is_lts():
        # Install off (no rule names it) refuses before anything is fetched.
        refusal = await asyncio.to_thread(extensions_off, "install_skill")
        if refusal:
            return _install_blocked(request, provider_name, refusal)

    # Determine the local slug for the installed skill. An explicit user-supplied
    # name still wins: the provider names the DEFAULT key, not the user's choice.
    slug = _slugify(custom_name) if custom_name else _install_slug(provider, skill_id, skill_id)
    if (
        not slug
        or not _SAFE_SLUG_RE.fullmatch(slug)
        or (
            platform_compat.IS_WINDOWS
            and await asyncio.to_thread(_windows_stores_elsewhere, provider_name, slug)
        )
    ):
        return web.json_response(
            {"error": f"Cannot derive safe slug from '{skill_id}'", "code": "invalid_slug"},
            status=400,
        )

    # Conflict check BEFORE the (slow) provider fetch: if the target skill
    # already exists locally, require an explicit overwrite flag so the UI
    # can prompt the user instead of silently clobbering local edits.
    key = f"{provider_name}/{slug}"
    state = request.app["state"]
    skills = _get_skills(state)

    def _exists(candidate: str) -> bool:
        return (_skills_dir() / candidate).exists() or skills.load_skill(candidate) is not None

    already_exists = await asyncio.to_thread(_exists, key)
    conflict_key = key if already_exists else ""
    # A skill installed under the key skills.sh used before it named its own keys
    # still counts for this conflict check. That earlier key records no source id
    # and can belong to a different skill, so Reinstall never targets it: an
    # overwrite always writes this skill's own key.
    legacy = "" if custom_name else _legacy_slug(provider, skill_id)
    earlier_key = f"{provider_name}/{legacy}" if legacy and legacy != slug else ""
    if not conflict_key and not overwrite and earlier_key:
        if await asyncio.to_thread(_exists, earlier_key):
            conflict_key = earlier_key
    refused = ""
    if conflict_key and not overwrite:
        refused = "already_installed_no_overwrite"
    elif already_exists and await asyncio.to_thread(
        _holds_another_skill, provider, _skills_dir() / key, skill_id
    ):
        refused = "overwrite_of_another_skill"
    if refused:
        return _install_exists(request, provider_name, conflict_key, refused)

    # Fetch full bundle from the provider (with timeout).
    # Bundle = all files (SKILL.md + rules/ + scripts/ etc.); falls back to single-file.
    # skill_id is request-controlled and may embed a credential/URL: %r escapes
    # control chars but does NOT redact secrets, so scrub before any log.
    _safe_skill_id, _ = redact_exfiltration_urls(skill_id)
    _safe_skill_id, _ = redact_credentials(_safe_skill_id)
    bundle: list[tuple[str, str]] | None = None
    content: str | None = None
    try:
        if hasattr(provider, "fetch_skill_bundle"):
            bundle = await asyncio.wait_for(provider.fetch_skill_bundle(skill_id), timeout=15.0)
        # A provider that judges installs by their record installs only through its
        # bundle: the single-file path writes no record, so Reinstall would refuse
        # that folder for good.
        if bundle is None and not callable(getattr(provider, "is_install_of", None)):
            content = await asyncio.wait_for(provider.fetch_skill_content(skill_id), timeout=15.0)
    except asyncio.TimeoutError:
        logger.warning("Timeout fetching skill %r from %s", _safe_skill_id, provider_name)
        _sel().log_tool_invocation(
            session_key=request.get("session_key", "dashboard"),
            tool_name="install_skill_from_provider",
            tool_kind="skill_provider_install",
            outcome="error",
            downstream_service=provider_name,
            error="timeout",
        )
        return web.json_response({"error": "Fetch timed out", "code": "fetch_timeout"}, status=504)
    except SkillProviderError as exc:
        # The provider could not fetch and said why. Show that reason instead of
        # the generic "not found or empty" so the user can act on it.
        reason = _safe_reason(exc.message) or f"{provider_name} gave no reason."
        logger.info("Provider %s refused an install (%s)", provider_name, exc.code)
        _sel().log_tool_invocation(
            session_key=request.get("session_key", "dashboard"),
            tool_name="install_skill_from_provider",
            tool_kind="skill_provider_install",
            outcome="error",
            downstream_service=provider_name,
            error=exc.code,
        )
        # ``code`` is required on every non-2xx body (test_error_code_contract).
        return web.json_response({"error": reason, "code": exc.code}, status=_REASON_STATUS)
    except Exception as exc:
        # Canonical composition — same reason as _redact_external above.
        scrubbed = redact(str(exc))
        logger.warning(
            "Failed to fetch skill %r from %s: %r", _safe_skill_id, provider_name, scrubbed
        )
        _sel().log_tool_invocation(
            session_key=request.get("session_key", "dashboard"),
            tool_name="install_skill_from_provider",
            tool_kind="skill_provider_install",
            outcome="error",
            downstream_service=provider_name,
            error=scrubbed,
        )
        return web.json_response(
            {"error": "Failed to fetch skill from provider", "code": "fetch_failed"}, status=502
        )

    if not bundle and not content:
        return web.json_response(
            {
                "error": f"Skill '{skill_id}' not found or empty on {provider_name}",
                "code": "skill_not_found",
            },
            status=404,
        )

    # Size guard: total bundle must not exceed 5 MiB.
    max_bundle_size = 5 * 1024 * 1024
    if bundle:
        total_size = sum(len(c.encode("utf-8")) for _, c in bundle)
        if total_size > max_bundle_size:
            return web.json_response(
                {"error": "Skill bundle exceeds size limit (5 MiB)", "code": "skill_too_large"},
                status=413,
            )
    elif content and len(content.encode("utf-8")) > max_bundle_size:
        return web.json_response(
            {"error": "Skill content exceeds size limit", "code": "skill_too_large"}, status=413
        )

    # The provider serves the install its own download, so a preview's digest is
    # what ties the files written here to the files that preview showed.
    bundle_sha = await asyncio.to_thread(_bundle_sha256, bundle or [("SKILL.md", content or "")])
    if previewed_sha and bundle_sha != previewed_sha:
        _sel().log_tool_invocation(
            session_key=request.get("session_key", "dashboard"),
            tool_name="install_skill_from_provider",
            tool_kind="skill_provider_install",
            outcome="denied",
            downstream_service=provider_name,
            resources=f"key={key}",
            error="bundle_changed_since_preview",
        )
        return web.json_response(
            {
                "error": (
                    "This skill changed after its preview, and nothing was installed. "
                    "The preview has been reloaded; install the skill if it looks right."
                ),
                "code": "bundle_changed",
            },
            status=409,
        )

    # RFC D13, LTS only: each skill the package holds is checked against the
    # policy's ``skill`` term before it is installed. A bundle is judged on its
    # staged copy, before the publish (``_write_bundle``); one file, here.
    package = f"{provider_name}:{_safe_skill_id}"
    lts = edition.is_lts()
    if lts and not bundle:
        refusal = await asyncio.to_thread(
            skill_package_denied, package, [_skill_name((content or "").encode("utf-8"), key)]
        )
        if refusal:
            return _install_blocked(request, provider_name, refusal)

    # Write to local skills directory.
    file_count = 0
    if bundle:
        # Write full bundle: all files preserved in directory structure.
        # Disk I/O runs off-loop — a 76-file bundle would otherwise block
        # the event loop for the whole write.
        skill_dir = _skills_dir() / key

        def _write_bundle() -> int:
            skills_root = _skills_dir().resolve()
            # Containment must be validated BEFORE any destructive step (the
            # unlink/rmtree below), not only before the writes: a symlinked
            # PARENT (provider) directory makes skill_dir.exists() traverse
            # the link, so a late check would let rmtree delete at the
            # symlink target. Resolve the parent chain and re-append the leaf
            # name (deliberately NOT resolving the leaf — a leaf symlink is
            # handled by unlink, never followed).
            candidate = skill_dir.parent.resolve() / skill_dir.name
            try:
                candidate.relative_to(skills_root)
            except ValueError:
                logger.warning("Refusing bundle install outside skills root: %s", skill_dir)
                # Raised, not returned: the caller turns an OSError into a failed
                # install, and a plain return would report success with nothing written.
                raise PermissionError(
                    errno.EPERM, "the install path is outside the skills folder", key
                ) from None
            # Link defense: if the skill dir itself is a link, every containment
            # check below resolves against the link TARGET, so a pre-planted one
            # would redirect the whole bundle write outside the skills root
            # (nested rel_paths traverse it via mkdir, and the parent-symlink
            # guard below misses not-yet-existing parents). Remove the link
            # itself — never follow it.
            #
            # `is_symlink`/`unlink` cover only half of that on Windows, where a
            # DIRECTORY symlink needs SeCreateSymbolicLinkPrivilege but a
            # junction needs none — so the junction is the shape an unprivileged
            # process can actually plant, and `is_symlink` reports False for it.
            # The defence then never fires and the swap below would rename the
            # junction itself aside, leaving the old install reachable through it.
            # `unlink_link_or_junction` detaches a junction with `rmdir`, so the
            # target's contents are left alone exactly as `unlink` leaves a
            # symlink's.
            #
            # The link is moved aside only once the new bundle has verified (below,
            # just before the swap): the bundle is built in a sibling stage that
            # never passes through it, and an install that fails, at the bundle or
            # at the publish, must leave the existing install in place, linked or
            # not. Only after the publish is the old link itself detached.
            # Build the new bundle in a dot-prefixed sibling (the loader skips
            # dot dirs); the old install is only swapped out once it verifies.
            skill_dir.parent.mkdir(parents=True, exist_ok=True)
            # Plain mkdir (not the 0o700 of mkdtemp) so the installed dir keeps the usual mode.
            stage = skill_dir.with_name(f".{skill_dir.name}.{secrets.token_hex(6)}")
            stage.mkdir()
            aside: Path | None = None
            aside_is_link = False
            try:
                resolved_root = stage.resolve()
                # Belt-and-suspenders: the staging dir must itself land under
                # the canonical skills root.
                try:
                    resolved_root.relative_to(skills_root)
                except ValueError:
                    logger.warning("Refusing bundle write outside skills root: %s", skill_dir)
                    raise PermissionError(
                        errno.EPERM, "the install path is outside the skills folder", key
                    ) from None
                written = 0
                landed: set[str] = set()  # top-level instruction file names written, casefolded
                shown = (
                    next((c for n in ("SKILL.md", "AGENTS.md") for p, c in bundle if p == n), None)
                    if isinstance(provider, SkillsShProvider)
                    else None
                )
                for rel_path, file_content in bundle:
                    if ".." in rel_path or rel_path.startswith("/") or rel_path.startswith("./.."):
                        continue
                    file_path = stage / rel_path
                    # Path traversal defense: contained as text first, so resolve()
                    # never touches a path outside the stage (a Windows network
                    # path), then contained once resolved.
                    try:
                        file_path.relative_to(stage)
                        file_path.resolve().relative_to(resolved_root)
                    except ValueError:
                        logger.warning("Skipping traversal path in bundle: %s", rel_path)
                        continue
                    # Reject symlinks in parent chain
                    if file_path.parent.exists() and file_path.parent.is_symlink():
                        logger.warning("Skipping symlink parent in bundle: %s", rel_path)
                        continue
                    file_path.parent.mkdir(parents=True, exist_ok=True)
                    # Exclusive create: the stage starts empty, so a file already at this path
                    # came from an earlier entry, maybe under another name (an NTFS short
                    # name, a case the disk ignores), and writing over it would lose its text.
                    # A top-level SKILL.md or AGENTS.md may still land on an earlier spelling of
                    # its own name, whatever its text, so its spellings keep one text.
                    name = file_path.name.casefold() if file_path.parent == stage else ""
                    mode = "w" if name in landed else "x"
                    # newline="" disables platform newline translation so the
                    # installed bytes match the preview on every platform.
                    try:
                        with file_path.open(mode, encoding="utf-8", newline="") as out:
                            out.write(file_content)
                    except FileExistsError:
                        why = "an earlier entry of the bundle is at this path"
                        raise FileExistsError(errno.EEXIST, why, rel_path) from None
                    if name in ("skill.md", "agents.md"):
                        landed.add(name)
                    written += 1
                # A skills.sh download's SKILL.md gets the previewed SKILL.md, else AGENTS.md,
                # text even if another case landed on it (macOS, Windows). Not counted again.
                if shown is not None:
                    (stage / "SKILL.md").write_text(shown, encoding="utf-8", newline="")
                # Written after the bundle's files. A bundle file already on this name,
                # in any spelling the filesystem folds onto it, is a file the preview
                # showed, so the install stops instead of replacing it.
                if isinstance(provider, SkillsShProvider):
                    record_path = stage / INSTALL_RECORD
                    if record_path.exists():
                        raise FileExistsError(
                            errno.EEXIST, "the bundle has a file of this name", INSTALL_RECORD
                        )
                    record = json.dumps(provider.install_record(skill_id), indent=2, sort_keys=True)
                    record_path.write_text(record + "\n", encoding="utf-8", newline="")
                # Ensure SKILL.md exists (loader requires it for discovery).
                # If only AGENTS.md was provided, copy it as SKILL.md.
                if not (stage / "SKILL.md").exists() and (stage / "AGENTS.md").exists():
                    # newline="" on read and write keeps the copy byte-faithful.
                    with (stage / "AGENTS.md").open("r", encoding="utf-8", newline="") as src:
                        agents_content = src.read()
                    (stage / "SKILL.md").write_text(agents_content, encoding="utf-8", newline="")
                if lts:
                    # Judged on what the publish would install; the stage is a dot
                    # dir the loader skips, removed below on a refusal.
                    refusal = skill_package_denied(package, _staged_skill_names(stage, key))
                    if refusal:
                        raise _InstallRefused(refusal)
                if not (stage / "SKILL.md").is_file():
                    raise FileNotFoundError(errno.ENOENT, "bundle has no SKILL.md", "SKILL.md")
                old = stage.with_name(stage.name + ".old")
                with _PUBLISH_LOCK:
                    try:
                        # Asked again here: another install may have published at this
                        # key while this one fetched.
                        if overwrite and _holds_another_skill(provider, skill_dir, skill_id):
                            raise _OverwriteRefused()
                        aside_is_link = platform_compat.is_link_or_junction(skill_dir)
                        if aside_is_link:
                            # Moved aside, never followed: the rename moves the link
                            # itself, so a failed publish below puts it back unchanged.
                            logger.warning("Replacing linked skill dir: %s", skill_dir)
                            rename_with_retry(skill_dir, old)
                            aside = old
                        # No-replace publish: without consent an existing install
                        # (even empty) stays.
                        elif overwrite and skill_dir.exists():
                            rename_with_retry(skill_dir, old)
                            aside = old
                        platform_compat.publish_dir_noreplace(stage, skill_dir)
                    except BaseException:
                        # Put the old install back before the lock is released, so no
                        # other install can publish at the key first. A failed restore
                        # must not mask the error.
                        try:
                            if aside is not None and not skill_dir.exists():
                                rename_with_retry(aside, skill_dir)
                        except OSError:
                            logger.warning("Could not restore previous install of %s", key)
                        raise
            except BaseException:
                shutil.rmtree(stage, ignore_errors=True)
                raise
            if aside is not None:
                if aside_is_link:
                    # Detach the old link only; its target is the user's own folder.
                    try:
                        platform_compat.unlink_link_or_junction(aside)
                    except OSError:
                        logger.warning("Could not remove the old link for %s", key)
                else:
                    shutil.rmtree(aside, ignore_errors=True)
            return written

        try:
            file_count = await asyncio.to_thread(_write_bundle)
        except _InstallRefused as refused:
            return _install_blocked(request, provider_name, str(refused))
        except _OverwriteRefused:
            return _install_exists(request, provider_name, key, "overwrite_of_another_skill")
        except OSError as exc:
            from kiro_crew.platform import redact_log_via_context  # deferred, as above

            scrubbed = redact_log_via_context(str(exc))
            logger.warning("Skill bundle install failed for %s: %r", key, scrubbed)
            _sel().log_tool_invocation(
                session_key=request.get("session_key", "dashboard"),
                tool_name="install_skill_from_provider",
                tool_kind="skill_provider_install",
                outcome="error",
                downstream_service=provider_name,
                resources=f"key={key}",
                error=scrubbed,
            )
            failed = Path(exc.filename).name if exc.filename else type(exc).__name__
            failed = _redact_external(failed)
            reason = _redact_external(exc.strerror or type(exc).__name__)
            return web.json_response(
                {
                    "error": f"Failed to write skill bundle ({failed}): {reason}",
                    "code": "bundle_write_failed",
                    "key": key,
                },
                status=500,
            )
        # Invalidate the loader's cache so the skill is immediately discoverable.
        # Off the loop: dropping the stored catalog waits on the index's write lock.
        await asyncio.to_thread(skills._invalidate_iter_cache)
        kind = "updated" if already_exists else "created"
        logger.info("Installed skill bundle %s: %d files", key, file_count)
    elif already_exists:
        await asyncio.to_thread(skills.update_skill, key, content)
        kind = "updated"
        file_count = 1
    else:
        created = await asyncio.to_thread(skills.create_skill, key, content)
        if not created:
            return web.json_response(
                {"error": f"Failed to create skill at '{key}'", "code": "skill_create_failed"},
                status=500,
            )
        kind = "created"
        file_count = 1

    # An overwrite that created this skill's own folder left the earlier one in
    # place; the response names it so the dialog can say so. The skill is
    # installed by now, so a look that fails only leaves the name out.
    kept = False
    if earlier_key and overwrite and kind == "created":
        try:
            kept = await asyncio.to_thread(_exists, earlier_key)
        except (OSError, ValueError):
            kept = False
    if not kept:
        earlier_key = ""
    _sel().log_tool_invocation(
        session_key=request.get("session_key", "dashboard"),
        tool_name="install_skill_from_provider",
        tool_kind="skill_provider_install",
        outcome="success",
        downstream_service=provider_name,
        resources=f"key={key}",
        metadata={"kind": kind, "skill_id": skill_id, "bundle_sha256": bundle_sha},
    )
    return web.json_response(
        {
            "ok": True,
            "key": key,
            "slug": slug,
            "provider": provider_name,
            "kind": kind,
            "file_count": file_count,
            **({"earlier_key": earlier_key} if earlier_key else {}),
        }
    )


def _windows_stores_elsewhere(provider_name: str, slug: str) -> bool:
    """Whether Windows keeps *slug*'s folder under another name, or as no folder.

    Windows drops a trailing dot from a path component, so ``foo.`` lands in the
    folder ``foo`` while the key keeps the dot. A device name such as ``nul``
    exists as a device and is no folder, so the install would read as done. A
    device name that is free (``con`` on recent Windows builds) installs as usual.
    """
    if slug.endswith("."):
        return True
    if slug.split(".", 1)[0].lower() not in WINDOWS_DEVICE_STEMS:
        return False
    target = _skills_dir() / provider_name / slug
    return target.exists() and not target.is_dir()


def _slugify(raw: str) -> str:
    """Convert a name to a filesystem-safe slug."""
    if not raw:
        return ""
    slug = re.sub(r"[^a-zA-Z0-9._-]+", "-", raw.strip()).strip("-").lower()[:64].rstrip("-")
    return slug


def _install_slug(provider: SkillProvider | None, skill_id: str, fallback: str) -> str:
    """The local slug for *skill_id*, letting the provider name it.

    ``_slugify`` lowercases and folds ``/``, ``@`` and ``:`` all onto ``-``, so it
    is not injective over a provider whose ids are case-sensitive paths: the
    distinct GitHub addresses ``Foo/bar`` and ``foo-bar`` produce ONE key, where
    installing the second deletes the first. A provider that knows its own
    identity space can supply a collision-resistant key instead.

    Optional, like ``fetch_skill_bundle``: a provider without the method keeps the
    derived-from-id behaviour unchanged. Whatever comes back is still run through
    ``_slugify`` here and still has to satisfy ``_SAFE_SLUG_RE`` at the call site,
    so a provider cannot widen what is allowed to become a path segment. A missing,
    non-string, empty or raising implementation falls back to *fallback* rather than
    failing the request -- provider code must not be able to break install, and that
    includes a raising DESCRIPTOR, which fails on attribute read rather than on call.
    """
    supplied = ""
    try:
        # The getattr is INSIDE the try deliberately: reading an attribute executes
        # a descriptor, so a provider exposing ``install_slug`` as a property that
        # raises would take the whole discover response down here -- before the
        # guard meant to contain it ever ran. ``_build_registry`` documents the same
        # hazard for the runtime-checkable protocol check; this is the same rule.
        method = getattr(provider, "install_slug", None)
        if callable(method):
            raw = method(skill_id)
            supplied = raw if isinstance(raw, str) else ""
    except Exception:
        logger.warning(
            "Provider install_slug failed; deriving the key from the id",
            exc_info=True,
        )
    return _slugify(supplied or fallback)


def _holds_another_skill(provider: SkillProvider, folder: Path, skill_id: str) -> bool:
    """Whether *folder* is not recorded as an install of *skill_id*.

    Asked only of a provider with ``is_install_of`` and of a real directory: an
    overwrite detaches a link without deleting through it. A missing, linked,
    unreadable or non-object record names no skill, so it counts as another skill's
    folder, and so does a raising check.
    """
    if platform_compat.is_link_or_junction(folder) or not folder.is_dir():
        return False
    try:
        # The getattr is inside the try for the reason ``_install_slug`` gives: a
        # raising descriptor is provider code, which must not take install down.
        is_install_of = getattr(provider, "is_install_of", None)
        if not callable(is_install_of):
            return False
        # A link at the record's name is refused in the open, never followed.
        fd = platform_compat.open_file_no_reparse(
            folder / INSTALL_RECORD, nonblocking=True, links_only=True
        )
        try:
            # A directory or FIFO at the name is no record; only a regular file is read.
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                return True
            with open(fd, encoding="utf-8", closefd=False) as fh:
                record = json.loads(fh.read())
        finally:
            os.close(fd)
        return not (isinstance(record, dict) and is_install_of(record, skill_id))
    except (OSError, ValueError):
        return True
    except Exception:
        logger.warning("Provider is_install_of failed; refusing the overwrite", exc_info=True)
        return True


def _legacy_slug(provider: SkillProvider | None, skill_id: str) -> str:
    """The key a skills.sh install had before the provider named its own keys, or ""."""
    if not isinstance(provider, SkillsShProvider):
        return ""
    slug = _slugify(skill_id)
    return slug if _SAFE_SLUG_RE.fullmatch(slug) else ""


def _display_name(registry: ProviderRegistry, provider_name: str) -> str:
    """Human-readable display label for a provider, safe to render.

    ``display_name`` is provider-supplied like every other provider-sourced
    string, so it goes through the same scrub — and falls back to the vetted
    registration name when it is missing, non-string, empty, or raises.
    """
    p = registry.get(provider_name)
    if p is None:
        return provider_name
    try:
        label = p.display_name
    except Exception:
        return provider_name
    if not isinstance(label, str) or not label:
        return provider_name
    return _redact_external(label)


async def api_skills_discover_preview(request: web.Request) -> web.Response:
    """GET /api/skills/-/discover/preview?provider=<name>&id=<skill_id>

    Fetches the SKILL.md (frontmatter + full body) and the bundle file
    list for a skill without installing it. Used by the detail panel to
    show the real summary, the full skill body, and what would be
    installed.

    Response shape:
    {
      "description": "React and Next.js performance optimization...",
      "name": "vercel-react-best-practices",
      "license": "MIT",
      "author": "vercel",
      "content": "<full SKILL.md markdown>",
      "files": ["SKILL.md", "rules/react.md", ...],
      "file_count": 76
    }
    """
    provider_name = request.query.get("provider", "").strip()
    skill_id = request.query.get("id", "").strip()

    if not provider_name or not skill_id:
        return web.json_response(
            {"error": "Both 'provider' and 'id' are required", "code": "provider_and_id_required"},
            status=400,
        )

    registry = await asyncio.to_thread(_get_registry)
    provider = registry.get(provider_name)
    if provider is None or not await asyncio.to_thread(provider_available, provider):
        return web.json_response(
            {
                "error": f"Provider '{provider_name}' is not available",
                "code": "provider_unavailable",
            },
            status=404,
        )

    _empty = {"description": "", "name": "", "content": "", "files": [], "file_count": 0}

    # Prefer the bundle fetch: one request yields both the SKILL.md content
    # and the full file manifest for the detail panel.
    content: str | None = None
    files: list[str] = []
    bundle: list[tuple[str, str]] | None = None
    try:
        if hasattr(provider, "fetch_skill_bundle"):
            bundle = await asyncio.wait_for(provider.fetch_skill_bundle(skill_id), timeout=10.0)
            if bundle:
                files = [p for p, _ in bundle]
                skill_md = next((c for p, c in bundle if p == "SKILL.md"), None)
                # Install copies AGENTS.md to SKILL.md when the bundle lacks
                # one, so prefer AGENTS.md over any other markdown here —
                # otherwise the preview would parse a different file (e.g. a
                # first-listed README.md) than the installed skill.
                agents_md = next((c for p, c in bundle if p == "AGENTS.md"), None)
                content = (
                    skill_md or agents_md or next((c for p, c in bundle if p.endswith(".md")), None)
                )
        if content is None:
            content = await asyncio.wait_for(provider.fetch_skill_content(skill_id), timeout=10.0)
    except SkillProviderError as exc:
        # Same empty shape, plus the reason, so the detail pane can say why it
        # has nothing to show.
        _sel().log_tool_invocation(
            session_key=request.get("session_key", "dashboard"),
            tool_name="preview_skill_from_provider",
            tool_kind="skill_provider_preview",
            outcome="error",
            downstream_service=provider_name,
            error=exc.code,
        )
        reason = _safe_reason(exc.message)
        return web.json_response({**_empty, **({"error": reason} if reason else {})})
    except (asyncio.TimeoutError, Exception):
        _sel().log_tool_invocation(
            session_key=request.get("session_key", "dashboard"),
            tool_name="preview_skill_from_provider",
            tool_kind="skill_provider_preview",
            outcome="error",
            downstream_service=provider_name,
            error="fetch_failed",
        )
        return web.json_response(_empty)

    if not content:
        _sel().log_tool_invocation(
            session_key=request.get("session_key", "dashboard"),
            tool_name="preview_skill_from_provider",
            tool_kind="skill_provider_preview",
            outcome="error",
            downstream_service=provider_name,
            error="empty_content",
        )
        return web.json_response(_empty)

    # Parse the frontmatter with the same grammar the skills loader applies
    # after install, so the preview description matches the installed one.
    # The loader reads via Path.read_text, whose universal-newline mode
    # collapses CRLF/CR to LF before parsing — mirror that here, since
    # provider content arrives verbatim (e.g. a Windows-authored bundle).
    normalized = content.replace("\r\n", "\n").replace("\r", "\n")
    meta = parse_frontmatter(normalized, SKILL_LOADER)
    _sel().log_tool_invocation(
        session_key=request.get("session_key", "dashboard"),
        tool_name="preview_skill_from_provider",
        tool_kind="skill_provider_preview",
        outcome="success",
        downstream_service=provider_name,
        metadata={"skill_id": skill_id, "file_count": str(len(files))},
    )
    # Cap preview content to keep the response light; the full bundle is
    # still installed intact regardless of this display cap.
    max_preview = 64 * 1024
    # Provider-sourced fields (including the full SKILL.md body) are
    # attacker-controllable -- redact before returning to the dashboard. The
    # body is size-uncapped provider input, so its full-text redaction runs
    # off-loop (no-blocking-call-on-event-loop); the display cap is applied to
    # the REDACTED text, because capping first can cut a credential at the
    # boundary into fragments no redaction regex matches.
    safe_content = await asyncio.to_thread(_redact_external, content)
    # What the install sends back to be sure it writes these files: a skills.sh row
    # names no commit, where a GitHub row pins one.
    bundle_sha = ""
    if isinstance(provider, SkillsShProvider):
        shown = bundle or [("SKILL.md", content)]
        bundle_sha = await asyncio.to_thread(_bundle_sha256, shown)
    return web.json_response(
        {
            "description": _redact_external(meta.get("description", "")),
            "name": _redact_external(meta.get("name", "")),
            "license": _redact_external(meta.get("license", "")),
            "author": _redact_external(meta.get("author", "")),
            "content": safe_content[:max_preview],
            "files": [_redact_external(f) for f in files[:200]],
            "file_count": len(files),
            **({"bundle_sha256": bundle_sha} if bundle_sha else {}),
        }
    )
