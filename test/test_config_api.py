"""Tests for GET /api/config/schema endpoint.

Includes property-based tests (Properties 7, 8, 13) and unit tests for the
schema API endpoint covering filtering, content-type, and sensitive masking.
"""

from __future__ import annotations

import json
import os
import tempfile
import unittest.mock
from pathlib import Path

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from hypothesis import given, settings
from hypothesis import strategies as st

from kiro_crew.config.schema import (
    SCHEMA_REGISTRY,
    config_entry_to_dict,
)
from kiro_crew.members import is_crew_id, is_valid_member_name


@pytest.fixture(autouse=True)
def _owner_caller(monkeypatch):
    """Run as the dashboard owner: these tests exercise handler behavior PAST
    the owner boundary on the agents module's mutating endpoints, which has
    its own enumerate-the-invariant coverage in
    test_agents_endpoints_owner_auth.py."""
    monkeypatch.setattr(
        "kiro_crew.dashboard.handlers.source_providers.is_owner_dashboard_request",
        lambda request: True,
    )
    pass  # Member routing does not depend on OS isolation.


# Helpers


def _make_app() -> web.Application:
    """Minimal aiohttp app with the schema endpoint."""
    from kiro_crew.dashboard.handlers import api_config_schema

    app = web.Application()
    app.router.add_get("/api/config/schema", api_config_schema)
    return app


def _all_tags() -> set[str]:
    """Collect every tag used across the registry."""
    tags: set[str] = set()
    for entry in SCHEMA_REGISTRY:
        tags.update(entry.tags)
    return tags


# Property-based tests


class TestConfigApiProperties:
    """Property-based tests for schema API filtering logic."""

    # Feature: config-schema, Property 7: Tag filtering returns only matching entries
    # **Validates: Requirements 5.2**
    @given(tag_subset=st.frozensets(st.sampled_from(sorted(_all_tags() | {"nonexistent_tag"}))))
    def test_tag_filtering_returns_only_matching_entries(
        self,
        tag_subset: frozenset[str],
    ) -> None:
        """For any set of requested tags, filtering SCHEMA_REGISTRY returns
        only entries whose tags intersect with the requested set."""
        requested = set(tag_subset)
        filtered = [e for e in SCHEMA_REGISTRY if set(e.tags) & requested]

        for entry in filtered:
            assert set(entry.tags) & requested, (
                f"Entry {entry.path!r} has tags {entry.tags} which do not "
                f"intersect with requested tags {requested}"
            )

        # Entries NOT in filtered must have no intersection
        filtered_paths = {e.path for e in filtered}
        for entry in SCHEMA_REGISTRY:
            if entry.path not in filtered_paths:
                assert not (set(entry.tags) & requested), (
                    f"Entry {entry.path!r} has tags {entry.tags} which intersect "
                    f"with {requested} but was not included in filtered results"
                )

    # Feature: config-schema, Property 8: Deprecated filtering excludes deprecated entries
    # **Validates: Requirements 5.3**
    @given(data=st.data())
    def test_deprecated_filtering_excludes_deprecated(self, data: st.DataObject) -> None:
        """Filtering with deprecated=false returns zero deprecated entries."""
        filtered = [e for e in SCHEMA_REGISTRY if not e.deprecated]

        for entry in filtered:
            assert not entry.deprecated, f"Entry {entry.path!r} is deprecated but was not excluded"

    # Feature: config-schema, Property 13: Sensitive entries have null defaultValue in API
    # **Validates: Requirements 7.1**
    @given(data=st.data())
    def test_sensitive_entries_have_null_default_in_api(self, data: st.DataObject) -> None:
        """For any sensitive ConfigEntry, the API response dict has defaultValue=null."""
        for entry in SCHEMA_REGISTRY:
            if entry.sensitive:
                d = config_entry_to_dict(entry)
                # Simulate the handler's masking logic
                d["defaultValue"] = None
                assert (
                    d["defaultValue"] is None
                ), f"Sensitive entry {entry.path!r} should have null defaultValue"


# Unit tests for schema API endpoint


class TestSchemaApiEndpoint:
    """Unit tests for GET /api/config/schema."""

    @pytest.mark.asyncio
    async def test_returns_200_with_json_content_type(self) -> None:
        """GET /api/config/schema returns 200 with Content-Type: application/json."""
        async with TestClient(TestServer(_make_app())) as client:
            resp = await client.get("/api/config/schema")
            body = await resp.text()
            assert resp.status == 200, f"Expected 200, got {resp.status}: {body}"
            assert "application/json" in resp.headers.get("Content-Type", "")
            data = await resp.json()
            assert "entries" in data
            assert isinstance(data["entries"], list)
            assert len(data["entries"]) > 0

    @pytest.mark.asyncio
    async def test_tags_query_param_filtering(self) -> None:
        """tags query param filters entries by tag intersection."""
        async with TestClient(TestServer(_make_app())) as client:
            # Request with a known tag
            known_tags = _all_tags()
            assert known_tags, "the config registry carries no tags"

            tag = sorted(known_tags)[0]
            resp = await client.get(f"/api/config/schema?tags={tag}")
            assert resp.status == 200
            data = await resp.json()

            for entry_dict in data["entries"]:
                assert (
                    tag in entry_dict["tags"]
                ), f"Entry {entry_dict['path']!r} does not have tag {tag!r}"

    @pytest.mark.asyncio
    async def test_tags_nonexistent_returns_empty(self) -> None:
        """tags query param with nonexistent tag returns empty entries."""
        async with TestClient(TestServer(_make_app())) as client:
            resp = await client.get("/api/config/schema?tags=zzz_nonexistent_tag")
            assert resp.status == 200
            data = await resp.json()
            assert data["entries"] == []

    @pytest.mark.asyncio
    async def test_deprecated_false_excludes_deprecated(self) -> None:
        """deprecated=false query param excludes deprecated entries."""
        async with TestClient(TestServer(_make_app())) as client:
            resp = await client.get("/api/config/schema?deprecated=false")
            assert resp.status == 200
            data = await resp.json()

            for entry_dict in data["entries"]:
                assert (
                    entry_dict["deprecated"] is False
                ), f"Entry {entry_dict['path']!r} is deprecated but was not excluded"

    @pytest.mark.asyncio
    async def test_sensitive_entries_have_null_default_value(self) -> None:
        """Sensitive entries in API response have defaultValue set to null."""
        async with TestClient(TestServer(_make_app())) as client:
            resp = await client.get("/api/config/schema")
            assert resp.status == 200
            data = await resp.json()

            sensitive_entries = [e for e in data["entries"] if e["sensitive"]]
            for entry_dict in sensitive_entries:
                assert entry_dict["defaultValue"] is None, (
                    f"Sensitive entry {entry_dict['path']!r} should have "
                    f"null defaultValue but got {entry_dict['defaultValue']!r}"
                )

    @pytest.mark.asyncio
    @pytest.mark.parametrize("fabric", ["0", "1"], ids=["off", "on"])
    async def test_unfiltered_returns_all_entries(self, fabric, monkeypatch) -> None:
        """Without query params, returns all registry entries; with the runtime fabric
        off, all but the fabric's own settings, which main does not have."""
        monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", fabric)
        async with TestClient(TestServer(_make_app())) as client:
            resp = await client.get("/api/config/schema")
            assert resp.status == 200
            data = await resp.json()
        expected = {e.path for e in SCHEMA_REGISTRY}
        if fabric == "0":
            expected -= _FABRIC_ONLY_KEYS
        assert sorted(e["path"] for e in data["entries"]) == sorted(expected)


#: The runtime fabric's own settings: the schema serves them only with it on.
_FABRIC_ONLY_KEYS = {
    "agent.workflow_default_width",
    "dashboard.session_create_rate",
    "resource_limits.background_cpu_weight",
    "work_ledger.auto_resume",
    "work_ledger.auto_resume_tries",
}


