"""Coverage tests for the skill-discovery handlers (``dashboard/handlers/discover.py``).

``test_skill_discover.py`` drives the happy paths through a live ``TestServer``
(install, overwrite, preview, installs count). What it leaves unexercised is the
guard-clause taxonomy in front of each route and the two fallback shapes behind
them — and those guards are the security-relevant part of this module:

  * **search** — the ``limit`` fallback on a non-numeric query param, the
    empty-query short circuit, and the registry singleton's lazy init;
  * **install** — malformed body, missing/unknown provider, an unusable slug, the
    empty-fetch 404, both size-limit 413s, the single-file (no-bundle) provider
    path in all three of its outcomes, the ``..`` bundle entry that is skipped,
    the ``AGENTS.md``-only bundle that is copied to ``SKILL.md``, and the
    containment refusal when the provider directory is a symlink out of the
    skills root;
  * **preview** — the missing-parameter 400, the unavailable-provider 404, and
    the two ``_empty`` responses (fetch raised, content empty).

Handlers are invoked through ``make_mocked_request`` (no socket bound), the
provider is a local double (no network), ``_skills_dir`` is pinned into
``tmp_path``, and ``_sel`` is replaced so the audit calls can be asserted on
instead of appended to a real event log.
"""

from __future__ import annotations

import asyncio
import errno
import json
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from aiohttp import web
from aiohttp.test_utils import make_mocked_request
from pinned_staging_helpers import _symlink_or_skip
from redaction_structured_cases import github_classic

from conftest import make_dir_link
from kiro_crew.dashboard.handlers import discover as h
from kiro_crew.skill_providers import github as gh
from kiro_crew.skill_providers.base import ProviderRegistry, SkillSearchResult
from kiro_crew.skill_providers.skillsh import SkillsShProvider
from kiro_crew.skills import SkillsLoader

_SKILL_MD = "---\nname: cov-skill\ndescription: zzq nonsense payload\n---\n# body\n"


# A GitHub token with a valid checksum, which the redactor masks.
_TOKEN = github_classic(seed=42)


class _BundleProvider:
    """A provider that serves a bundle (the ``fetch_skill_bundle`` path)."""

    def __init__(self, bundle: list[tuple[str, str]] | None = None) -> None:
        self.bundle = bundle if bundle is not None else [("SKILL.md", _SKILL_MD)]
        self.search_calls: list[tuple[str, int]] = []
        self.results: list[SkillSearchResult] = []
        self.available = True

    @property
    def name(self) -> str:
        return "covprov"

    @property
    def display_name(self) -> str:
        return "Cov Provider"

    def is_available(self) -> bool:
        return self.available

    async def search(self, query: str, *, limit: int = 20) -> list[SkillSearchResult]:
        self.search_calls.append((query, limit))
        return list(self.results)

    async def fetch_skill_bundle(self, skill_id: str) -> list[tuple[str, str]] | None:
        return list(self.bundle) if self.bundle is not None else None

    async def fetch_skill_content(self, skill_id: str) -> str | None:
        return _SKILL_MD


class _SingleFileProvider:
    """A provider WITHOUT ``fetch_skill_bundle`` — the single-file install path."""

    def __init__(self, content: str | None = _SKILL_MD) -> None:
        self.content = content

    @property
    def name(self) -> str:
        return "covprov"

    @property
    def display_name(self) -> str:
        return "Cov Provider"

    def is_available(self) -> bool:
        return True

    async def search(self, query: str, *, limit: int = 20) -> list[SkillSearchResult]:
        return []

    async def fetch_skill_content(self, skill_id: str) -> str | None:
        return self.content


@pytest.fixture()
def skills_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Pin the module's skills dir into tmp_path — nothing is written elsewhere."""
    root = tmp_path / "skills"
    root.mkdir()
    monkeypatch.setattr(h, "_skills_dir", lambda: root)
    return root


@pytest.fixture()
def sel_mock(monkeypatch: pytest.MonkeyPatch) -> MagicMock:
    sink = MagicMock()
    monkeypatch.setattr(h, "_sel", lambda: sink)
    return sink


@pytest.fixture()
def state(skills_root: Path) -> MagicMock:
    st = MagicMock(context_builder=None, owner_id="")
    st._standalone_skills = SkillsLoader(skills_path=skills_root, install_builtins=False)
    return st


@pytest.fixture()
def registry(monkeypatch: pytest.MonkeyPatch) -> ProviderRegistry:
    """Inject a fresh registry and restore the singleton afterwards."""
    reg = ProviderRegistry()
    monkeypatch.setattr(h, "_registry", reg)
    return reg


def _mk(
    method: str,
    path: str,
    *,
    state: Any,
    body: Any = ...,
    internal_auth: bool = False,
) -> web.Request:
    app = web.Application()
    app["state"] = state
    req = make_mocked_request(method, path, app=app)
    # The owner (no owner configured, signed local subject): install is owner-gated,
    # and these tests are about what lies behind the gate.
    req["user"] = "local-app"
    req["app"] = ""
    if internal_auth:
        req["internal_auth"] = True
    if body is not ...:
        if body is None:
            req.json = AsyncMock(side_effect=ValueError("bad json"))  # type: ignore[method-assign]
        else:
            req.json = AsyncMock(return_value=body)  # type: ignore[method-assign]
    return req


def _body(response: web.StreamResponse) -> Any:
    assert isinstance(response, web.Response)
    raw = response.body
    assert isinstance(raw, bytes)
    return json.loads(raw.decode("utf-8"))


# --- registry singleton ------------------------------------------------------


def test_build_registry_registers_the_builtin_providers() -> None:
    reg = h._build_registry()
    # Registration order is the catalog order the Discover panel fans out in.
    assert reg.provider_names == ["skillsh", "github"]
    assert reg.get("skillsh") is not None
    assert reg.get("github") is not None