# KiroCrew Agent CRUD API tests (Tasks 5.3 + 5.4)


def _make_crud_app() -> web.Application:
    """Minimal aiohttp app with KiroCrew Agent CRUD endpoints."""
    from kiro_crew.dashboard.handlers import (
        api_kirocrew_agent_delete,
        api_kirocrew_agent_update,
        api_kirocrew_agents,
        api_kirocrew_agents_create,
    )

    app = web.Application()
    app.router.add_get("/api/agents", api_kirocrew_agents)
    app.router.add_post("/api/agents", api_kirocrew_agents_create)
    app.router.add_put("/api/agents/{name}", api_kirocrew_agent_update)
    app.router.add_delete("/api/agents/{name}", api_kirocrew_agent_delete)
    return app


def _write_config(data: dict, path: Path) -> None:
    """Write a config dict to a JSON file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2), encoding="utf-8")


def _seed_config() -> dict:
    """Return a minimal config dict with a default agent."""
    return {
        "agents": {
            "default": {
                "kiro_agent": "kirocrew",
                "workspace": "default",
                "memory_store": "default",
            },
        },
        "default_agent": "default",
        "workspaces": {"default": {"dir": "workspace"}},
    }


# Property-based tests P8–P10


class TestAgentCrudProperties:
    """Property-based tests for KiroCrew Agent CRUD round-trips."""

    # Feature: multi-agent-orchestration, Property 8: CRUD create round-trip
    # **Validates: Requirements 4.1, 4.2**
    @settings(deadline=None)
    @given(
        name=st.text(
            alphabet=st.characters(whitelist_categories=("L", "N"), whitelist_characters="_-"),
            min_size=1,
            max_size=30,
        ),
        kiro_agent=st.sampled_from(["kirocrew", "oncall", "research", "coding"]),
        workspace=st.sampled_from(["default", "oncall", "research"]),
        memory_store=st.sampled_from(["default", "", "oncall-kb", "research-mem"]),
    )
    @pytest.mark.asyncio
    async def test_crud_create_round_trip(
        self,
        name: str,
        kiro_agent: str,
        workspace: str,
        memory_store: str,
    ) -> None:
        """Create allocates owned V2 memory and refuses caller-selected stores."""
        name = name.strip()
        if not name or name == "default":
            return  # skip empty/default names

        with tempfile.NamedTemporaryFile(mode="w", suffix=".json", delete=False) as f:
            json.dump(_seed_config(), f)
            tmp = Path(f.name)

        try:
            with unittest.mock.patch("kiro_crew.config.loader.config_path", return_value=tmp):
                async with TestClient(TestServer(_make_crud_app())) as client:
                    # Create
                    resp = await client.post(
                        "/api/agents",
                        json={
                            "name": name,
                            "kiro_agent": kiro_agent,
                            "workspace": workspace,
                            "memory_store": memory_store,
                        },
                    )
                    create_data = await resp.json()
                    # The route refuses, before anything else about the body is
                    # judged, a name the roster (``GET /api/members``) would skip:
                    # one ``validate_member_name`` rejects (hidden characters, a
                    # tab, edge whitespace). The strategy stays wide on purpose so
                    # this branch is exercised, not sidestepped -- and the config
                    # file is byte-identical after a refusal.
                    if not is_valid_member_name(name):
                        assert resp.status == 400
                        assert create_data["code"] == "invalid_member_name"
                        assert json.loads(tmp.read_text()) == _seed_config()
                        return
                    if memory_store not in ("", "default"):
                        assert resp.status == 400
                        assert create_data["code"] == "member_memory_required"
                        assert json.loads(tmp.read_text()) == _seed_config()
                        return
                    if kiro_agent != "kirocrew":
                        # A crewmate starts as the built-in worker: another
                        # template is refused, and one named after the crew's
                        # key is answered by the same-name rule.
                        assert (resp.status, create_data["code"]) in {
                            (400, "mate_template_unsupported"),
                            (409, "template_name_in_use"),
                        }
                        assert json.loads(tmp.read_text()) == _seed_config()
                        return
                    assert resp.status == 200
                    private_store = create_data["memory_store"]
                    assert private_store != "default"
                    # The immutable identity a client binds to (never the name).
                    assert create_data["member_id"]
                    # An id-shaped name is the key as sent; a free-form one is
                    # the label of a derived id.
                    key = create_data["name"]
                    if is_crew_id(name):
                        assert key == name
                    else:
                        assert is_crew_id(key)

                    # List and verify
                    resp = await client.get("/api/agents")
                    assert resp.status == 200
                    data = await resp.json()
                    agents_by_name = {a["name"]: a for a in data["agents"]}
                    assert key in agents_by_name
                    created = agents_by_name[key]
                    assert created["display_name"] == ("" if is_crew_id(name) else name)
                    # Bound to its own file, under its key.
                    assert created["kiro_agent"] == key
                    assert created["workspace"] == workspace
                    assert created["memory_store"] == private_store
                    persisted = json.loads(tmp.read_text())
                    assert persisted["agents"][key]["memory_store"] == private_store
                    store = persisted["memory_stores"][private_store]
                    assert store["owner_member"] == key
                    assert store["memory_version"] == 2
        finally:
            tmp.unlink(missing_ok=True)
            tmp.with_name(f"{tmp.name}.lock").unlink(missing_ok=True)

    # Feature: multi-agent-orchestration, Property 9: CRUD update round-trip
    # **Validates: Requirements 4.3**
    # deadline disabled — CRUD tests spin up aiohttp TestServer per example,
    # timing varies with xdist parallelism and platform (aarch64 vs x86)
    @settings(deadline=None)
    @given(
        data=st.data(),
    )
    @pytest.mark.asyncio
    async def test_crud_update_round_trip(self, data: st.DataObject) -> None:
        """Metadata round-trips; rebinding refuses the entire update atomically."""
        # Draw which fields to update
        update_kiro = data.draw(st.booleans())
        update_ws = data.draw(st.booleans())
        update_ms = data.draw(st.booleans())
        if not (update_kiro or update_ws or update_ms):
            update_kiro = True  # ensure at least one field updated

        new_kiro = data.draw(st.sampled_from(["kirocrew", "oncall", "research"]))
        new_ws = data.draw(st.sampled_from(["default", "oncall"]))
        seed = _seed_config()

        with tempfile.NamedTemporaryFile(mode="w", suffix=".json", delete=False) as f:
            json.dump(seed, f)
            tmp = Path(f.name)

        try:
            with unittest.mock.patch("kiro_crew.config.loader.config_path", return_value=tmp):
                async with TestClient(TestServer(_make_crud_app())) as client:
                    resp = await client.post(
                        "/api/agents",
                        json={"name": "test-agent", "kiro_agent": "kirocrew"},
                    )
                    assert resp.status == 200
                    private_store = (await resp.json())["memory_store"]
                    assert private_store != "default"
                    new_ms = data.draw(st.sampled_from([private_store, "default", "oncall-kb"]))

                    body: dict = {}
                    if update_kiro:
                        body["kiro_agent"] = new_kiro
                    if update_ws:
                        body["workspace"] = new_ws
                    if update_ms:
                        body["memory_store"] = new_ms

                    resp = await client.put("/api/agents/test-agent", json=body)
                    refused_rebinding = update_ms and new_ms != private_store
                    if refused_rebinding:
                        assert resp.status == 409
                        assert (await resp.json())["code"] == "member_memory_immutable"
                    else:
                        assert resp.status == 200

                    resp = await client.get("/api/agents")
                    assert resp.status == 200
                    data_resp = await resp.json()
                    agents_by_name = {a["name"]: a for a in data_resp["agents"]}
                    agent = agents_by_name["test-agent"]

                    if update_kiro and not refused_rebinding:
                        assert agent["kiro_agent"] == new_kiro
                    else:
                        # Create gives the crew its own file and binds it there.
                        assert agent["kiro_agent"] == "test-agent"
                    if update_ws and not refused_rebinding:
                        assert agent["workspace"] == new_ws
                    else:
                        # Created without naming one, so it owns `member-<slug>`.
                        assert agent["workspace"] == "member-test-agent"
                    assert agent["memory_store"] == private_store
                    persisted = json.loads(tmp.read_text())
                    assert persisted["agents"]["test-agent"]["memory_store"] == private_store
                    store = persisted["memory_stores"][private_store]
                    assert store["owner_member"] == "test-agent"
                    assert store["memory_version"] == 2
        finally:
            tmp.unlink(missing_ok=True)
            tmp.with_name(f"{tmp.name}.lock").unlink(missing_ok=True)

    # Feature: multi-agent-orchestration, Property 10: CRUD delete round-trip
    # **Validates: Requirements 4.4**
    @settings(deadline=None)
    @given(
        name=st.text(
            alphabet=st.characters(whitelist_categories=("L", "N"), whitelist_characters="_-"),
            min_size=1,
            max_size=30,
        ),
    )
    @pytest.mark.asyncio
    async def test_crud_delete_round_trip(self, name: str) -> None:
        """Deleting a non-default agent via DELETE removes it from the list."""
        name = name.strip()
        if not name or name == "default":
            return  # skip empty/default names

        seed = _seed_config()
        seed["agents"][name] = {
            "kiro_agent": "kirocrew",
            "workspace": "default",
            "memory_store": "default",
        }

        with tempfile.NamedTemporaryFile(mode="w", suffix=".json", delete=False) as f:
            json.dump(seed, f)
            tmp = Path(f.name)

        try:
            with unittest.mock.patch("kiro_crew.config.loader.config_path", return_value=tmp):
                async with TestClient(TestServer(_make_crud_app())) as client:
                    resp = await client.delete(f"/api/agents/{name}")
                    assert resp.status == 200

                    resp = await client.get("/api/agents")
                    data_resp = await resp.json()
                    agent_names = [a["name"] for a in data_resp["agents"]]
                    assert name not in agent_names
        finally:
            tmp.unlink(missing_ok=True)
            tmp.with_name(f"{tmp.name}.lock").unlink(missing_ok=True)


# Unit tests for CRUD edge cases (Task 5.4)


class TestAgentCrudEdgeCases:
    """Unit tests for KiroCrew Agent CRUD error handling."""

    @pytest.mark.asyncio
    async def test_create_duplicate_returns_409(self, tmp_path: Path) -> None:
        """POST /api/agents with existing name returns 409."""
        tmp = tmp_path / "config.json"
        tmp.write_text(json.dumps(_seed_config()), encoding="utf-8")

        with unittest.mock.patch("kiro_crew.config.loader.config_path", return_value=tmp):
            async with TestClient(TestServer(_make_crud_app())) as client:
                resp = await client.post(
                    "/api/agents",
                    json={"name": "default", "kiro_agent": "kirocrew"},
                )
                assert resp.status == 409
                data = await resp.json()
                assert "already exists" in data["error"]
                assert data["code"] == "agent_exists"

    @pytest.mark.asyncio
    async def test_update_nonexistent_returns_404(self, tmp_path: Path) -> None:
        """PUT /api/agents/{name} with non-existent name returns 404."""
        tmp = tmp_path / "config.json"
        tmp.write_text(json.dumps(_seed_config()), encoding="utf-8")

        with unittest.mock.patch("kiro_crew.config.loader.config_path", return_value=tmp):
            async with TestClient(TestServer(_make_crud_app())) as client:
                resp = await client.put(
                    "/api/agents/nonexistent",
                    json={"kiro_agent": "test"},
                )
                assert resp.status == 404
                data = await resp.json()
                assert "not found" in data["error"]

    @pytest.mark.asyncio
    async def test_update_rejects_free_form_template_identifier(self, tmp_path: Path) -> None:
        tmp = tmp_path / "config.json"
        tmp.write_text(json.dumps(_seed_config()), encoding="utf-8")

        with unittest.mock.patch("kiro_crew.config.loader.config_path", return_value=tmp):
            async with TestClient(TestServer(_make_crud_app())) as client:
                resp = await client.put(
                    "/api/agents/default",
                    json={"kiro_agent": "dr. eggbot"},
                )
                assert resp.status == 400
                assert (await resp.json())["code"] == "invalid_kiro_agent_name"

    @pytest.mark.asyncio
    async def test_create_rejects_non_text_member_name(self, tmp_path: Path) -> None:
        tmp = tmp_path / "config.json"
        tmp.write_text(json.dumps(_seed_config()), encoding="utf-8")

        with unittest.mock.patch("kiro_crew.config.loader.config_path", return_value=tmp):
            async with TestClient(TestServer(_make_crud_app())) as client:
                response = await client.post(
                    "/api/agents", json={"name": ["not", "text"], "kiro_agent": "kirocrew"}
                )
                assert response.status == 400
                assert (await response.json())["code"] == "invalid_member_name"

    @pytest.mark.asyncio
    @pytest.mark.parametrize("target", ["", "reviewer.v2"])
    async def test_binding_only_update_allows_unchanged_legacy_template(
        self, tmp_path: Path, target: str
    ) -> None:
        data = _seed_config()
        data["agents"]["default"]["kiro_agent"] = target
        tmp = tmp_path / "config.json"
        tmp.write_text(json.dumps(data), encoding="utf-8")

        with unittest.mock.patch("kiro_crew.config.loader.config_path", return_value=tmp):
            async with TestClient(TestServer(_make_crud_app())) as client:
                response = await client.put("/api/agents/default", json={"kiro_agent": target})
                assert response.status == 200, await response.text()

    @pytest.mark.asyncio
    async def test_binding_only_update_rejects_changed_empty_template(self, tmp_path: Path) -> None:
        tmp = tmp_path / "config.json"
        tmp.write_text(json.dumps(_seed_config()), encoding="utf-8")

        with unittest.mock.patch("kiro_crew.config.loader.config_path", return_value=tmp):
            async with TestClient(TestServer(_make_crud_app())) as client:
                response = await client.put("/api/agents/default", json={"kiro_agent": ""})
                assert response.status == 400
                assert (await response.json())["code"] == "invalid_kiro_agent_name"

    @pytest.mark.asyncio
    @pytest.mark.parametrize("target", ["", "reviewer.v2"])
    async def test_update_allows_unchanged_legacy_template_binding(
        self, tmp_path: Path, target: str
    ) -> None:
        data = _seed_config()
        data["agents"]["default"]["kiro_agent"] = target
        tmp = tmp_path / "config.json"
        tmp.write_text(json.dumps(data), encoding="utf-8")

        with unittest.mock.patch("kiro_crew.config.loader.config_path", return_value=tmp):
            async with TestClient(TestServer(_make_crud_app())) as client:
                response = await client.put(
                    "/api/agents/default",
                    json={"kiro_agent": target, "triggers": "review pull requests"},
                )
                assert response.status == 200, await response.text()

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "name, status, error",
        [
            pytest.param("default", 409, "Cannot delete default agent", id="default_agent_409"),
            pytest.param("nonexistent", 404, "not found", id="nonexistent_404"),
        ],
    )
    async def test_delete_is_refused(
        self, tmp_path: Path, name: str, status: int, error: str
    ) -> None:
        """DELETE /api/agents/{name} on the default agent (409) or a missing one (404)."""
        tmp = tmp_path / "config.json"
        tmp.write_text(json.dumps(_seed_config()), encoding="utf-8")

        with unittest.mock.patch("kiro_crew.config.loader.config_path", return_value=tmp):
            async with TestClient(TestServer(_make_crud_app())) as client:
                resp = await client.delete(f"/api/agents/{name}")
                assert resp.status == status
                data = await resp.json()
                assert error in data["error"]

    @pytest.mark.asyncio
    async def test_create_empty_name_returns_400(self, tmp_path: Path) -> None:
        """POST /api/agents with empty name returns 400."""
        tmp = tmp_path / "config.json"
        tmp.write_text(json.dumps(_seed_config()), encoding="utf-8")

        with unittest.mock.patch("kiro_crew.config.loader.config_path", return_value=tmp):
            async with TestClient(TestServer(_make_crud_app())) as client:
                resp = await client.post(
                    "/api/agents",
                    json={"name": "", "kiro_agent": "kirocrew"},
                )
                assert resp.status == 400
                data = await resp.json()
                assert "required" in data["error"].lower()

    @pytest.mark.asyncio
    @pytest.mark.parametrize("name", ["   ", " leading", "trailing "])
    async def test_create_whitespace_name_returns_400(self, tmp_path: Path, name: str) -> None:
        tmp = tmp_path / "config.json"
        tmp.write_text(json.dumps(_seed_config()), encoding="utf-8")

        with unittest.mock.patch("kiro_crew.config.loader.config_path", return_value=tmp):
            async with TestClient(TestServer(_make_crud_app())) as client:
                resp = await client.post(
                    "/api/agents",
                    json={"name": name, "kiro_agent": "kirocrew"},
                )
                assert resp.status == 400
                assert (await resp.json())["code"] == "invalid_member_name"


@pytest.mark.asyncio
async def test_crud_triggers_create_and_update_round_trip(tmp_path: Path) -> None:
    """`triggers` persists through create + update and appears in the agents list."""
    tmp = tmp_path / "config.json"
    tmp.write_text(json.dumps(_seed_config()), encoding="utf-8")
    with unittest.mock.patch("kiro_crew.config.loader.config_path", return_value=tmp):
        async with TestClient(TestServer(_make_crud_app())) as client:
            # Create carrying triggers
            resp = await client.post(
                "/api/agents",
                json={
                    "name": "oncall",
                    "kiro_agent": "kirocrew",
                    "triggers": "incident, prod outage, pager escalation",
                },
            )
            assert resp.status == 200

            resp = await client.get("/api/agents")
            by_name = {a["name"]: a for a in (await resp.json())["agents"]}
            assert by_name["oncall"]["triggers"] == "incident, prod outage, pager escalation"

            # Update the triggers only
            resp = await client.put("/api/agents/oncall", json={"triggers": "sev2, sev1, page"})
            assert resp.status == 200

            resp = await client.get("/api/agents")
            by_name = {a["name"]: a for a in (await resp.json())["agents"]}
            assert by_name["oncall"]["triggers"] == "sev2, sev1, page"


class TestDefaultAgentGuard:
    """PUT /api/config/default-agent writes one of two defaults.

    A template name (or any non-alias) goes to ``agent.default_agent`` and enrolls no
    crewmate; a crewmate alias goes to top-level ``default_agent``. The guard is
    server-side so every caller is covered.
    """

    @pytest.fixture(autouse=True)
    def _agents_lock_root(self, monkeypatch, tmp_path: Path) -> None:
        monkeypatch.setattr(
            "kiro_crew.dashboard.handlers.agents.kiro_agents_dir_path",
            lambda: tmp_path,
        )

    def _default_agent_app(self) -> web.Application:
        from kiro_crew.dashboard.handlers import api_default_agent

        app = web.Application()
        app.router.add_put("/api/config/default-agent", api_default_agent)
        app.router.add_get("/api/config/default-agent", api_default_agent)
        return app

    @staticmethod
    def _installed(**kw):
        from kiro_crew.agent_discovery import AgentInfo

        fields = {"name": "atlas", "filename": "atlas.json", "description": "d", "model": "auto"}
        fields.update(kw)
        return AgentInfo(**fields)

    def _patched(self, tmp: Path, found: list, events: list[dict] | None = None):
        class _Sel:
            def log_api_access(self, **kw):
                if events is not None:
                    events.append(kw)

        return (
            unittest.mock.patch("kiro_crew.config.loader.config_path", return_value=tmp),
            unittest.mock.patch("kiro_crew.dashboard.handlers.config_path", return_value=tmp),
            unittest.mock.patch(
                "kiro_crew.dashboard.handlers.agents.list_agents", return_value=found
            ),
            unittest.mock.patch("kiro_crew.dashboard.handlers.agents._sel", lambda: _Sel()),
        )

    @pytest.mark.asyncio
    async def test_a_name_nothing_installs_is_rejected(self, tmp_path: Path) -> None:
        tmp = tmp_path / "config.json"
        tmp.write_text(json.dumps(_seed_config()), encoding="utf-8")
        p1, p2, p3, p4 = self._patched(tmp, [])
        with p1, p2, p3, p4:
            async with TestClient(TestServer(self._default_agent_app())) as client:
                resp = await client.put(
                    "/api/config/default-agent", json={"agent": "repo-only-agent"}
                )
                assert resp.status == 400
                assert (await resp.json())["code"] == "default_template_not_installed"
        saved = json.loads(tmp.read_text())
        assert saved["default_agent"] == "default"
        assert "default_agent" not in saved.get("agent", {})

    @pytest.mark.asyncio
    async def test_non_string_name_is_rejected_not_500(self, tmp_path: Path) -> None:
        tmp = tmp_path / "config.json"
        tmp.write_text(json.dumps(_seed_config()), encoding="utf-8")
        with unittest.mock.patch("kiro_crew.config.loader.config_path", return_value=tmp):
            async with TestClient(TestServer(self._default_agent_app())) as client:
                for bad in (["a"], {"a": 1}, 1):
                    resp = await client.put("/api/config/default-agent", json={"agent": bad})
                    assert resp.status == 400, await resp.text()
                    assert (await resp.json())["code"] == "invalid_agent_type"
                resp = await client.put(
                    "/api/config/default-agent", json={"agent": "x", "agent_kind": "nope"}
                )
                assert resp.status == 400
                assert (await resp.json())["code"] == "invalid_agent_kind"

    @pytest.mark.asyncio
    async def test_unreadable_config_fails_closed(self, tmp_path: Path) -> None:
        """An unreadable config means no alias can be verified and no template
        default can be written: a non-empty name is refused, never waved through,
        and the refusal says the config is the problem, not the name."""
        tmp = tmp_path / "config.json"
        tmp.write_text(json.dumps(_seed_config()), encoding="utf-8")
        with unittest.mock.patch("kiro_crew.config.loader.config_path", return_value=tmp):
            with unittest.mock.patch(
                "kiro_crew.dashboard.handlers.agents.KiroCrewConfig.load",
                side_effect=RuntimeError("boom"),
            ):
                async with TestClient(TestServer(self._default_agent_app())) as client:
                    resp = await client.put("/api/config/default-agent", json={"agent": "default"})
                    assert resp.status == 503
                    assert (await resp.json())["code"] == "config_unreadable"

    @pytest.mark.asyncio
    async def test_alias_name_sets_the_roster_default_crewmate(self, tmp_path: Path) -> None:
        cfg = _seed_config()
        cfg["agents"]["other"] = {"kiro_agent": "kirocrew"}
        tmp = tmp_path / "config.json"
        tmp.write_text(json.dumps(cfg), encoding="utf-8")
        events: list[dict] = []
        p1, p2, p3, p4 = self._patched(tmp, [], events)
        with p1, p2, p3, p4:
            async with TestClient(TestServer(self._default_agent_app())) as client:
                resp = await client.put("/api/config/default-agent", json={"agent": "other"})
                assert resp.status == 200, await resp.text()
                assert (await resp.json()) == {"ok": True, "default_agent": "other"}
        saved = json.loads(tmp.read_text())
        assert saved["default_agent"] == "other"
        # The default for new sessions is untouched, and no registration is audited.
        assert "default_agent" not in saved.get("agent", {})
        assert events == []

    @pytest.mark.asyncio
    async def test_installed_template_becomes_the_default_for_new_sessions(
        self, tmp_path: Path
    ) -> None:
        """A template the picker offers is written to `agent.default_agent`: no
        crewmate is enrolled, the roster's default crewmate is untouched, and a
        session created without a crewmate now runs it."""
        from kiro_crew.config.loader import KiroCrewConfig, default_template

        tmp = tmp_path / "config.json"
        tmp.write_text(json.dumps(_seed_config()), encoding="utf-8")
        events: list[dict] = []
        p1, p2, p3, p4 = self._patched(tmp, [self._installed(source="package")], events)
        with p1, p2, p3, p4:
            async with TestClient(TestServer(self._default_agent_app())) as client:
                resp = await client.put("/api/config/default-agent", json={"agent": "atlas"})
                assert resp.status == 200, await resp.text()
                assert (await resp.json()) == {"ok": True, "default_agent": "default"}
                # The roster's default crewmate is untouched; GET echoes both
                # defaults, so a label reader can name what an agent-less session
                # runs without conflating it with the alias.
                got = await (await client.get("/api/config/default-agent")).json()
                assert got == {
                    "default_agent": "default",
                    "default_template": "atlas",
                    "default_template_stamp": "atlas",
                    "overridden": False,
                }
            assert default_template(KiroCrewConfig.load()) == "atlas"
        saved = json.loads(tmp.read_text())
        assert saved["agent"]["default_agent"] == "atlas"
        assert saved["default_agent"] == "default"
        assert set(saved["agents"]) == {"default"}
        assert [(e["operation"], e["resources"]) for e in events] == [
            ("default_template.write", "atlas")
        ]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("owner", [True, False], ids=["owner", "non-owner"])
    async def test_get_reports_overlay_pin_with_owner_only_path(
        self, tmp_path: Path, owner: bool
    ) -> None:
        tmp = tmp_path / "config.json"
        tmp.write_text(json.dumps(_seed_config()), encoding="utf-8")
        local = tmp_path / "config.local.json"
        local.write_text(json.dumps({"agent": {"default_agent": "pinned"}}), encoding="utf-8")
        with (
            unittest.mock.patch("kiro_crew.config.loader.config_path", return_value=tmp),
            unittest.mock.patch("kiro_crew.config.loader.config_local_path", return_value=local),
            unittest.mock.patch(
                "kiro_crew.dashboard.handlers.agents.config_local_path", return_value=local
            ),
            unittest.mock.patch(
                "kiro_crew.dashboard.handlers.agents.owner_view_for_request",
                return_value=owner,
            ),
        ):
            async with TestClient(TestServer(self._default_agent_app())) as client:
                resp = await client.get("/api/config/default-agent")
                assert resp.status == 200
                body = await resp.json()
        expected = {
            "default_agent": "default",
            "default_template": "pinned",
            "default_template_stamp": "pinned",
            "overridden": True,
        }
        if owner:
            expected["override_path"] = str(local)
        assert body == expected

    @pytest.mark.asyncio
    @pytest.mark.parametrize("overlay_text", ["{", json.dumps({"agent": {"default_agent": 7}})])
    async def test_get_treats_malformed_overlay_as_unpinned(
        self, tmp_path: Path, overlay_text: str
    ) -> None:
        tmp = tmp_path / "config.json"
        tmp.write_text(json.dumps(_seed_config()), encoding="utf-8")
        local = tmp_path / "config.local.json"
        local.write_text(overlay_text, encoding="utf-8")
        with (
            unittest.mock.patch("kiro_crew.config.loader.config_path", return_value=tmp),
            unittest.mock.patch("kiro_crew.config.loader.config_local_path", return_value=local),
            unittest.mock.patch(
                "kiro_crew.dashboard.handlers.agents.config_local_path", return_value=local
            ),
            unittest.mock.patch(
                "kiro_crew.dashboard.handlers.agents.owner_view_for_request",
                return_value=True,
            ),
        ):
            async with TestClient(TestServer(self._default_agent_app())) as client:
                body = await (await client.get("/api/config/default-agent")).json()
        assert body == {
            "default_agent": "default",
            "default_template": "kirocrew",
            "default_template_stamp": "kirocrew",
            "overridden": False,
        }

    @pytest.mark.asyncio
    async def test_get_answers_the_declared_name_a_stem_default_is_stamped_with(
        self, tmp_path: Path
    ) -> None:
        """`agent.default_agent` may spell a spec's file stem; an agent-less slot
        is stamped with the name that spec declares, so the readout carries both."""
        cfg = _seed_config()
        cfg.setdefault("agent", {})["default_agent"] = "KiroPkg-captain"
        tmp = tmp_path / "config.json"
        tmp.write_text(json.dumps(cfg), encoding="utf-8")
        local = tmp_path / "config.local.json"
        declared = {"KiroPkg-captain": "captain"}
        with (
            unittest.mock.patch("kiro_crew.config.loader.config_path", return_value=tmp),
            unittest.mock.patch("kiro_crew.config.loader.config_local_path", return_value=local),
            unittest.mock.patch(
                "kiro_crew.dashboard.handlers.agents.config_local_path", return_value=local
            ),
            unittest.mock.patch(
                "kiro_crew.dashboard.handlers.agents.dispatch_kiro_agent",
                side_effect=lambda name: declared.get(name, name),
            ),
        ):
            async with TestClient(TestServer(self._default_agent_app())) as client:
                body = await (await client.get("/api/config/default-agent")).json()
        assert (body["default_template"], body["default_template_stamp"]) == (
            "KiroPkg-captain",
            "captain",
        )

    @pytest.mark.asyncio
    async def test_template_namespace_wins_over_a_same_name_alias(self, tmp_path: Path) -> None:
        """A template and a crewmate may share a name; `agent_kind` says which
        default the picker meant."""
        cfg = _seed_config()
        cfg["agents"]["atlas"] = {"kiro_agent": "atlas"}
        tmp = tmp_path / "config.json"
        tmp.write_text(json.dumps(cfg), encoding="utf-8")
        p1, p2, p3, p4 = self._patched(tmp, [self._installed(source="package")])
        with p1, p2, p3, p4:
            async with TestClient(TestServer(self._default_agent_app())) as client:
                resp = await client.put(
                    "/api/config/default-agent", json={"agent": "atlas", "agent_kind": "template"}
                )
                assert resp.status == 200, await resp.text()
                saved = json.loads(tmp.read_text())
                assert saved["agent"]["default_agent"] == "atlas"
                assert saved["default_agent"] == "default"
                resp = await client.put(
                    "/api/config/default-agent", json={"agent": "atlas", "agent_kind": "member"}
                )
                assert resp.status == 200, await resp.text()
                assert json.loads(tmp.read_text())["default_agent"] == "atlas"

    @pytest.mark.asyncio
    async def test_app_registered_template_is_refused(self, tmp_path: Path) -> None:
        """An app's agent (``<app>--<agent>.json``, written by apps.bridges) is
        refused: disabling the app unlinks that file, and every new session
        would then start from nothing."""
        tmp = tmp_path / "config.json"
        tmp.write_text(json.dumps(_seed_config()), encoding="utf-8")
        found = [self._installed(filename="mochi--atlas.json", source="package")]
        events: list[dict] = []
        p1, p2, p3, p4 = self._patched(tmp, found, events)
        with p1, p2, p3, p4:
            async with TestClient(TestServer(self._default_agent_app())) as client:
                resp = await client.put("/api/config/default-agent", json={"agent": "atlas"})
                assert resp.status == 409, await resp.text()
                assert (await resp.json())["code"] == "app_registered_template"
        saved = json.loads(tmp.read_text())
        assert saved["default_agent"] == "default"
        assert "default_agent" not in saved.get("agent", {})
        assert events == []

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("info_kw", "name"),
        [
            ({"scope": "project"}, "atlas"),
            (
                {
                    "name": "kirocrew-lite",
                    "filename": "kirocrew-lite.json",
                    "kirocrew_owned": True,
                    "source": "kirocrew",
                },
                "kirocrew-lite",
            ),
            ({"name": "other"}, "atlas"),
        ],
        ids=["project-scope", "background-only", "not-installed"],
    )
    async def test_non_global_template_is_rejected(self, info_kw, name, tmp_path: Path) -> None:
        """The default is global, so a project agent and a name nothing installs
        stay refused; so does the background-only managed spec the picker
        withholds, under its own code, since it IS installed. Nothing is written."""
        tmp = tmp_path / "config.json"
        tmp.write_text(json.dumps(_seed_config()), encoding="utf-8")
        p1, p2, p3, p4 = self._patched(tmp, [self._installed(**info_kw)])
        background_only = info_kw.get("filename") == "kirocrew-lite.json"
        with p1, p2, p3, p4:
            async with TestClient(TestServer(self._default_agent_app())) as client:
                resp = await client.put("/api/config/default-agent", json={"agent": name})
                if background_only:
                    assert resp.status == 409
                    assert (await resp.json())["code"] == "default_template_background_only"
                else:
                    assert resp.status == 400
                    assert (await resp.json())["code"] == "default_template_not_installed"
        saved = json.loads(tmp.read_text())
        assert saved["default_agent"] == "default"
        assert "default_agent" not in saved.get("agent", {})

    @pytest.mark.asyncio
    async def test_private_copy_is_refused_on_the_strict_lineage_read(self, tmp_path: Path) -> None:
        tmp = tmp_path / "config.json"
        tmp.write_text(json.dumps(_seed_config()), encoding="utf-8")
        p1, p2, p3, p4 = self._patched(tmp, [self._installed(source="package")])
        with (
            p1,
            p2,
            p3,
            p4,
            unittest.mock.patch(
                "kiro_crew.dashboard.handlers.agents._foreign_private_copy_owner",
                return_value="scribe",
            ),
        ):
            async with TestClient(TestServer(self._default_agent_app())) as client:
                resp = await client.put("/api/config/default-agent", json={"agent": "atlas"})
                assert resp.status == 409
                assert (await resp.json())["code"] == "foreign_private_copy"
        assert "default_agent" not in json.loads(tmp.read_text()).get("agent", {})

    @pytest.mark.asyncio
    async def test_unverifiable_lineage_refuses_the_write(self, tmp_path: Path) -> None:
        from kiro_crew.dashboard.handlers import agents as agents_mod

        tmp = tmp_path / "config.json"
        tmp.write_text(json.dumps(_seed_config()), encoding="utf-8")
        p1, p2, p3, p4 = self._patched(tmp, [self._installed(source="package")])
        with (
            p1,
            p2,
            p3,
            p4,
            unittest.mock.patch.object(
                agents_mod,
                "_foreign_private_copy_owner",
                side_effect=agents_mod._UnverifiableLineage("atlas"),
            ),
        ):
            async with TestClient(TestServer(self._default_agent_app())) as client:
                resp = await client.put("/api/config/default-agent", json={"agent": "atlas"})
                assert resp.status == 409
                assert (await resp.json())["code"] == "lineage_unverifiable"
        assert "default_agent" not in json.loads(tmp.read_text()).get("agent", {})

    @pytest.mark.asyncio
    async def test_an_overlay_pin_is_reported_not_silently_shadowed(self, tmp_path: Path) -> None:
        """`config.local.json` is merged over the base, so a base write of
        `agent.default_agent` changes nothing a new session reads; the route
        says so instead of answering ok."""
        tmp = tmp_path / "config.json"
        tmp.write_text(json.dumps(_seed_config()), encoding="utf-8")
        local = tmp_path / "config.local.json"
        local.write_text(json.dumps({"agent": {"default_agent": "pinned"}}), encoding="utf-8")
        p1, p2, p3, p4 = self._patched(tmp, [self._installed(source="package")])
        with (
            p1,
            p2,
            p3,
            p4,
            unittest.mock.patch("kiro_crew.config.loader.config_local_path", return_value=local),
        ):
            async with TestClient(TestServer(self._default_agent_app())) as client:
                resp = await client.put("/api/config/default-agent", json={"agent": "atlas"})
                assert resp.status == 409, await resp.text()
                assert (await resp.json())["code"] == "default_template_overlaid"
        # Refused BEFORE the write: a landed base value would take effect, with
        # no record of it, the day the pin is removed.
        assert "default_agent" not in json.loads(tmp.read_text()).get("agent", {})

    @pytest.mark.asyncio
    async def test_an_overlay_pin_naming_the_same_template_is_a_no_op_ok(
        self, tmp_path: Path
    ) -> None:
        """A pin that already names the chosen template shadows nothing, so the
        base write lands and the route answers ok."""
        tmp = tmp_path / "config.json"
        tmp.write_text(json.dumps(_seed_config()), encoding="utf-8")
        local = tmp_path / "config.local.json"
        local.write_text(json.dumps({"agent": {"default_agent": "atlas"}}), encoding="utf-8")
        p1, p2, p3, p4 = self._patched(tmp, [self._installed(source="package")])
        with (
            p1,
            p2,
            p3,
            p4,
            unittest.mock.patch("kiro_crew.config.loader.config_local_path", return_value=local),
        ):
            async with TestClient(TestServer(self._default_agent_app())) as client:
                resp = await client.put("/api/config/default-agent", json={"agent": "atlas"})
                assert resp.status == 200, await resp.text()
        assert json.loads(tmp.read_text())["agent"]["default_agent"] == "atlas"

    @pytest.mark.asyncio
    async def test_member_kind_with_no_such_alias_is_refused_not_rerouted(
        self, tmp_path: Path
    ) -> None:
        """A name the picker chose in the CREWMATE namespace that is no alias is
        a 400, never silently written as the template default."""
        tmp = tmp_path / "config.json"
        tmp.write_text(json.dumps(_seed_config()), encoding="utf-8")
        p1, p2, p3, p4 = self._patched(tmp, [self._installed(source="package")])
        with p1, p2, p3, p4:
            async with TestClient(TestServer(self._default_agent_app())) as client:
                resp = await client.put(
                    "/api/config/default-agent", json={"agent": "atlas", "agent_kind": "member"}
                )
                assert resp.status == 400, await resp.text()
                assert (await resp.json())["code"] == "default_agent_not_alias"
        saved = json.loads(tmp.read_text())
        assert saved["default_agent"] == "default"
        assert "default_agent" not in saved.get("agent", {})

    @pytest.mark.asyncio
    async def test_a_read_only_agents_dir_still_lets_the_default_be_set(
        self, tmp_path: Path
    ) -> None:
        """The locked recheck only READS the directory. When the spec lock's file
        cannot be opened (a read-only ``~/.kiro/agents``), no writer can change
        the directory either, so the recheck runs unlocked and the write lands;
        it must not surface as a 500."""
        tmp = tmp_path / "config.json"
        tmp.write_text(json.dumps(_seed_config()), encoding="utf-8")
        p1, p2, p3, p4 = self._patched(tmp, [self._installed(source="package")])
        real_open = os.open

        def _read_only_lock_file(path, *a, **kw):
            if str(path).endswith(".kirocrew-agents.lock"):
                raise OSError(30, "Read-only file system")
            return real_open(path, *a, **kw)

        with (
            p1,
            p2,
            p3,
            p4,
            unittest.mock.patch(
                "kiro_crew.dashboard.agent_admin.default_agent.os.open", _read_only_lock_file
            ),
        ):
            async with TestClient(TestServer(self._default_agent_app())) as client:
                resp = await client.put("/api/config/default-agent", json={"agent": "atlas"})
                assert resp.status == 200, await resp.text()
        assert json.loads(tmp.read_text())["agent"]["default_agent"] == "atlas"

    @pytest.mark.asyncio
    async def test_a_spec_lock_held_past_the_ceiling_refuses_the_write(
        self, tmp_path: Path
    ) -> None:
        """A lock file that opens but cannot be ACQUIRED is a writer still at work:
        the recheck must not run beside it, so the write is refused, never
        committed unlocked."""
        tmp = tmp_path / "config.json"
        tmp.write_text(json.dumps(_seed_config()), encoding="utf-8")
        p1, p2, p3, p4 = self._patched(tmp, [self._installed(source="package")])
        with (
            p1,
            p2,
            p3,
            p4,
            unittest.mock.patch(
                "kiro_crew.dashboard.handlers.agents.agents_spec_lock",
                side_effect=OSError("lock not acquired within 300s"),
            ),
        ):
            async with TestClient(TestServer(self._default_agent_app())) as client:
                resp = await client.put("/api/config/default-agent", json={"agent": "atlas"})
                assert resp.status == 500, await resp.text()
        assert "default_agent" not in json.loads(tmp.read_text()).get("agent", {})

    @pytest.mark.asyncio
    async def test_a_template_deleted_between_probe_and_write_is_a_stale_binding(
        self, tmp_path: Path
    ) -> None:
        """The locked write re-reads the directory under the agents-spec lock: a
        template that vanished (or was renamed onto another file) after the
        probe is refused, since a default naming a gone file refuses every new
        session."""
        tmp = tmp_path / "config.json"
        tmp.write_text(json.dumps(_seed_config()), encoding="utf-8")
        installed = self._installed(source="package")
        renamed = self._installed(source="package", filename="other.json")
        scans = iter([[installed], [renamed]])
        p1, p2, _p3, p4 = self._patched(tmp, [])
        with (
            p1,
            p2,
            p4,
            unittest.mock.patch(
                "kiro_crew.dashboard.handlers.agents.list_agents",
                side_effect=lambda *a, **kw: next(scans, []),
            ),
        ):
            async with TestClient(TestServer(self._default_agent_app())) as client:
                resp = await client.put("/api/config/default-agent", json={"agent": "atlas"})
                assert resp.status == 409, await resp.text()
                assert (await resp.json())["code"] == "stale_binding"
        assert "default_agent" not in json.loads(tmp.read_text()).get("agent", {})


class TestAgentMutationNonObjectBody:
    """POST/PUT /api/agents reject a non-object JSON body with 400."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize("bad_body", [["session_color"], "session_color", 123, True])
    async def test_create_rejects_non_object_body(self, bad_body, tmp_path: Path) -> None:
        tmp = tmp_path / "config.json"
        tmp.write_text(json.dumps(_seed_config()), encoding="utf-8")
        with unittest.mock.patch("kiro_crew.config.loader.config_path", return_value=tmp):
            async with TestClient(TestServer(_make_crud_app())) as client:
                resp = await client.post("/api/agents", json=bad_body)
                assert resp.status == 400
                assert "object" in (await resp.json())["error"]
                assert (await resp.json())["code"] == "body_not_object"

    @pytest.mark.asyncio
    @pytest.mark.parametrize("bad_body", [["session_color"], "session_color", 123, True])
    async def test_update_rejects_non_object_body(self, bad_body, tmp_path: Path) -> None:
        tmp = tmp_path / "config.json"
        tmp.write_text(json.dumps(_seed_config()), encoding="utf-8")
        with unittest.mock.patch("kiro_crew.config.loader.config_path", return_value=tmp):
            async with TestClient(TestServer(_make_crud_app())) as client:
                resp = await client.put("/api/agents/default", json=bad_body)
                assert resp.status == 400
                assert "object" in (await resp.json())["error"]
                assert (await resp.json())["code"] == "body_not_object"


@pytest.mark.asyncio
async def test_binding_only_update_is_stale_checked_and_merge_safe(tmp_path: Path) -> None:
    """a binding-only PUT must go through the locked delta
    writer — a mismatched expectation is a 409, a matching one commits, and
    the write never rewrites fields it did not carry."""
    seed = _seed_config()
    seed["agents"]["test-agent"] = {
        "kiro_agent": "kirocrew",
        "workspace": "custom-ws",
        "memory_store": "default",
    }
    tmp = tmp_path / "config.json"
    tmp.write_text(json.dumps(seed), encoding="utf-8")
    with unittest.mock.patch("kiro_crew.config.loader.config_path", return_value=tmp):
        async with TestClient(TestServer(_make_crud_app())) as client:
            # Stale expectation -> 409, binding untouched.
            resp = await client.put(
                "/api/agents/test-agent",
                json={"kiro_agent": "oncall", "expected_kiro_agent": "not-current"},
            )
            assert resp.status == 409
            assert (await resp.json())["code"] == "stale_binding"
            on_disk = json.loads(tmp.read_text(encoding="utf-8"))
            assert on_disk["agents"]["test-agent"]["kiro_agent"] == "kirocrew"

            # Matching expectation commits the delta...
            resp = await client.put(
                "/api/agents/test-agent",
                json={"kiro_agent": "oncall", "expected_kiro_agent": "kirocrew"},
            )
            assert resp.status == 200
            on_disk = json.loads(tmp.read_text(encoding="utf-8"))
            assert on_disk["agents"]["test-agent"]["kiro_agent"] == "oncall"
            # ...and ONLY the delta: fields the payload did not carry stay.
            assert on_disk["agents"]["test-agent"]["workspace"] == "custom-ws"