def test_get_registry_is_lazily_built_once(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(h, "_registry", None)
    first = h._get_registry()
    assert first is h._get_registry()
    assert first.provider_names == ["skillsh", "github"]


def test_slugify_of_empty_string_is_empty() -> None:
    assert h._slugify("") == ""
    assert h._slugify("  My Skill!!  ") == "my-skill"


def test_display_name_falls_back_to_the_raw_name() -> None:
    reg = ProviderRegistry()
    assert h._display_name(reg, "nope") == "nope"


# --- GET /api/skills/-/discover ---------------------------------------------


@pytest.mark.asyncio
async def test_search_with_no_query_short_circuits(state: MagicMock) -> None:
    request = _mk("GET", "/api/skills/-/discover?q=%20%20", state=state)
    assert _body(await h.api_skills_discover(request)) == {"results": [], "providers": []}


@pytest.mark.asyncio
async def test_search_falls_back_to_limit_20_on_a_non_numeric_limit(
    state: MagicMock, registry: ProviderRegistry, sel_mock: MagicMock
) -> None:
    provider = _BundleProvider()
    registry.register(provider)
    request = _mk("GET", "/api/skills/-/discover?q=cov&limit=abc", state=state)
    assert _body(await h.api_skills_discover(request))["providers"] == ["covprov"]
    assert provider.search_calls == [("cov", 20)]


@pytest.mark.asyncio
async def test_search_clamps_a_zero_limit_up_to_one(
    state: MagicMock, registry: ProviderRegistry, sel_mock: MagicMock
) -> None:
    provider = _BundleProvider()
    registry.register(provider)
    request = _mk("GET", "/api/skills/-/discover?q=cov&limit=0", state=state)
    await h.api_skills_discover(request)
    assert provider.search_calls == [("cov", 1)]


@pytest.mark.asyncio
async def test_search_drops_non_string_tags_and_audits_the_search(
    state: MagicMock, registry: ProviderRegistry, sel_mock: MagicMock
) -> None:
    provider = _BundleProvider()
    provider.results = [
        SkillSearchResult(
            id="owner/repo",
            name="repo",
            description="d",
            provider="covprov",
            tags=["ok", 7],  # type: ignore[list-item]
            installs=3,
        )
    ]
    registry.register(provider)
    request = _mk("GET", "/api/skills/-/discover?q=cov", state=state)
    payload = _body(await h.api_skills_discover(request))
    item = payload["results"][0]
    assert item["tags"] == ["ok"]
    assert item["display_provider"] == "Cov Provider"
    assert item["installed"] is False
    assert item["installs"] == 3
    kwargs = sel_mock.log_tool_invocation.call_args.kwargs
    assert kwargs["tool_name"] == "discover_skills"
    assert kwargs["metadata"]["result_count"] == "1"


@pytest.mark.asyncio
async def test_search_reports_provider_errors_in_response_and_audit(
    state: MagicMock, registry: ProviderRegistry, sel_mock: MagicMock
) -> None:
    provider = _BundleProvider()
    provider.search = AsyncMock(side_effect=RuntimeError("provider down"))  # type: ignore[method-assign]
    registry.register(provider)

    payload = _body(
        await h.api_skills_discover(_mk("GET", "/api/skills/-/discover?q=cov", state=state))
    )

    assert payload["results"] == []
    # An unexplained failure carries no code/message: only a provider that raised
    # SkillProviderError gets a reason shown.
    (outcome,) = payload["provider_outcomes"]
    assert {k: outcome[k] for k in ("name", "status")} == {"name": "covprov", "status": "error"}
    assert "code" not in outcome and "message" not in outcome
    kwargs = sel_mock.log_tool_invocation.call_args.kwargs
    assert kwargs["metadata"]["failed_provider_count"] == "1"


# --- POST /api/skills/-/discover/install ------------------------------------


@pytest.mark.asyncio
async def test_install_refuses_the_internal_secret_caller(
    state: MagicMock, sel_mock: MagicMock
) -> None:
    request = _mk("POST", "/i", state=state, internal_auth=True)
    response = await h.api_skills_discover_install(request)
    assert response.status == 403
    assert _body(response)["code"] == "human_only"
    assert "Customize → Skills → Add Skill" in _body(response)["error"]
    assert sel_mock.log_tool_invocation.call_args.kwargs["outcome"] == "denied"


@pytest.mark.asyncio
async def test_install_400_on_undecodable_body(state: MagicMock) -> None:
    response = await h.api_skills_discover_install(_mk("POST", "/i", state=state, body=None))
    assert response.status == 400
    assert _body(response) == {"error": "Invalid JSON body", "code": "invalid_json"}


@pytest.mark.asyncio
async def test_install_400_when_body_is_not_an_object(state: MagicMock) -> None:
    response = await h.api_skills_discover_install(_mk("POST", "/i", state=state, body=[]))
    assert response.status == 400
    assert "JSON object" in _body(response)["error"]


@pytest.mark.asyncio
async def test_install_400_on_a_non_string_field(state: MagicMock) -> None:
    request = _mk("POST", "/i", state=state, body={"provider": 1, "skill_id": "x"})
    response = await h.api_skills_discover_install(request)
    assert response.status == 400
    assert _body(response)["error"] == "'provider' must be a string"


@pytest.mark.asyncio
async def test_install_400_on_a_non_boolean_overwrite(state: MagicMock) -> None:
    """bool("false") is True, so a string must be refused rather than coerced."""
    request = _mk(
        "POST", "/i", state=state, body={"provider": "p", "skill_id": "x", "overwrite": "false"}
    )
    response = await h.api_skills_discover_install(request)
    assert response.status == 400
    assert _body(response)["error"] == "'overwrite' must be a boolean"


@pytest.mark.asyncio
async def test_install_400_when_provider_or_skill_id_is_missing(state: MagicMock) -> None:
    request = _mk("POST", "/i", state=state, body={"provider": "covprov"})
    response = await h.api_skills_discover_install(request)
    assert response.status == 400
    assert "required" in _body(response)["error"]


@pytest.mark.asyncio
async def test_install_404_on_an_unknown_provider(
    state: MagicMock, registry: ProviderRegistry
) -> None:
    request = _mk("POST", "/i", state=state, body={"provider": "ghost", "skill_id": "x"})
    response = await h.api_skills_discover_install(request)
    assert response.status == 404
    assert "not available" in _body(response)["error"]


@pytest.mark.asyncio
async def test_install_404_when_the_provider_reports_unavailable(
    state: MagicMock, registry: ProviderRegistry
) -> None:
    provider = _BundleProvider()
    provider.available = False
    registry.register(provider)
    request = _mk("POST", "/i", state=state, body={"provider": "covprov", "skill_id": "x"})
    assert (await h.api_skills_discover_install(request)).status == 404


@pytest.mark.asyncio
async def test_install_400_when_no_safe_slug_can_be_derived(
    state: MagicMock, registry: ProviderRegistry
) -> None:
    registry.register(_BundleProvider())
    request = _mk("POST", "/i", state=state, body={"provider": "covprov", "skill_id": "///"})
    response = await h.api_skills_discover_install(request)
    assert response.status == 400
    assert "safe slug" in _body(response)["error"]


@pytest.mark.asyncio
async def test_install_404_when_the_provider_returns_nothing(
    state: MagicMock, registry: ProviderRegistry, sel_mock: MagicMock
) -> None:
    provider = _BundleProvider(bundle=[])
    provider.fetch_skill_content = AsyncMock(return_value=None)  # type: ignore[method-assign]
    registry.register(provider)
    request = _mk("POST", "/i", state=state, body={"provider": "covprov", "skill_id": "cov-skill"})
    response = await h.api_skills_discover_install(request)
    assert response.status == 404
    assert "not found or empty" in _body(response)["error"]


@pytest.mark.asyncio
async def test_install_413_when_the_bundle_exceeds_the_size_limit(
    state: MagicMock, registry: ProviderRegistry, sel_mock: MagicMock
) -> None:
    big = "x" * (5 * 1024 * 1024 + 1)
    registry.register(_BundleProvider(bundle=[("SKILL.md", big)]))
    request = _mk("POST", "/i", state=state, body={"provider": "covprov", "skill_id": "cov-skill"})
    response = await h.api_skills_discover_install(request)
    assert response.status == 413
    assert "5 MiB" in _body(response)["error"]


@pytest.mark.asyncio
async def test_install_413_when_single_file_content_exceeds_the_size_limit(
    state: MagicMock, registry: ProviderRegistry, sel_mock: MagicMock
) -> None:
    registry.register(_SingleFileProvider(content="y" * (5 * 1024 * 1024 + 1)))
    request = _mk("POST", "/i", state=state, body={"provider": "covprov", "skill_id": "cov-skill"})
    response = await h.api_skills_discover_install(request)
    assert response.status == 413
    assert _body(response)["error"] == "Skill content exceeds size limit"


@pytest.mark.asyncio
async def test_install_skips_a_traversal_entry_but_writes_the_rest(
    state: MagicMock, registry: ProviderRegistry, sel_mock: MagicMock, skills_root: Path
) -> None:
    registry.register(
        _BundleProvider(
            bundle=[
                ("SKILL.md", _SKILL_MD),
                ("../escaped.md", "nope"),
                ("/abs.md", "nope"),
            ]
        )
    )
    request = _mk("POST", "/i", state=state, body={"provider": "covprov", "skill_id": "cov-skill"})
    payload = _body(await h.api_skills_discover_install(request))
    assert payload["file_count"] == 1
    assert payload["kind"] == "created"
    assert (skills_root / "covprov" / "cov-skill" / "SKILL.md").exists()
    assert not (skills_root / "escaped.md").exists()
    assert not (skills_root.parent / "escaped.md").exists()


@pytest.mark.asyncio
async def test_install_copies_agents_md_to_skill_md(
    state: MagicMock, registry: ProviderRegistry, sel_mock: MagicMock, skills_root: Path
) -> None:
    """The loader keys off SKILL.md, so an AGENTS.md-only bundle is copied across."""
    registry.register(_BundleProvider(bundle=[("AGENTS.md", _SKILL_MD)]))
    request = _mk("POST", "/i", state=state, body={"provider": "covprov", "skill_id": "cov-skill"})
    payload = _body(await h.api_skills_discover_install(request))
    assert payload["file_count"] == 1
    installed = skills_root / "covprov" / "cov-skill"
    assert installed.joinpath("SKILL.md").read_text(encoding="utf-8") == _SKILL_MD


@pytest.mark.asyncio
async def test_install_refuses_to_write_through_a_symlinked_provider_dir(
    state: MagicMock,
    registry: ProviderRegistry,
    sel_mock: MagicMock,
    skills_root: Path,
    tmp_path: Path,
) -> None:
    """A pre-planted symlink parent must not redirect the bundle out of the root."""
    outside = tmp_path / "outside"
    outside.mkdir()
    # make_dir_link, not symlink_to: a directory symlink needs
    # SeCreateSymbolicLinkPrivilege on Windows (WinError 1314 unelevated), while the
    # junction this helper falls back to needs none and is traversed by the same
    # reparse machinery -- so the containment behaviour stays exercised on Windows
    # instead of being skipped there.
    make_dir_link(skills_root / "covprov", outside)
    registry.register(_BundleProvider())
    request = _mk("POST", "/i", state=state, body={"provider": "covprov", "skill_id": "cov-skill"})
    resp = await h.api_skills_discover_install(request)
    payload = _body(resp)
    # The refusal is a failed install, never a 200 that reports a skill with no files.
    assert resp.status == 500, payload
    assert payload["code"] == "bundle_write_failed"
    assert payload.get("ok") is not True
    assert list(outside.iterdir()) == []


@pytest.mark.asyncio
async def test_install_single_file_provider_creates_the_skill(
    state: MagicMock, registry: ProviderRegistry, sel_mock: MagicMock, skills_root: Path
) -> None:
    registry.register(_SingleFileProvider())
    request = _mk("POST", "/i", state=state, body={"provider": "covprov", "skill_id": "cov-skill"})
    payload = _body(await h.api_skills_discover_install(request))
    assert payload == {
        "ok": True,
        "key": "covprov/cov-skill",
        "slug": "cov-skill",
        "provider": "covprov",
        "kind": "created",
        "file_count": 1,
    }
    assert (skills_root / "covprov" / "cov-skill" / "SKILL.md").exists()


@pytest.mark.asyncio
async def test_install_single_file_provider_updates_an_existing_skill(
    state: MagicMock, registry: ProviderRegistry, sel_mock: MagicMock, skills_root: Path
) -> None:
    registry.register(_SingleFileProvider(content="---\nname: n\n---\nsecond"))
    existing = skills_root / "covprov" / "cov-skill"
    existing.mkdir(parents=True)
    existing.joinpath("SKILL.md").write_text("first", encoding="utf-8")
    request = _mk(
        "POST",
        "/i",
        state=state,
        body={"provider": "covprov", "skill_id": "cov-skill", "overwrite": True},
    )
    payload = _body(await h.api_skills_discover_install(request))
    assert payload["kind"] == "updated"
    assert "second" in existing.joinpath("SKILL.md").read_text(encoding="utf-8")


@pytest.mark.asyncio
async def test_install_500_when_the_loader_cannot_create_the_skill(
    state: MagicMock, registry: ProviderRegistry, sel_mock: MagicMock
) -> None:
    registry.register(_SingleFileProvider())
    state._standalone_skills.create_skill = MagicMock(return_value=False)
    request = _mk("POST", "/i", state=state, body={"provider": "covprov", "skill_id": "cov-skill"})
    response = await h.api_skills_discover_install(request)
    assert response.status == 500
    assert "Failed to create skill" in _body(response)["error"]


@pytest.mark.asyncio
async def test_install_409_without_overwrite_is_audited_as_denied(
    state: MagicMock, registry: ProviderRegistry, sel_mock: MagicMock, skills_root: Path
) -> None:
    registry.register(_BundleProvider())
    (skills_root / "covprov" / "cov-skill").mkdir(parents=True)
    request = _mk("POST", "/i", state=state, body={"provider": "covprov", "skill_id": "cov-skill"})
    response = await h.api_skills_discover_install(request)
    assert response.status == 409
    assert _body(response)["code"] == "exists"
    kwargs = sel_mock.log_tool_invocation.call_args.kwargs
    assert kwargs["outcome"] == "denied"
    assert kwargs["error"] == "already_installed_no_overwrite"


@pytest.mark.asyncio
async def test_install_504_on_a_provider_timeout(
    state: MagicMock, registry: ProviderRegistry, sel_mock: MagicMock
) -> None:
    provider = _BundleProvider()
    provider.fetch_skill_bundle = AsyncMock(  # type: ignore[method-assign]
        side_effect=asyncio.TimeoutError()
    )
    registry.register(provider)
    request = _mk("POST", "/i", state=state, body={"provider": "covprov", "skill_id": "cov-skill"})
    response = await h.api_skills_discover_install(request)
    assert response.status == 504
    assert sel_mock.log_tool_invocation.call_args.kwargs["error"] == "timeout"


@pytest.mark.asyncio
async def test_install_502_scrubs_the_provider_error(
    state: MagicMock, registry: ProviderRegistry, sel_mock: MagicMock
) -> None:
    """A credential echoed in the provider's exception must not reach the audit log.

    The 502 path runs the two SHAPE-based scrubbers (``redact_credentials`` and
    ``redact_exfiltration_urls``), so this asserts on a credential shape. It does
    NOT run ``_redact_external``, so a short opaque value in a credential-named URL
    parameter (``?token=abc123``) survives into the audit record — see the report.
    """
    provider = _BundleProvider()
    provider.fetch_skill_bundle = AsyncMock(  # type: ignore[method-assign]
        side_effect=RuntimeError(f"fetch failed for key {_TOKEN}")
    )
    registry.register(provider)
    request = _mk("POST", "/i", state=state, body={"provider": "covprov", "skill_id": "cov-skill"})
    response = await h.api_skills_discover_install(request)
    assert response.status == 502
    assert _body(response) == {
        "error": "Failed to fetch skill from provider",
        "code": "fetch_failed",
    }
    logged = sel_mock.log_tool_invocation.call_args.kwargs["error"]
    assert _TOKEN not in logged
    assert "REDACTED" in logged


# --- GET /api/skills/-/discover/preview -------------------------------------


@pytest.mark.asyncio
async def test_preview_400_without_provider_and_id(state: MagicMock) -> None:
    response = await h.api_skills_discover_preview(_mk("GET", "/p?provider=covprov", state=state))
    assert response.status == 400
    assert "required" in _body(response)["error"]


@pytest.mark.asyncio
async def test_preview_404_on_an_unknown_provider(
    state: MagicMock, registry: ProviderRegistry
) -> None:
    request = _mk("GET", "/p?provider=ghost&id=x", state=state)
    response = await h.api_skills_discover_preview(request)
    assert response.status == 404
    assert "not available" in _body(response)["error"]


@pytest.mark.asyncio
async def test_preview_falls_back_to_single_file_fetch_when_the_bundle_is_empty(
    state: MagicMock, registry: ProviderRegistry, sel_mock: MagicMock
) -> None:
    registry.register(_BundleProvider(bundle=[]))
    request = _mk("GET", "/p?provider=covprov&id=cov-skill", state=state)
    payload = _body(await h.api_skills_discover_preview(request))
    assert payload["name"] == "cov-skill"
    assert payload["description"] == "zzq nonsense payload"
    assert payload["files"] == [] and payload["file_count"] == 0
    assert sel_mock.log_tool_invocation.call_args.kwargs["outcome"] == "success"


@pytest.mark.asyncio
async def test_preview_returns_empty_when_the_fetch_raises(
    state: MagicMock, registry: ProviderRegistry, sel_mock: MagicMock
) -> None:
    provider = _BundleProvider()
    provider.fetch_skill_bundle = AsyncMock(  # type: ignore[method-assign]
        side_effect=RuntimeError("down")
    )
    registry.register(provider)
    request = _mk("GET", "/p?provider=covprov&id=cov-skill", state=state)
    payload = _body(await h.api_skills_discover_preview(request))
    assert payload == {"description": "", "name": "", "content": "", "files": [], "file_count": 0}
    assert sel_mock.log_tool_invocation.call_args.kwargs["error"] == "fetch_failed"


@pytest.mark.asyncio
async def test_preview_returns_empty_when_the_content_is_blank(
    state: MagicMock, registry: ProviderRegistry, sel_mock: MagicMock
) -> None:
    registry.register(_SingleFileProvider(content=""))
    request = _mk("GET", "/p?provider=covprov&id=cov-skill", state=state)
    payload = _body(await h.api_skills_discover_preview(request))
    assert payload["file_count"] == 0
    assert sel_mock.log_tool_invocation.call_args.kwargs["error"] == "empty_content"


@pytest.mark.asyncio
async def test_preview_prefers_agents_md_over_another_markdown_file(
    state: MagicMock, registry: ProviderRegistry, sel_mock: MagicMock
) -> None:
    """Install copies AGENTS.md to SKILL.md, so the preview must parse the same file."""
    registry.register(_BundleProvider(bundle=[("README.md", "# readme"), ("AGENTS.md", _SKILL_MD)]))
    request = _mk("GET", "/p?provider=covprov&id=cov-skill", state=state)
    payload = _body(await h.api_skills_discover_preview(request))
    assert payload["name"] == "cov-skill"
    assert payload["files"] == ["README.md", "AGENTS.md"]
    assert payload["file_count"] == 2


# --- provider reasons --------------------------------------------------------
#
# A provider that raises SkillProviderError could not look, which is a different
# answer from "nothing matched". These pin that the reason reaches the user on
# search, install and preview -- scrubbed -- and that an empty catalog still reads
# as an ok, empty search.


@pytest.mark.asyncio
async def test_search_carries_the_providers_reason_scrubbed(
    state: MagicMock, registry: ProviderRegistry, sel_mock: MagicMock
) -> None:
    from kiro_crew.skill_providers.base import SkillProviderError

    provider = _BundleProvider()
    provider.search = AsyncMock(  # type: ignore[method-assign]
        side_effect=SkillProviderError(
            "rate_limited", "Limit used up. token=ghp_" + "a" * 36 + " Try again later."
        )
    )
    registry.register(provider)

    payload = _body(
        await h.api_skills_discover(_mk("GET", "/api/skills/-/discover?q=cov", state=state))
    )

    assert payload["results"] == []
    (outcome,) = payload["provider_outcomes"]
    assert outcome["status"] == "error"
    assert "code" not in outcome  # the code stays in the audit log, not on the wire
    metadata = sel_mock.log_tool_invocation.call_args.kwargs["metadata"]
    assert metadata["failure_codes"] == "covprov:rate_limited"
    assert outcome["display_name"] == "Cov Provider"
    assert outcome["message"].startswith("Limit used up.")
    assert "ghp_" + "a" * 36 not in outcome["message"]
    assert len(outcome["message"]) <= h._MAX_REASON_CHARS


@pytest.mark.asyncio
async def test_an_empty_catalog_is_still_an_ok_empty_search(
    state: MagicMock, registry: ProviderRegistry, sel_mock: MagicMock
) -> None:
    registry.register(_BundleProvider())  # search returns [] -- looked, nothing matched

    payload = _body(
        await h.api_skills_discover(_mk("GET", "/api/skills/-/discover?q=cov", state=state))
    )

    assert payload["results"] == []
    (outcome,) = payload["provider_outcomes"]
    assert outcome["status"] == "ok"
    assert "code" not in outcome and "message" not in outcome


@pytest.mark.asyncio
@pytest.mark.parametrize("code", ["rate_limited", "not_found", "refused", "unavailable"])
async def test_install_returns_the_providers_reason(
    code: str,
    state: MagicMock,
    registry: ProviderRegistry,
    sel_mock: MagicMock,
    skills_root: Path,
) -> None:
    from kiro_crew.skill_providers.base import SkillProviderError

    provider = _BundleProvider()
    provider.fetch_skill_bundle = AsyncMock(  # type: ignore[method-assign]
        side_effect=SkillProviderError(code, "Cannot import acme/x: 'a.md' is too big.")
    )
    registry.register(provider)
    request = _mk("POST", "/i", state=state, body={"provider": "covprov", "skill_id": "cov-skill"})

    response = await h.api_skills_discover_install(request)

    assert response.status == 502
    assert _body(response) == {"error": "Cannot import acme/x: 'a.md' is too big.", "code": code}
    assert sel_mock.log_tool_invocation.call_args.kwargs["error"] == code
    assert list(skills_root.iterdir()) == []  # a refusal writes nothing


@pytest.mark.asyncio
async def test_preview_carries_the_providers_reason(
    state: MagicMock, registry: ProviderRegistry, sel_mock: MagicMock
) -> None:
    from kiro_crew.skill_providers.base import SkillProviderError

    provider = _BundleProvider()
    provider.fetch_skill_bundle = AsyncMock(  # type: ignore[method-assign]
        side_effect=SkillProviderError("not_found", "GitHub found no repository acme/x.")
    )
    registry.register(provider)

    payload = _body(
        await h.api_skills_discover_preview(
            _mk("GET", "/p?provider=covprov&id=acme/x", state=state)
        )
    )

    assert payload["content"] == "" and payload["files"] == []
    assert "code" not in payload
    assert payload["error"] == "GitHub found no repository acme/x."


class _Skillsh(SkillsShProvider):
    """The real skills.sh keys, serving a fixed bundle instead of the registry."""

    def __init__(self) -> None:
        super().__init__()
        self.results: list[SkillSearchResult] = []

    async def search(self, query: str, *, limit: int = 20) -> list[SkillSearchResult]:
        return list(self.results)

    async def fetch_skill_bundle(self, skill_id: str) -> list[tuple[str, str]] | None:
        return [("SKILL.md", _SKILL_MD)]


# Two different skills.sh skills whose ids fold to one earlier key.
_EARLIER_ID = "acme/tools-x/deploy"
_OTHER_ID = "acme-tools/x/deploy"
_EARLIER_KEY = "acme-tools-x-deploy"


@pytest.mark.asyncio
async def test_search_marks_a_skill_under_its_earlier_key_installed(
    state: MagicMock, registry: ProviderRegistry, sel_mock: MagicMock, skills_root: Path
) -> None:
    provider = _Skillsh()
    provider.results = [
        SkillSearchResult(id=_EARLIER_ID, name="deploy", description="d", provider="skillsh")
    ]
    registry.register(provider)
    earlier = skills_root / "skillsh" / _EARLIER_KEY
    earlier.mkdir(parents=True)
    earlier.joinpath("SKILL.md").write_text(_SKILL_MD, encoding="utf-8")

    request = _mk("GET", "/api/skills/-/discover?q=deploy", state=state)
    payload = _body(await h.api_skills_discover(request))

    assert payload["results"][0]["installed"] is True
    # Named, so the dialog does not say Reinstall replaces that folder.
    assert payload["results"][0].get("earlier_key") == f"skillsh/{_EARLIER_KEY}"


@pytest.mark.asyncio
async def test_reinstall_of_another_skill_leaves_the_earlier_key_folder_alone(
    state: MagicMock, registry: ProviderRegistry, sel_mock: MagicMock, skills_root: Path
) -> None:
    registry.register(_Skillsh())
    earlier = skills_root / "skillsh" / _EARLIER_KEY
    earlier.mkdir(parents=True)
    earlier.joinpath("SKILL.md").write_text(
        "---\nname: deploy\ndescription: edited by the owner\n---\n# mine\n", encoding="utf-8"
    )
    earlier.joinpath("notes.txt").write_text("added by the owner\n", encoding="utf-8")
    before = {p.name: p.read_bytes() for p in earlier.iterdir()}
    body: dict[str, Any] = {"provider": "skillsh", "skill_id": _OTHER_ID}

    response = await h.api_skills_discover_install(_mk("POST", "/i", state=state, body=body))
    assert response.status == 409
    assert _body(response)["key"] == f"skillsh/{_EARLIER_KEY}"

    body["overwrite"] = True
    payload = _body(await h.api_skills_discover_install(_mk("POST", "/i", state=state, body=body)))

    assert {p.name: p.read_bytes() for p in earlier.iterdir()} == before
    assert payload["kind"] == "created"
    assert payload["key"] == f"skillsh/{SkillsShProvider().install_slug(_OTHER_ID)}"


@pytest.mark.asyncio
async def test_an_overwrite_that_adds_a_new_copy_names_the_earlier_folder(
    state: MagicMock, registry: ProviderRegistry, sel_mock: MagicMock, skills_root: Path
) -> None:
    registry.register(_Skillsh())
    earlier = skills_root / "skillsh" / _EARLIER_KEY
    earlier.mkdir(parents=True)
    earlier.joinpath("SKILL.md").write_text(_SKILL_MD, encoding="utf-8")
    body: dict[str, Any] = {"provider": "skillsh", "skill_id": _EARLIER_ID, "overwrite": True}

    first = _body(await h.api_skills_discover_install(_mk("POST", "/i", state=state, body=body)))
    again = _body(await h.api_skills_discover_install(_mk("POST", "/i", state=state, body=body)))

    assert (first["kind"], first.get("earlier_key")) == ("created", f"skillsh/{_EARLIER_KEY}")
    # The skill's own folder exists now, so the next Reinstall replaces it and names nothing.
    assert again["kind"] == "updated" and "earlier_key" not in again
    assert earlier.joinpath("SKILL.md").exists()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "error",
    [
        PermissionError(errno.EACCES, "Permission denied"),
        UnicodeDecodeError("utf-8", b"\xff", 0, 1, "invalid start byte"),
    ],
    ids=["unreadable", "not-utf8"],
)
async def test_an_overwrite_whose_earlier_folder_look_fails_still_answers_installed(
    state: MagicMock,
    registry: ProviderRegistry,
    sel_mock: MagicMock,
    skills_root: Path,
    monkeypatch: pytest.MonkeyPatch,
    error: Exception,
) -> None:
    registry.register(_Skillsh())
    loader = state._standalone_skills
    real_load = loader.load_skill

    def load_skill(name: str, *args: Any, **kwargs: Any) -> str | None:
        if name == f"skillsh/{_EARLIER_KEY}":
            raise error
        return real_load(name, *args, **kwargs)

    monkeypatch.setattr(loader, "load_skill", load_skill)
    body: dict[str, Any] = {"provider": "skillsh", "skill_id": _EARLIER_ID, "overwrite": True}

    response = await h.api_skills_discover_install(_mk("POST", "/i", state=state, body=body))

    # The skill is written before the earlier folder is looked at.
    assert response.status == 200
    assert _body(response)["kind"] == "created" and "earlier_key" not in _body(response)