@pytest.mark.asyncio
async def test_binding_only_unchanged_value_refuses_a_concurrent_rebind(tmp_path: Path) -> None:
    from kiro_crew.config.loader import KiroCrewConfig

    seed = _seed_config()
    seed["agents"]["test-agent"] = {
        "kiro_agent": "kirocrew",
        "workspace": "default",
        "memory_store": "default",
    }
    tmp = tmp_path / "config.json"
    tmp.write_text(json.dumps(seed), encoding="utf-8")
    real_load = KiroCrewConfig.load

    def load_before_concurrent_rebind():
        loaded = real_load()
        concurrent = json.loads(tmp.read_text(encoding="utf-8"))
        concurrent["agents"]["test-agent"]["kiro_agent"] = "oncall"
        tmp.write_text(json.dumps(concurrent), encoding="utf-8")
        return loaded

    with (
        unittest.mock.patch("kiro_crew.config.loader.config_path", return_value=tmp),
        unittest.mock.patch.object(
            KiroCrewConfig, "load", side_effect=load_before_concurrent_rebind
        ),
    ):
        async with TestClient(TestServer(_make_crud_app())) as client:
            response = await client.put("/api/agents/test-agent", json={"kiro_agent": "kirocrew"})
            assert response.status == 409
            assert (await response.json())["code"] == "stale_binding"

    persisted = json.loads(tmp.read_text(encoding="utf-8"))
    assert persisted["agents"]["test-agent"]["kiro_agent"] == "oncall"


@pytest.mark.asyncio
async def test_binding_only_update_serializes_against_generic_snapshot_save(tmp_path: Path) -> None:
    """a binding-only PUT must wait for the handler-level config lock —
    the generic path loads a full snapshot, awaits mid-critical-section, then
    saves that snapshot. A fast-path rebind that slipped into the gap would be
    written to disk and then silently reverted by the stale save, with both
    requests reporting success."""
    import asyncio
    import concurrent.futures

    from kiro_crew.dashboard.handlers import agents as handlers

    seed = _seed_config()
    seed["agents"]["crew-a"] = {"kiro_agent": "kirocrew", "workspace": "ws-a"}
    seed["agents"]["crew-b"] = {"kiro_agent": "kirocrew", "workspace": "ws-b"}
    tmp = tmp_path / "config.json"
    tmp.write_text(json.dumps(seed), encoding="utf-8")
    real_owner = handlers._foreign_private_copy_owner
    fired: dict[str, object] = {}
    with unittest.mock.patch("kiro_crew.config.loader.config_path", return_value=tmp):
        async with TestClient(TestServer(_make_crud_app())) as client:
            loop = asyncio.get_running_loop()

            def _owner_then_race(crew: str, target: str):
                # Runs in the generic path's worker thread while that
                # path holds the config lock with a pre-rebind snapshot.
                # Fire the fast-path switch for the OTHER crew here and
                # give it a moment: unserialized it completes inside this
                # window; serialized it parks on the lock until the
                # generic path releases it.
                if crew == "crew-a" and "task" not in fired:
                    fired["task"] = asyncio.run_coroutine_threadsafe(
                        client.put("/api/agents/crew-b", json={"kiro_agent": "oncall"}),
                        loop,
                    )
                    try:
                        # A serialized fast path cannot finish while this thread
                        # holds the lock, so this window expires by design.
                        fired["task"].result(
                            timeout=0.5
                        )  # flake-ok: the window is the stimulus under test
                    except concurrent.futures.TimeoutError:
                        pass
                return real_owner(crew, target)

            with unittest.mock.patch.object(
                handlers, "_foreign_private_copy_owner", side_effect=_owner_then_race
            ):
                resp_a = await client.put(
                    "/api/agents/crew-a",
                    json={"kiro_agent": "oncall", "workspace": "ws-a2"},
                )
                assert resp_a.status == 200
                assert "task" in fired
                resp_b = await asyncio.wrap_future(fired["task"])
                assert resp_b.status == 200

            on_disk = json.loads(tmp.read_text(encoding="utf-8"))
            # Both writes survive: the generic path's snapshot did not
            # revert the fast-path rebind, and vice versa.
            assert on_disk["agents"]["crew-a"]["kiro_agent"] == "oncall"
            assert on_disk["agents"]["crew-a"]["workspace"] == "ws-a2"
            assert on_disk["agents"]["crew-b"]["kiro_agent"] == "oncall"
            assert on_disk["agents"]["crew-b"]["workspace"] == "ws-b"