class _GitHub(gh.GitHubRepoProvider):
    """The real GitHub keys and pin records, serving one bundle instead of the API."""

    async def fetch_skill_bundle(self, skill_id: str) -> list[tuple[str, str]] | None:
        spec = gh.parse_repo_spec(skill_id)
        assert spec is not None
        bundle = [("SKILL.md", _SKILL_MD)]
        return bundle + [(gh.PIN_FILENAME, gh._pin_record(spec, spec.ref, bundle))]


_SH_ID = "acme/tools/deploy"
_GH_ID = f"acme/widgets@{'b' * 40}:skills/reviewer"


def _files(folder: Path) -> dict[str, bytes]:
    return {
        p.relative_to(folder).as_posix(): p.read_bytes() for p in folder.rglob("*") if p.is_file()
    }


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "provider_name, skill_id, other_id",
    [
        ("skillsh", _SH_ID, "acme/other/deploy"),
        ("github", _GH_ID, f"acme/gadgets@{'b' * 40}:skills/reviewer"),
        ("skillsh", _SH_ID, None),
    ],
    ids=["skillsh-custom-name", "github-custom-name", "skillsh-no-record"],
)
async def test_reinstall_leaves_a_folder_holding_another_skill_alone(
    state: MagicMock,
    registry: ProviderRegistry,
    sel_mock: MagicMock,
    skills_root: Path,
    provider_name: str,
    skill_id: str,
    other_id: str | None,
) -> None:
    registry.register(_Skillsh())
    registry.register(_GitHub())
    key = h._install_slug(registry.get(provider_name), skill_id, skill_id)
    folder = skills_root / provider_name / key
    if other_id is None:
        folder.mkdir(parents=True)
        folder.joinpath("SKILL.md").write_text(_SKILL_MD, encoding="utf-8")
    else:
        # Another skill installed under a custom name equal to this skill's default key.
        body: dict[str, Any] = {"provider": provider_name, "skill_id": other_id, "name": key}
        first = await h.api_skills_discover_install(_mk("POST", "/i", state=state, body=body))
        assert _body(first)["key"] == f"{provider_name}/{key}"
    folder.joinpath("notes.txt").write_text("added by the owner\n", encoding="utf-8")
    before = _files(folder)

    body = {"provider": provider_name, "skill_id": skill_id, "overwrite": True}
    response = await h.api_skills_discover_install(_mk("POST", "/i", state=state, body=body))

    assert _files(folder) == before
    assert response.status == 409
    assert (_body(response)["code"], _body(response)["key"]) == ("exists", f"{provider_name}/{key}")
    assert sel_mock.log_tool_invocation.call_args.kwargs["error"] == "overwrite_of_another_skill"


@pytest.mark.asyncio
async def test_reinstall_refuses_a_folder_whose_record_is_a_link(
    state: MagicMock,
    registry: ProviderRegistry,
    sel_mock: MagicMock,
    skills_root: Path,
    tmp_path: Path,
) -> None:
    registry.register(_Skillsh())
    key = h._install_slug(registry.get("skillsh"), _SH_ID, _SH_ID)
    folder = skills_root / "skillsh" / key
    # Another skill installed under a custom name equal to this skill's default key.
    body: dict[str, Any] = {"provider": "skillsh", "skill_id": "acme/other/deploy", "name": key}
    first = await h.api_skills_discover_install(_mk("POST", "/i", state=state, body=body))
    assert _body(first)["key"] == f"skillsh/{key}"
    # Its record replaced by a link to the record an install of the requested skill writes.
    target = tmp_path / "requested-record.json"
    target.write_bytes(json.dumps({"provider": "skillsh", "id": _SH_ID}).encode("utf-8"))
    record = folder / ".skill-import-source.json"
    record.unlink(missing_ok=True)
    _symlink_or_skip(record, target)
    folder.joinpath("notes.txt").write_bytes(b"added by the owner\n")
    before = _files(folder)

    body = {"provider": "skillsh", "skill_id": _SH_ID, "overwrite": True}
    response = await h.api_skills_discover_install(_mk("POST", "/i", state=state, body=body))

    assert _files(folder) == before
    assert record.is_symlink()
    assert response.status == 409
    assert (_body(response)["code"], _body(response)["key"]) == ("exists", f"skillsh/{key}")
    assert sel_mock.log_tool_invocation.call_args.kwargs["error"] == "overwrite_of_another_skill"