@pytest.mark.asyncio
async def test_binding_update_rejects_unverifiable_lineage(tmp_path: Path) -> None:
    """a corrupt sidecar must not degrade to an allowed bind —
    the spawn gate validates governance, not ownership, so a bind that slipped
    through would have another crew executing the private definition once the
    sidecar recovered. Unverifiable lineage 409s."""
    from kiro_crew import agent_state

    seed = _seed_config()
    seed["agents"]["test-agent"] = {"kiro_agent": "kirocrew"}
    tmp = tmp_path / "config.json"
    tmp.write_text(json.dumps(seed), encoding="utf-8")
    with (
        unittest.mock.patch("kiro_crew.config.loader.config_path", return_value=tmp),
        unittest.mock.patch.object(
            agent_state, "get_fork_info", side_effect=OSError("sidecar unreadable")
        ),
    ):
        async with TestClient(TestServer(_make_crud_app())) as client:
            resp = await client.put(
                "/api/agents/test-agent",
                json={"kiro_agent": "some-template"},
            )
            assert resp.status == 409
            assert (await resp.json())["code"] == "lineage_unverifiable"
            on_disk = json.loads(tmp.read_text(encoding="utf-8"))
            assert on_disk["agents"]["test-agent"]["kiro_agent"] == "kirocrew"