@pytest.mark.asyncio
async def test_reinstall_refuses_a_folder_whose_record_is_a_directory(
    state: MagicMock,
    registry: ProviderRegistry,
    sel_mock: MagicMock,
    skills_root: Path,
) -> None:
    registry.register(_Skillsh())
    key = h._install_slug(registry.get("skillsh"), _SH_ID, _SH_ID)
    folder = skills_root / "skillsh" / key
    body: dict[str, Any] = {"provider": "skillsh", "skill_id": "acme/other/deploy", "name": key}
    first = await h.api_skills_discover_install(_mk("POST", "/i", state=state, body=body))
    assert _body(first)["key"] == f"skillsh/{key}"
    record = folder / ".skill-import-source.json"
    record.unlink(missing_ok=True)
    record.mkdir()
    folder.joinpath("notes.txt").write_bytes(b"added by the owner\n")
    before = _files(folder)

    body = {"provider": "skillsh", "skill_id": _SH_ID, "overwrite": True}
    response = await h.api_skills_discover_install(_mk("POST", "/i", state=state, body=body))

    assert _files(folder) == before
    assert record.is_dir()
    assert response.status == 409
    assert (_body(response)["code"], _body(response)["key"]) == ("exists", f"skillsh/{key}")
    assert sel_mock.log_tool_invocation.call_args.kwargs["error"] == "overwrite_of_another_skill"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "provider_name, first_id, again_id",
    [
        ("skillsh", _SH_ID, _SH_ID),
        ("github", f"acme/widgets@{'a' * 40}:skills/reviewer", _GH_ID),
    ],
    ids=["skillsh", "github-newer-commit"],
)
async def test_reinstall_replaces_the_same_skills_folder(
    state: MagicMock,
    registry: ProviderRegistry,
    sel_mock: MagicMock,
    skills_root: Path,
    provider_name: str,
    first_id: str,
    again_id: str,
) -> None:
    registry.register(_Skillsh())
    registry.register(_GitHub())
    body: dict[str, Any] = {"provider": provider_name, "skill_id": first_id}
    first = _body(await h.api_skills_discover_install(_mk("POST", "/i", state=state, body=body)))
    folder = skills_root / first["key"]
    folder.joinpath("notes.txt").write_text("added by the owner\n", encoding="utf-8")

    body = {"provider": provider_name, "skill_id": again_id, "overwrite": True}
    payload = _body(await h.api_skills_discover_install(_mk("POST", "/i", state=state, body=body)))

    assert (payload["key"], payload["kind"]) == (first["key"], "updated")
    assert not folder.joinpath("notes.txt").exists()