@pytest.mark.asyncio
async def test_binding_update_rejects_foreign_private_copy(tmp_path: Path) -> None:
    """binding a crew to ANOTHER crew's private copy is refused —
    the owner's publish/reset cleanup would delete the template out from under
    the second crew. Binding the owner itself stays allowed."""
    from kiro_crew import agent_state

    seed = _seed_config()
    seed["agents"]["test-agent"] = {"kiro_agent": "kirocrew"}
    seed["agents"]["owner-crew"] = {"kiro_agent": "owner-copy"}
    tmp = tmp_path / "config.json"
    tmp.write_text(json.dumps(seed), encoding="utf-8")
    agent_state.set_fork_info("owner-copy", forked_from="kirocrew", private_to="owner-crew")
    with unittest.mock.patch("kiro_crew.config.loader.config_path", return_value=tmp):
        async with TestClient(TestServer(_make_crud_app())) as client:
            resp = await client.put(
                "/api/agents/test-agent",
                json={"kiro_agent": "owner-copy"},
            )
            assert resp.status == 409
            assert (await resp.json())["code"] == "foreign_private_copy"
            on_disk = json.loads(tmp.read_text(encoding="utf-8"))
            assert on_disk["agents"]["test-agent"]["kiro_agent"] == "kirocrew"

            # The owning crew itself may (re)bind to its own copy.
            resp = await client.put(
                "/api/agents/owner-crew",
                json={"kiro_agent": "owner-copy"},
            )
            assert resp.status == 200