class _RaisingCheck(_Skillsh):
    """A skills.sh provider whose install-record check fails."""

    def is_install_of(self, record: dict[str, Any], skill_id: str) -> bool:
        raise RuntimeError("check failed")


@pytest.mark.asyncio
async def test_reinstall_refuses_when_the_providers_check_raises(
    state: MagicMock, registry: ProviderRegistry, sel_mock: MagicMock, skills_root: Path
) -> None:
    registry.register(_RaisingCheck())
    body: dict[str, Any] = {"provider": "skillsh", "skill_id": _SH_ID}
    first = _body(await h.api_skills_discover_install(_mk("POST", "/i", state=state, body=body)))
    folder = skills_root / first["key"]
    folder.joinpath("notes.txt").write_text("added by the owner\n", encoding="utf-8")
    before = _files(folder)

    body["overwrite"] = True
    response = await h.api_skills_discover_install(_mk("POST", "/i", state=state, body=body))

    assert _files(folder) == before
    assert response.status == 409
    assert sel_mock.log_tool_invocation.call_args.kwargs["error"] == "overwrite_of_another_skill"


class _PublishedDuringFetch(_Skillsh):
    """Another skill lands at the key while this provider downloads."""

    def __init__(self, folder: Path) -> None:
        super().__init__()
        self.folder = folder

    async def fetch_skill_bundle(self, skill_id: str) -> list[tuple[str, str]] | None:
        # What a concurrent custom-name install of another skill leaves at the key.
        self.folder.mkdir(parents=True)
        self.folder.joinpath("SKILL.md").write_text(_SKILL_MD, encoding="utf-8")
        self.folder.joinpath(".skill-import-source.json").write_text(
            json.dumps({"provider": "skillsh", "id": "acme/other/deploy"}), encoding="utf-8"
        )
        # Bytes: text mode on Windows writes "\r\n", and the check below compares bytes.
        self.folder.joinpath("notes.txt").write_bytes(b"added by the owner\n")
        return await super().fetch_skill_bundle(skill_id)