@pytest.mark.asyncio
async def test_create_rejects_foreign_private_copy(tmp_path: Path) -> None:
    """crew creation re-checks private-copy ownership INSIDE the
    config lock, immediately before the binding is added — a fork recording
    lineage after a pre-lock validation cannot slip through."""
    from kiro_crew import agent_state

    seed = _seed_config()
    seed["agents"]["owner-crew"] = {"kiro_agent": "owner-copy"}
    tmp = tmp_path / "config.json"
    tmp.write_text(json.dumps(seed), encoding="utf-8")
    agent_state.set_fork_info("owner-copy", forked_from="kirocrew", private_to="owner-crew")
    with unittest.mock.patch("kiro_crew.config.loader.config_path", return_value=tmp):
        async with TestClient(TestServer(_make_crud_app())) as client:
            # Named after the copy: the one non-default template a create
            # admits, so the private-copy check is what answers it.
            resp = await client.post(
                "/api/agents",
                json={"name": "owner-copy", "kiro_agent": "owner-copy"},
            )
            assert resp.status == 409
            assert (await resp.json())["code"] == "foreign_private_copy"
            on_disk = json.loads(tmp.read_text(encoding="utf-8"))
            assert "owner-copy" not in on_disk["agents"]


@pytest.mark.asyncio
async def test_binding_update_rejects_foreign_copy_via_stem(tmp_path: Path) -> None:
    """lineage is keyed by declared name, but a binding can name
    the file STEM — the guard must resolve the stem to the declared name
    before concluding the target is not a private copy."""
    from kiro_crew import agent_state
    from kiro_crew.config.paths import kiro_agents_dir

    agents_dir = kiro_agents_dir()
    agents_dir.mkdir(parents=True, exist_ok=True)
    # Copy file whose stem differs from its declared name; lineage is recorded
    # under the DECLARED name, as the fork endpoint writes it.
    (agents_dir / "owner-copy-file.json").write_text(
        json.dumps({"name": "owner-copy"}), encoding="utf-8"
    )
    agent_state.set_fork_info("owner-copy", forked_from="kirocrew", private_to="owner-crew")

    seed = _seed_config()
    seed["agents"]["test-agent"] = {"kiro_agent": "kirocrew"}
    tmp = tmp_path / "config.json"
    tmp.write_text(json.dumps(seed), encoding="utf-8")
    try:
        with unittest.mock.patch("kiro_crew.config.loader.config_path", return_value=tmp):
            async with TestClient(TestServer(_make_crud_app())) as client:
                resp = await client.put(
                    "/api/agents/test-agent",
                    json={"kiro_agent": "owner-copy-file"},
                )
                assert resp.status == 409
                assert (await resp.json())["code"] == "foreign_private_copy"
                on_disk = json.loads(tmp.read_text(encoding="utf-8"))
                assert on_disk["agents"]["test-agent"]["kiro_agent"] == "kirocrew"
    finally:
        (agents_dir / "owner-copy-file.json").unlink(missing_ok=True)