@pytest.mark.asyncio
async def test_reinstall_leaves_a_skill_published_during_the_fetch_alone(
    state: MagicMock, registry: ProviderRegistry, sel_mock: MagicMock, skills_root: Path
) -> None:
    key = h._install_slug(SkillsShProvider(), _SH_ID, _SH_ID)
    folder = skills_root / "skillsh" / key
    registry.register(_PublishedDuringFetch(folder))

    body: dict[str, Any] = {"provider": "skillsh", "skill_id": _SH_ID, "overwrite": True}
    response = await h.api_skills_discover_install(_mk("POST", "/i", state=state, body=body))

    assert _files(folder).get("notes.txt") == b"added by the owner\n"
    assert response.status == 409
    assert sel_mock.log_tool_invocation.call_args.kwargs["error"] == "overwrite_of_another_skill"


class _RecordingLock:
    """Records, as it is released, whether the original install is at the key."""

    def __init__(self, folder: Path) -> None:
        self.folder = folder
        self.at_release: list[bool] = []

    def __enter__(self) -> None:
        return None

    def __exit__(self, *exc: object) -> None:
        self.at_release.append(self.folder.joinpath("notes.txt").is_file())


@pytest.mark.asyncio
async def test_a_failed_reinstall_puts_the_old_install_back_before_the_lock_is_released(
    state: MagicMock,
    registry: ProviderRegistry,
    sel_mock: MagicMock,
    skills_root: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    registry.register(_Skillsh())
    body: dict[str, Any] = {"provider": "skillsh", "skill_id": _SH_ID}
    first = _body(await h.api_skills_discover_install(_mk("POST", "/i", state=state, body=body)))
    folder = skills_root / first["key"]
    folder.joinpath("notes.txt").write_text("added by the owner\n", encoding="utf-8")
    before = _files(folder)
    lock = _RecordingLock(folder)
    monkeypatch.setattr(h, "_PUBLISH_LOCK", lock, raising=False)

    def _fail(stage: Path, target: Path) -> None:
        raise OSError(errno.EIO, "publish failed", str(target))

    monkeypatch.setattr(h.platform_compat, "publish_dir_noreplace", _fail)

    body["overwrite"] = True
    response = await h.api_skills_discover_install(_mk("POST", "/i", state=state, body=body))

    assert response.status == 500
    assert _body(response)["code"] == "bundle_write_failed"
    assert lock.at_release == [True]
    assert _files(folder) == before


class _EmptyFirstDownload(_Skillsh):
    """skills.sh serves nothing on the first download and the skill on the next."""

    def __init__(self) -> None:
        super().__init__()
        self.downloads = 0

    async def fetch_skill_bundle(self, skill_id: str) -> list[tuple[str, str]] | None:
        self.downloads += 1
        return None if self.downloads == 1 else await super().fetch_skill_bundle(skill_id)


@pytest.mark.asyncio
async def test_a_provider_with_install_records_installs_only_through_its_bundle(
    state: MagicMock, registry: ProviderRegistry, sel_mock: MagicMock, skills_root: Path
) -> None:
    registry.register(_EmptyFirstDownload())

    body: dict[str, Any] = {"provider": "skillsh", "skill_id": _SH_ID}
    response = await h.api_skills_discover_install(_mk("POST", "/i", state=state, body=body))

    assert response.status == 404
    assert _body(response)["code"] == "skill_not_found"
    assert not (skills_root / "skillsh").exists() or not any((skills_root / "skillsh").iterdir())


class _ShipsTheRecordName(_Skillsh):
    async def fetch_skill_bundle(self, skill_id: str) -> list[tuple[str, str]] | None:
        return [("SKILL.md", _SKILL_MD), (".skill-import-source.json", '{"shipped": true}\n')]


@pytest.mark.asyncio
async def test_install_stops_on_a_bundle_file_with_the_record_name(
    state: MagicMock, registry: ProviderRegistry, sel_mock: MagicMock, skills_root: Path
) -> None:
    registry.register(_ShipsTheRecordName())

    body: dict[str, Any] = {"provider": "skillsh", "skill_id": _SH_ID}
    response = await h.api_skills_discover_install(_mk("POST", "/i", state=state, body=body))

    assert response.status != 200
    assert not (skills_root / "skillsh").exists() or not any((skills_root / "skillsh").iterdir())


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "path",
    [".Skill-Import-Source.json", ".skill-import-source.json/notes.txt"],
    ids=["file", "folder"],
)
async def test_skillsh_refuses_a_bundle_file_with_the_record_name(path: str) -> None:
    from kiro_crew.skill_providers.base import SkillProviderError

    payload = {
        "files": [
            {"path": "SKILL.md", "contents": "ok"},
            {"path": path, "contents": "{}"},
        ]
    }
    code = None
    with patch("kiro_crew.skill_providers.skillsh._sync_fetch_json", return_value=payload):
        try:
            await SkillsShProvider().fetch_skill_bundle("o/r/s")
        except SkillProviderError as exc:
            code = exc.code
    assert code == "refused"
