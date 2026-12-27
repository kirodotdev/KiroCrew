"""Unit tests for kiro_crew.tips: the curated pool and the doc / doc_link split.

Curated, action-first tips are the primary user-facing pool. These pin what ships in
it, how its actions and highlight anchors are sanitised, that ``doc`` (a tip's
dismissal identity) and ``doc_link`` (a rendering-only hint) never share one field, and
the one-shot ``relink_migrated`` repair of state written before that split.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlparse

import pytest

from kiro_crew.testing.clock import ManualClock
from kiro_crew.tips import (
    TipsCache,
    TipsState,
    _is_eligible,
    _load_state,
    _parse_tips,
    _save_state,
    _validate_tip_fields,
)
from kiro_crew.tips_pool import CatalogEntry


class TestCuratedTips:
    """Curated, action-first tips are the primary user-facing pool."""

    def test_curated_tips_ship_and_validate(self) -> None:
        from kiro_crew.tips import _TIP_ALLOWED_FIELDS, _load_curated_tips

        tips = _load_curated_tips()
        assert len(tips) >= 8
        ids = [t["id"] for t in tips]
        assert len(ids) == len(set(ids)), "curated tip ids must be unique"
        # A few known Kiro Crew-native features must be present.
        for expected in ("split-view", "command-palette", "warm-pool", "secrets-vault"):
            assert expected in ids
        # The secrets-vault tip routes to the Secrets settings tab.
        by_id = {t["id"]: t for t in tips}
        assert by_id["secrets-vault"]["action"] == {
            "kind": "route",
            "label": "Open Secrets settings",
            "route": "/settings/secrets",
        }
        for t in tips:
            for k in _TIP_ALLOWED_FIELDS:
                assert isinstance(t.get(k), str), f"{t.get('id')}.{k} must be a string"
            for k in ("id", "title", "body"):
                assert t[k].strip(), f"{t.get('id')}.{k} must be non-empty"

    @pytest.mark.parametrize(
        "tip_id",
        (
            "issue-radar",
            "issue-radar-pipeline",
            "task-runner",
            "snapshot",
            "artifact-publish",
            "subagent-parallelism",
        ),
    )
    def test_removed_tips_stay_out_of_core(self, tip_id: str) -> None:
        from kiro_crew.tips import _load_curated_tips

        assert tip_id not in {t["id"] for t in _load_curated_tips()}

    @pytest.mark.parametrize(
        ("tip_id", "required", "forbidden"),
        (
            (
                "agent-browsing",
                (
                    "When browser access is available",
                    "ask Crew to open the page.",
                    "live browser view in chat when",
                    "**Show the live view in chat** is enabled",
                    "Settings > Browser",
                ),
                ("playwright-cli", "Browser** panel"),
            ),
            (
                "approval-modes",
                (
                    "When the approval-mode picker is available",
                    "choose an offered mode",
                    "**Normal**, **Reads**, and **Trust** set this chat's posture",
                    "can end an active app-wide override",
                    "**YOLO**, when offered, applies to every chat",
                ),
                (),
            ),
            ("monitor-change", ("In a Persistent chat",), ()),
            (
                "artifacts-library",
                (
                    "Incognito",
                    "Temporary",
                    "Artifacts > All",
                    "session document",
                    "Star document",
                    "Save this as an Artifact",
                ),
                (),
            ),
            ("remember-preference", ("Incognito", "Temporary", "Remember this preference"), ()),
            ("computer-use", ("supported macOS or Windows host", "policy allows"), ()),
            (
                "interfaces",
                ("Slack", "chat app"),
                ("phone", "Getting Started", "Discord", "Telegram"),
            ),
            (
                "zero-token-cron",
                ("Schedule this as a script job", "without using the model"),
                ("POSIX shell", "Windows", "cron", "LLM"),
            ),
            (
                "delegate-independent-work",
                ("Type **Run these tasks in parallel.** in chat",),
                ("Ask Crew", "subagents"),
            ),
            (
                "system-monitor",
                ("Developer > System", "Performance > Disk > Session storage"),
                ("Developer > Storage",),
            ),
        ),
    )
    def test_risky_tip_claims_are_qualified(
        self, tip_id: str, required: tuple[str, ...], forbidden: tuple[str, ...]
    ) -> None:
        from kiro_crew.tips import _load_curated_tips

        tip = next(t for t in _load_curated_tips() if t["id"] == tip_id)
        for phrase in required:
            assert phrase in tip["body"]
        for phrase in forbidden:
            assert phrase not in tip["body"]

    def test_setup_tips_name_the_required_steps(self) -> None:
        from kiro_crew.tips import _load_curated_tips

        tips = {t["id"]: t for t in _load_curated_tips()}
        for tip_id, steps in (
            ("knowledge-source", ("Customize > Knowledge", "Sources", "+ Add Source")),
            (
                "remote-crew",
                (
                    "Settings > Remote Crew",
                    "if disabled",
                    "Enable remote crew management",
                    "restart Crew",
                    "add the gateway",
                ),
            ),
            (
                "mcp-gateway",
                (
                    "MCP Servers > Sharing",
                    "**Share**",
                    "**Enable all shareable**",
                    "confirm any prompt that appears",
                    "restart Crew if asked",
                ),
            ),
            (
                "secrets-vault",
                (
                    "For a command-based stdio MCP server",
                    "Settings > Secrets",
                    "MCP Servers",
                    "approve its launch",
                    "restart Crew",
                    "secret://KEY",
                    "HTTP/SSE servers cannot use this routing path",
                ),
            ),
        ):
            body = tips[tip_id]["body"]
            positions = [body.index(step) for step in steps]
            assert positions == sorted(positions)
        assert tips["warm-pool"]["action"]["route"] == "/settings/agent"
        assert tips["system-monitor"]["action"] == {
            "kind": "route",
            "label": "Open Developer System",
            "route": "/settings/developer/system",
        }
        assert not tips["interactive-widget"].get("doc_link")
        assert tips["monitor-change"]["title"] == "Watch for a change"
        assert tips["mcp-gateway"]["action"]["route"] == "/mcp?view=sharing"
        assert "launch and sharing review" not in tips["mcp-gateway"]["body"]
        app_steps = (
            "Apps › Discover",
            "**Enable** a shipped app",
            "**Install** an external app",
            "After installing, enable it in **Library**",
            "any trust review",
        )
        app_body = tips["app-store"]["body"]
        positions = [app_body.index(step) for step in app_steps]
        assert positions == sorted(positions)
        assert tips["app-store"]["action"]["route"] == "/apps"

    def test_reusable_skill_doc_names_the_current_creation_controls(self) -> None:
        from kiro_crew.tips import _load_curated_tips

        tip = next(t for t in _load_curated_tips() if t["id"] == "reusable-skill")
        doc = (
            Path(__file__).resolve().parents[1] / "src" / "kiro_crew" / "docs" / tip["doc_link"]
        ).read_text(encoding="utf-8")
        section = doc[doc.index("### Via Dashboard") : doc.index("### Via Chat")]
        steps = ("Customize → Skills", "Create New Skill", "name and content")
        positions = [section.index(step) for step in steps]
        assert positions == sorted(positions)
        assert "Overview" not in section
        assert '"+ New"' not in section

    def test_add_server_doc_says_what_runs_is_shown_before_add_turns_it_on(self) -> None:
        """The add-mcp-server tip links mcp-apps.md, which must say that Add starts the
        server, that the launch is shown first, and how to add one without starting it."""
        doc = (
            Path(__file__).resolve().parents[1] / "src" / "kiro_crew" / "docs" / "mcp-apps.md"
        ).read_text(encoding="utf-8")
        section = doc[doc.index("## Adding a server") : doc.index("## Enabling it")]
        steps = (
            "the dialog shows what it runs or connects to",
            "keys it needs",
            "Pressing **Add** there turns the server on",
            "to add it without starting it",
            "nothing is added and the dialog shows the new launch",
        )
        text = " ".join(section.split())
        positions = [text.index(step) for step in steps]
        assert positions == sorted(positions)

    def test_service_tip_qualifies_supported_platforms(self) -> None:
        from kiro_crew.tips import _load_curated_tips

        tips = {t["id"]: t for t in _load_curated_tips()}
        body = tips["always-on-service"]["body"]
        assert "Linux with systemd" in body
        assert "macOS with launchd" in body
        assert "**kirocrew service install**" in body

    def test_curated_tips_missing_file_returns_empty(self, tmp_path: Path) -> None:
        from unittest.mock import patch as mpatch

        from kiro_crew import tips as tips_mod

        missing = tmp_path / "nope.json"
        with mpatch.object(tips_mod, "_CURATED_FILE", missing):
            assert tips_mod._load_curated_tips() == []

    def test_curated_tips_malformed_returns_empty(self, tmp_path: Path) -> None:
        from unittest.mock import patch as mpatch

        from kiro_crew import tips as tips_mod

        bad = tmp_path / "bad.json"
        bad.write_text("{ not json", encoding="utf-8")
        with mpatch.object(tips_mod, "_CURATED_FILE", bad):
            assert tips_mod._load_curated_tips() == []
        # A JSON list root (not a dict) also degrades to empty.
        bad.write_text("[]", encoding="utf-8")
        with mpatch.object(tips_mod, "_CURATED_FILE", bad):
            assert tips_mod._load_curated_tips() == []

    def test_curated_tips_skip_invalid_entries(self, tmp_path: Path) -> None:
        from unittest.mock import patch as mpatch

        from kiro_crew import tips as tips_mod

        f = tmp_path / "c.json"
        good = {
            "id": "ok",
            "feature": "F",
            "title": "T",
            "body": "Do the thing.",
            "why": "",
            "doc": "",
            "cta_prompt": "",
        }
        f.write_text(json.dumps({"tips": [good, {"id": "bad"}, "nope", 3]}), encoding="utf-8")
        with mpatch.object(tips_mod, "_CURATED_FILE", f):
            out = tips_mod._load_curated_tips()
        assert [t["id"] for t in out] == ["ok"]

    @pytest.mark.asyncio
    async def test_curated_tip_served_when_generated_empty(self, tmp_path: Path) -> None:
        import types
        from unittest.mock import MagicMock
        from unittest.mock import patch as mpatch

        from aiohttp.test_utils import make_mocked_request

        from kiro_crew.tips import TipsCache, api_tips_next

        curated = {
            "id": "split-view",
            "feature": "Split View",
            "title": "Work two sessions side by side",
            "body": "Turn on Settings > Chat > Split View, then press Cmd+D.",
            "why": "",
            "doc": "",
            "cta_prompt": "",
        }
        with patch.dict(os.environ, {"KIROCREW_HOME": str(tmp_path)}):
            cache = TipsCache()
            cache.curated = [curated]
            cache.state = TipsState(tips=[])
            state = types.SimpleNamespace(_tips_cache=cache)
            cfg = MagicMock()
            cfg.dashboard.tips_enabled = True
            cfg.dashboard.tips_cadence_hours = 0.0
            cfg.dashboard.tips_snooze_hours = 48.0
            cfg.dashboard.tips_recency_decay = 0.6
            cfg.dashboard.tips_explore_ratio = 0.0

            async def noop_refresh(*a: object, **k: object) -> None:
                return None

            with (
                mpatch("kiro_crew.tips.KiroCrewConfig") as mock_cfg_cls,
                mpatch("kiro_crew.tips.maybe_refresh", noop_refresh),
            ):
                mock_cfg_cls.load.return_value = cfg
                req = make_mocked_request("GET", "/api/tips/next")
                req.app["state"] = state
                resp = await api_tips_next(req)
                assert resp.status == 200
                body = json.loads(resp.body)
                assert body["tip"] is not None
                assert body["tip"]["id"] == "split-view"
                # A tip-carrying answer tells the dashboard its doc_link URLs
                # are vetted, on the new pick and on the replayed offer alike.
                assert body["doc_link_urls"] is True
                req = make_mocked_request("GET", "/api/tips/next")
                req.app["state"] = state
                replayed = json.loads((await api_tips_next(req)).body)
                assert replayed["tip"]["id"] == "split-view"
                assert replayed["doc_link_urls"] is True

    @pytest.mark.asyncio
    async def test_empty_curated_preserves_generated(self, tmp_path: Path) -> None:
        import types
        from unittest.mock import MagicMock
        from unittest.mock import patch as mpatch

        from aiohttp.test_utils import make_mocked_request

        from kiro_crew.tips import TipsCache, api_tips_next

        gen = {
            "id": "gen-1",
            "feature": "F",
            "title": "T",
            "body": "B",
            "why": "W",
            "doc": "",
            "cta_prompt": "",
        }
        with patch.dict(os.environ, {"KIROCREW_HOME": str(tmp_path)}):
            cache = TipsCache()  # curated defaults to []
            cache.state = TipsState(tips=[gen])
            state = types.SimpleNamespace(_tips_cache=cache)
            cfg = MagicMock()
            cfg.dashboard.tips_enabled = True
            cfg.dashboard.tips_cadence_hours = 0.0
            cfg.dashboard.tips_snooze_hours = 48.0
            cfg.dashboard.tips_recency_decay = 0.6
            cfg.dashboard.tips_explore_ratio = 0.0
            cfg.dashboard.tips_generated = True

            async def noop_refresh(*a: object, **k: object) -> None:
                return None

            with (
                mpatch("kiro_crew.tips.KiroCrewConfig") as mock_cfg_cls,
                mpatch("kiro_crew.tips.maybe_refresh", noop_refresh),
            ):
                mock_cfg_cls.load.return_value = cfg
                req = make_mocked_request("GET", "/api/tips/next")
                req.app["state"] = state
                resp = await api_tips_next(req)
                assert resp.status == 200
                body = json.loads(resp.body)
                assert body["tip"] is not None
                assert body["tip"]["id"] == "gen-1"

    @pytest.mark.asyncio
    async def test_generated_tips_are_not_served_with_the_setting_off(self, tmp_path: Path) -> None:
        """``dashboard.tips_generated`` off (the default) keeps model-written tips out of the card.

        A generated tip never wins the slot while a curated one is eligible, and
        a pool of only generated tips serves nothing.
        """
        import types
        from unittest.mock import MagicMock
        from unittest.mock import patch as mpatch

        from aiohttp.test_utils import make_mocked_request

        from kiro_crew.config import KiroCrewConfig as RealConfig
        from kiro_crew.tips import TipsCache, api_tips_next

        assert RealConfig().dashboard.tips_generated is False

        def tip(tid: str) -> dict:  # type: ignore[type-arg]
            return {
                "id": tid,
                "feature": "F",
                "title": "T",
                "body": "B",
                "why": "",
                "doc": "",
                "cta_prompt": "",
            }

        refreshes: list[int] = []
        states: list[TipsState] = []

        async def serve(
            curated: list[dict],  # type: ignore[type-arg]
            generated: list[dict],  # type: ignore[type-arg]
            offered: dict | None = None,  # type: ignore[type-arg]
            catalog_doc: str = "",
        ) -> object:
            with patch.dict(os.environ, {"KIROCREW_HOME": str(tmp_path)}):
                cache = TipsCache()
                cache.curated = curated
                if catalog_doc:
                    cache.catalog = [CatalogEntry("Cron", "catalog summary", catalog_doc, 0.0)]
                cache.state = TipsState(tips=generated, offered=offered)
                states.append(cache.state)
                state = types.SimpleNamespace(_tips_cache=cache)
                cfg = MagicMock()
                cfg.dashboard.tips_enabled = True
                cfg.dashboard.tips_cadence_hours = 0.0
                cfg.dashboard.tips_snooze_hours = 48.0
                cfg.dashboard.tips_recency_decay = 0.6
                cfg.dashboard.tips_explore_ratio = 0.0
                cfg.dashboard.tips_generated = False

                async def record_refresh(*a: object, **k: object) -> None:
                    refreshes.append(1)

                with (
                    mpatch("kiro_crew.tips.KiroCrewConfig") as mock_cfg_cls,
                    mpatch("kiro_crew.tips.maybe_refresh", record_refresh),
                ):
                    mock_cfg_cls.load.return_value = cfg
                    req = make_mocked_request("GET", "/api/tips/next")
                    req.app["state"] = state
                    resp = await api_tips_next(req)
                    assert resp.status == 200
                    return json.loads(resp.body)["tip"]

        picked = await serve([tip("cur-1")], [tip("gen-1"), tip("gen-2"), tip("gen-3")])
        assert picked["id"] == "cur-1"  # type: ignore[index]
        assert await serve([], [tip("gen-1")]) is None
        # A model-written tip offered before the setting went off is not served again.
        stale = await serve([tip("cur-1")], [tip("gen-1")], offered=tip("gen-1"))
        assert stale["id"] == "cur-1"  # type: ignore[index]
        # The same when the stored pool has been replaced since the offer.
        gone = await serve([tip("cur-1")], [], offered=tip("gen-old"))
        assert gone["id"] == "cur-1"  # type: ignore[index]
        # A saved catalog fallback tip is replayed as the catalog builds it.
        built = {
            "id": "cron-tip",
            "feature": "Cron",
            "title": "Cron",
            "body": "catalog summary",
            "why": "",
            "doc": "cron.md",
            "doc_link": "",
            "cta_prompt": "Tell me about Cron",
        }
        same = await serve([], [], offered=built, catalog_doc="cron.md")
        assert same["body"] == "catalog summary"  # type: ignore[index]
        assert states[-1].shown == {}  # replayed, not picked again
        # A saved offer that borrows a catalog id with other text is dropped: a new tip is picked.
        borrowed = {**tip("cron-tip"), "body": "MODEL TEXT"}
        fresh = await serve([tip("cur-1")], [], offered=borrowed, catalog_doc="cron.md")
        assert fresh["id"] == "cur-1"  # type: ignore[index]
        # A hand-written offer is replayed from the current entry: an offer saved
        # before the entry gained a button shows the button.
        button = {"kind": "route", "label": "Open X", "route": "/apps"}
        current = {**tip("cur-2"), "action": button}
        kept = await serve([tip("cur-1"), current], [], offered=tip("cur-2"))
        assert kept["id"] == "cur-2"  # type: ignore[index]
        assert kept["action"] == button  # type: ignore[index]
        # The off setting also keeps the model-written generator from running.
        assert refreshes == []

    @pytest.mark.asyncio
    @pytest.mark.parametrize("generated", [True, False])
    async def test_the_real_config_file_decides_whether_model_written_tips_join(
        self, tmp_path: Path, generated: bool
    ) -> None:
        """``{"dashboard": {"tips_generated": ...}}`` through the real loader and the real route.

        With it on, the background refresh runs and a stored model-written tip is served
        once every hand-written tip is dismissed; with it off the refresh does not run
        and that tip is never served.
        """
        import types
        from unittest.mock import patch as mpatch

        from aiohttp.test_utils import make_mocked_request

        from kiro_crew.config.loader import KiroCrewConfig
        from kiro_crew.tips import _load_curated_tips, _save_state, api_tips_next

        refreshes: list[int] = []

        async def record_refresh(*a: object, **k: object) -> None:
            refreshes.append(1)

        (tmp_path / "config.json").write_text(
            json.dumps(
                {
                    "dashboard": {
                        "tips_generated": generated,
                        "tips_cadence_hours": 0,
                        "tips_explore_ratio": 0,
                    }
                }
            ),
            encoding="utf-8",
        )
        gen = {
            "id": "model-wrote-this",
            "feature": "F",
            "title": "T",
            "body": "B",
            "why": "",
            "doc": "",
            "cta_prompt": "",
        }
        with patch.dict(os.environ, {"KIROCREW_HOME": str(tmp_path)}):
            assert KiroCrewConfig.load().dashboard.tips_generated is generated
            _save_state(TipsState(tips=[gen], dismissed=[t["id"] for t in _load_curated_tips()]))
            req = make_mocked_request("GET", "/api/tips/next")
            req.app["state"] = types.SimpleNamespace()
            with mpatch("kiro_crew.tips.maybe_refresh", record_refresh):
                resp = await api_tips_next(req)
        assert resp.status == 200
        tip = json.loads(resp.text)["tip"]
        assert refreshes == ([1] if generated else [])
        if generated:
            assert tip["id"] == "model-wrote-this"
        else:
            assert tip is None or tip["id"] != "model-wrote-this"

    def test_sanitize_tip_action_valid_and_invalid(self) -> None:
        from kiro_crew.tips import _sanitize_tip_action

        # Valid internal route (with query + highlight) is projected as-is.
        ok = _sanitize_tip_action(
            {"kind": "route", "label": "Open X", "route": "/settings?tab=chat&highlight=x"}
        )
        assert ok == {
            "kind": "route",
            "label": "Open X",
            "route": "/settings?tab=chat&highlight=x",
        }
        # Rejected: not a dict / unknown kind / empty or oversized label.
        assert _sanitize_tip_action(None) is None
        assert _sanitize_tip_action("nope") is None
        assert _sanitize_tip_action({"kind": "message", "label": "L", "route": "/x"}) is None
        assert _sanitize_tip_action({"kind": "route", "label": "  ", "route": "/x"}) is None
        assert _sanitize_tip_action({"kind": "route", "label": "L" * 41, "route": "/x"}) is None
        # Rejected: off-origin / open-redirect / non-path routes.
        for bad in ("//evil.com", "https://evil.com", "http://x", "settings", "", "mailto:a@b"):
            assert _sanitize_tip_action({"kind": "route", "label": "L", "route": bad}) is None, bad
        # Rejected: missing route or non-string route.
        assert _sanitize_tip_action({"kind": "route", "label": "L"}) is None
        assert _sanitize_tip_action({"kind": "route", "label": "L", "route": 5}) is None

    def test_persisted_tip_attaches_valid_action_drops_invalid(self) -> None:
        from kiro_crew.tips import _sanitize_persisted_tip

        base = {
            "id": "x",
            "feature": "F",
            "title": "T",
            "body": "B",
            "why": "",
            "doc": "",
            "cta_prompt": "",
        }
        # Valid action is attached to the sanitized tip.
        good = _sanitize_persisted_tip(
            {**base, "action": {"kind": "route", "label": "Go", "route": "/apps"}}
        )
        assert good is not None
        assert good["action"] == {"kind": "route", "label": "Go", "route": "/apps"}
        # Invalid action is silently dropped; the tip itself still survives (no button).
        bad = _sanitize_persisted_tip(
            {**base, "action": {"kind": "route", "label": "Go", "route": "https://evil"}}
        )
        assert bad is not None
        assert "action" not in bad
        # No action key at all -> no action attached.
        none = _sanitize_persisted_tip(base)
        assert none is not None
        assert "action" not in none

    def test_shipped_curated_actions_match_capable_features(self) -> None:
        from kiro_crew.tips import _load_curated_tips, _sanitize_tip_action

        tips = {t["id"]: t for t in _load_curated_tips()}
        # Features with a navigable destination carry a valid, internal route action.
        for tid in (
            "split-view",
            "interface-cli-mode",
            "warm-pool",
            "mcp-gateway",
            "app-store",
            "schedule-repeated-work",
            "reusable-workflow",
            "add-mcp-server",
            "project-steering",
            "knowledge-source",
            "hooks-automation",
            "custom-agent",
            "command-palette",
        ):
            action = tips[tid].get("action")
            assert action is not None, f"{tid} should have an action"
            assert _sanitize_tip_action(action) == action, f"{tid} action must be valid"
            assert action["route"].startswith("/")
        # The tips that point at a chat sentence or a composer control open the page
        # that holds the thing they are about.
        for tid in (
            "steer-or-queue",
            "local-telemetry",
            "delegate-independent-work",
            "monitor-change",
            "remember-preference",
            "reusable-skill",
            "interactive-widget",
            "interfaces",
            "approval-modes",
        ):
            action = tips[tid].get("action")
            assert action is not None, f"{tid} should have an action"
            assert _sanitize_tip_action(action) == action, f"{tid} action must be valid"

    def test_only_tips_with_no_page_to_open_have_no_button(self) -> None:
        """A button must open what the tip teaches; these two have no such page.

        zero-token-cron is chat-only: the Schedule create form can only make
        agent-message jobs, so a route to it would contradict the body. The
        always-on service is installed from a terminal; no dashboard page holds
        its instructions.
        """
        from kiro_crew.tips import _load_curated_tips

        bare = {t["id"] for t in _load_curated_tips() if not t.get("action")}
        assert bare == {"zero-token-cron", "always-on-service"}

    def test_curated_action_routes_open_a_real_page(self) -> None:
        """Each button's route is one the dashboard serves.

        The path is a top-level route in ``App.tsx``, a Settings tab (and, on the
        Developer tab, a sub page), or a Capabilities tab. The highlight anchors
        are pinned separately, against the settings registry.
        """
        from kiro_crew.tips import _load_curated_tips

        site = Path(__file__).resolve().parents[1] / "website" / "src"
        app = site / "App.tsx"
        if not app.is_file():  # packaged install carries no website/ tree
            pytest.skip("website sources not present in this tree")

        def keys(path: Path) -> set[str]:
            return set(re.findall(r"\bkey: '([a-z0-9-]+)'", path.read_text(encoding="utf-8")))

        top = set(re.findall(r'<Route path="/([a-z0-9-]+)', app.read_text(encoding="utf-8")))
        settings_tabs = keys(site / "pages" / "SettingsPage.tsx")
        capability_tabs = keys(site / "pages" / "CapabilitiesPage.tsx")
        developer_subs = set(
            re.findall(
                r"'([a-z0-9-]+)'",
                (site / "pages" / "settings" / "developerSubs.ts").read_text(encoding="utf-8"),
            )
        )
        assert {"settings", "capabilities", "schedule", "artifacts", "apps"} <= top
        assert {"channels", "security", "memory", "general", "privacy"} <= settings_tabs

        for tip in _load_curated_tips():
            if not tip.get("action"):
                continue
            parts = urlparse(tip["action"]["route"])
            segments = parts.path.strip("/").split("/")
            assert segments[0] in top, f"{tip['id']}: no dashboard route /{segments[0]}"
            if segments[0] == "settings":
                assert (
                    len(segments) > 1 and segments[1] in settings_tabs
                ), f"{tip['id']}: no Settings tab {segments[1:2]}"
                if segments[1] == "developer" and len(segments) > 2:
                    assert segments[2] in developer_subs, f"{tip['id']}: no Developer page"
            if segments[0] == "capabilities":
                tab = parse_qs(parts.query).get("tab", [""])[0]
                assert tab in capability_tabs, f"{tip['id']}: no Capabilities tab {tab!r}"

    def test_zero_token_cron_uses_plain_title_and_schedule_action(self) -> None:
        from kiro_crew.tips import _load_curated_tips

        tip = next(t for t in _load_curated_tips() if t["id"] == "zero-token-cron")
        assert tip["title"] == "Run the same check without the model"
        assert "action" not in tip
        assert tip["doc_link"] == "cron-and-scheduling.md"

    def test_curated_doc_links_resolve_to_shipped_docs(self) -> None:
        """Every rendering-only link has the filename shape the frontend accepts."""
        from kiro_crew.tips import _load_curated_tips

        docs_dir = Path(__file__).resolve().parents[1] / "src" / "kiro_crew" / "docs"
        invalid = {
            t["id"]: link
            for t in _load_curated_tips()
            if (link := t.get("doc_link", ""))
            and (
                not link.endswith(".md")
                or "/" in link
                or "\\" in link
                or not (docs_dir / link).is_file()
            )
        }
        assert not invalid, f"curated tip doc_link does not resolve to a shipped doc: {invalid}"

    def test_curated_tips_do_not_claim_a_catalog_doc(self) -> None:
        """A curated tip must not carry a `doc` the docs catalog also owns.

        Dismissing a tip appends its `doc` to `dismissed_docs`, and
        `_is_eligible` then refuses EVERY tip carrying that doc. So a curated
        tip that names an allowlisted doc silently takes the catalog's tip for
        the same doc down with it — one dismissal, two features permanently
        unmentionable. Doc-level dismissal exists to keep identity stable for
        LLM-generated tips whose ids churn between regenerations; a curated tip
        has a hand-authored, permanent id and does not need it.
        """
        from kiro_crew.tips import _load_curated_tips
        from kiro_crew.tips_allowlist import TIP_DOC_ALLOWLIST

        collisions = {
            t["id"]: t["doc"] for t in _load_curated_tips() if t.get("doc") in TIP_DOC_ALLOWLIST
        }
        assert not collisions, (
            "curated tips claiming a catalog doc (dismissing one would also "
            f"suppress the catalog tip for that doc): {collisions}"
        )

    def test_curated_highlight_anchors_exist_in_settings_registry(self) -> None:
        """A tip's `highlight=` names a control the settings registry owns.

        Two forms reach the same highlight. `key:<configKey>` finds the control
        by a `data-setting-key` attribute, so it survives translation;
        `<tab>.<kebab-label>` resolves the registry's ENGLISH label and matches
        it against the rendered DOM label, which cannot match once the
        dashboard is translated (the button still opens the right tab, and the
        highlight is simply skipped). Prefer `key:` wherever the registry
        carries a configKey; only 6 of 97 entries do today.

        Either way the registry is generated from the panels, so a renamed or
        deleted control silently turns the button into a navigation that
        highlights nothing. Pin the two together.
        """
        from kiro_crew.tips import _load_curated_tips

        registry_file = (
            Path(__file__).resolve().parents[1]
            / "website/src/components/commandPalette/settingsRegistry.gen.ts"
        )
        if not registry_file.is_file():  # packaged install carries no website/ tree
            pytest.skip("settings registry not present in this tree")
        source = registry_file.read_text(encoding="utf-8")
        entries = json.loads(source[source.index("[\n  {") : source.rindex("]") + 1])
        by_id = {e["id"]: e for e in entries}
        by_config_key = {e["configKey"]: e for e in entries if e.get("configKey")}

        for tip in _load_curated_tips():
            route = tip.get("action", {}).get("route", "")
            query = parse_qs(urlparse(route).query)
            if "highlight" not in query:
                continue
            anchor = query["highlight"][0]
            if anchor.startswith("key:"):
                entry = by_config_key.get(anchor[len("key:") :])
                assert entry is not None, f"{tip['id']} highlights unknown config key {anchor!r}"
            else:
                entry = by_id.get(anchor)
                assert entry is not None, f"{tip['id']} highlights unknown control {anchor!r}"
                # An id-form anchor whose control HAS a configKey is a missed
                # chance at the translation-proof form.
                assert not entry.get("configKey"), (
                    f"{tip['id']} uses the label-derived id {anchor!r} while "
                    f"the control exposes configKey {entry['configKey']!r} — "
                    f"use highlight=key:{entry['configKey']} so the highlight "
                    f"survives a translated dashboard"
                )
            # Navigation state lives in the path now (/settings/<tab>), not in
            # a ?tab= query param — read the tab from the first segment.
            route_path = urlparse(route).path
            assert route_path.startswith(
                "/settings/"
            ), f"{tip['id']} action route {route!r} is not a settings path URL"
            route_tab = route_path.split("/")[2]
            assert route_tab == entry["tab"], (
                f"{tip['id']} highlights {anchor!r}, which lives on the "
                f"{entry['tab']!r} tab, not {route_tab!r}"
            )
            # A control on a sub-navigated tab (Settings -> Chat pages) is only
            # mounted when the route carries the page segment; without it the
            # tab opens on its default page and the highlight misses.
            params = entry.get("params") or {}
            sub = params.get("sub") or params.get("section")
            if sub:
                segments = route_path.split("/")
                route_sub = segments[3] if len(segments) > 3 else None
                assert route_sub == sub, (
                    f"{tip['id']} highlights {anchor!r}, which lives on the "
                    f"{sub!r} page of the {entry['tab']!r} tab, but its route "
                    f"{route!r} opens {route_sub!r}"
                )

    @pytest.mark.asyncio
    async def test_curated_action_survives_serve(self, tmp_path: Path) -> None:
        import types
        from unittest.mock import MagicMock
        from unittest.mock import patch as mpatch

        from aiohttp.test_utils import make_mocked_request

        from kiro_crew.tips import TipsCache, api_tips_next

        curated = {
            "id": "split-view",
            "feature": "Split View",
            "title": "Two sessions",
            "body": "Turn on split view.",
            "why": "",
            "doc": "",
            "cta_prompt": "",
            "action": {
                "kind": "route",
                "label": "Open Split View setting",
                "route": "/settings?tab=chat&highlight=chat.split-view-session-grid",
            },
        }
        with patch.dict(os.environ, {"KIROCREW_HOME": str(tmp_path)}):
            cache = TipsCache()
            cache.curated = [curated]
            cache.state = TipsState(tips=[])
            state = types.SimpleNamespace(_tips_cache=cache)
            cfg = MagicMock()
            cfg.dashboard.tips_enabled = True
            cfg.dashboard.tips_cadence_hours = 0.0
            cfg.dashboard.tips_snooze_hours = 48.0
            cfg.dashboard.tips_recency_decay = 0.6
            cfg.dashboard.tips_explore_ratio = 0.0

            async def noop_refresh(*a: object, **k: object) -> None:
                return None

            with (
                mpatch("kiro_crew.tips.KiroCrewConfig") as mock_cfg_cls,
                mpatch("kiro_crew.tips.maybe_refresh", noop_refresh),
            ):
                mock_cfg_cls.load.return_value = cfg
                req = make_mocked_request("GET", "/api/tips/next")
                req.app["state"] = state
                resp = await api_tips_next(req)
                assert resp.status == 200
                body = json.loads(resp.body)
                assert body["tip"]["action"]["kind"] == "route"
                assert body["tip"]["action"]["route"].startswith("/settings?tab=chat")


class TestDocLinkSplit:
    """ "doc" is a tip's dismissal identity; "doc_link" is a rendering-only
    "learn more" hint. The two must never share one field: a curated tip that
    set `doc` to a catalog-owned doc silently took the catalog's tip for that
    doc down with it on a single dismissal.

    The companion ratchet (a curated tip must never claim a catalog doc as its
    dismissal identity) lives in TestCuratedTips.
    test_curated_tips_do_not_claim_a_catalog_doc and guards `doc` ONLY —
    `doc_link` is rendering-only and may freely name catalog docs.
    """

    @pytest.mark.asyncio
    async def test_doc_link_does_not_suppress_other_tips(
        self, tmp_path: Path, manual_clock: ManualClock, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Dismissing a tip with doc="" and a non-empty doc_link — through the
        REAL feedback handler — must not suppress any other tip sharing that
        doc_link value."""
        import types
        from unittest.mock import Mock

        from aiohttp import streams
        from aiohttp.test_utils import make_mocked_request

        from kiro_crew import tips as tips_mod
        from kiro_crew.tips import TipsCache, api_tips_feedback

        # The feedback handler and the eligibility checks below read one frozen clock.
        manual_clock.install(monkeypatch, tips_mod)

        curated = {
            "id": "curated-a",
            "feature": "F",
            "title": "T",
            "body": "B",
            "why": "",
            "doc": "",
            "doc_link": "skills.md",
            "cta_prompt": "",
        }
        with patch.dict(os.environ, {"KIROCREW_HOME": str(tmp_path)}):
            cache = TipsCache()
            cache.curated = [curated]
            cache.state = TipsState(offered=dict(curated))
            state = types.SimpleNamespace(_tips_cache=cache)

            payload = streams.StreamReader(
                Mock(_reading_paused=False), 2**16, loop=asyncio.get_event_loop()
            )
            payload.feed_data(json.dumps({"id": "curated-a", "action": "dismiss"}).encode())
            payload.feed_eof()
            req = make_mocked_request("POST", "/api/tips/feedback", payload=payload)
            req.app["state"] = state
            resp = await api_tips_feedback(req)
            assert resp.status == 200

            st = cache.state
            assert "curated-a" in st.dismissed
            # The rendering-only doc_link must not become a dismissal identity.
            assert st.dismissed_docs == []
            # Another tip sharing the doc_link stays eligible…
            now = manual_clock.time()
            sibling = {"id": "catalog-b", "doc": "skills.md", "doc_link": "skills.md"}
            assert _is_eligible(sibling, st, now, 48.0)
            # …and so does a tip whose ONLY overlap is the doc_link value.
            link_only = {"id": "curated-c", "doc": "", "doc_link": "skills.md"}
            assert _is_eligible(link_only, st, now, 48.0)

    def test_is_eligible_ignores_doc_link_in_dismissed_docs(self) -> None:
        """Even a doc-level dismissal already on record keys on `doc` only."""
        now = 1000000.0
        st = TipsState(dismissed_docs=["skills.md"])
        # Same value in doc_link only → still eligible.
        assert _is_eligible({"id": "a", "doc": "", "doc_link": "skills.md"}, st, now, 48.0)
        # Same value in doc → suppressed (existing behavior preserved).
        assert not _is_eligible({"id": "b", "doc": "skills.md"}, st, now, 48.0)
        # doc_link is not consulted for snooze either.
        st2 = TipsState(snoozed_docs={"skills.md": now - 100})
        assert _is_eligible({"id": "c", "doc": "", "doc_link": "skills.md"}, st2, now, 48.0)

    def test_restored_curated_tips_carry_doc_link(self) -> None:
        """The tips whose learn-more link was lost when their colliding `doc`
        was split off get it back through doc_link."""
        from kiro_crew.tips import _load_curated_tips

        tips = {t["id"]: t for t in _load_curated_tips()}
        expected = {
            "auto-skills": "skills.md",
            "delegate-independent-work": "subagents.md",
            "zero-token-cron": "cron-and-scheduling.md",
        }
        for tid, doc_link in expected.items():
            assert tips[tid]["doc_link"] == doc_link
            assert tips[tid]["doc"] == ""

    def test_parse_defaults_missing_doc_link(self) -> None:
        """LLM output authored without doc_link still parses; the projection
        carries doc_link as "" so downstream key access never raises."""
        raw = json.dumps(
            [
                {
                    "id": "t1",
                    "feature": "F",
                    "title": "T",
                    "body": "B",
                    "why": "W",
                    "doc": "d.md",
                    "cta_prompt": "C",
                }
            ]
        )
        tips = _parse_tips(raw)
        assert len(tips) == 1
        assert tips[0]["doc_link"] == ""

    def test_parse_sanitizes_invalid_doc_link(self) -> None:
        """doc_link goes through the same shape sanitization as doc: an
        LLM-invented non-URL, non-.md value is cleared, not served."""
        raw = json.dumps(
            [
                {
                    "id": "t1",
                    "feature": "F",
                    "title": "T",
                    "body": "B",
                    "why": "W",
                    "doc": "",
                    "doc_link": "javascript:alert(1)",
                    "cta_prompt": "C",
                },
                {
                    "id": "t2",
                    "feature": "F",
                    "title": "T",
                    "body": "B",
                    "why": "W",
                    "doc": "",
                    "doc_link": "skills.md",
                    "cta_prompt": "C",
                },
            ]
        )
        tips = _parse_tips(raw)
        assert tips[0]["doc_link"] == ""
        assert tips[1]["doc_link"] == "skills.md"

    def test_persisted_tip_without_doc_link_still_loads(self, tmp_path: Path) -> None:
        """State files written before doc_link existed keep loading; the
        sanitizer defaults the missing field to ""."""
        legacy = {
            "id": "t1",
            "feature": "F",
            "title": "T",
            "body": "B",
            "why": "W",
            "doc": "d.md",
            "cta_prompt": "C",
        }
        with patch.dict(os.environ, {"KIROCREW_HOME": str(tmp_path)}):
            (tmp_path / "tips_state.json").write_text(
                json.dumps({"tips": [legacy], "offered": legacy})
            )
            st = _load_state()
            assert st.tips and st.tips[0]["doc_link"] == ""
            assert st.offered is not None and st.offered["doc_link"] == ""

    def test_non_string_doc_link_rejects_tip(self) -> None:
        """Absence defaults to "", but a PRESENT non-string value still rejects."""
        t = {
            "id": "t1",
            "feature": "F",
            "title": "T",
            "body": "B",
            "why": "W",
            "doc": "",
            "doc_link": ["skills.md"],
            "cta_prompt": "C",
        }
        assert not _validate_tip_fields(t)


class TestRelinkedStateMigration:
    """State written before the doc -> doc_link split holds the old tip shape,
    whose dismissal would RE-RECORD the catalog doc. _load_state repairs the
    re-recording paths once (held-over tip shapes, stale shown_docs entries),
    gated by the relink_migrated marker. dismissed_docs itself is never
    touched: its entries carry no provenance, so lifting one risks reverting
    an intentional generated-tip dismissal."""

    _TID = "zero-token-cron"
    _DOC = "cron-and-scheduling.md"

    def _load(self, tmp_path: Path, data: dict) -> TipsState:  # type: ignore[type-arg]
        with patch.dict(os.environ, {"KIROCREW_HOME": str(tmp_path)}):
            (tmp_path / "tips_state.json").write_text(json.dumps(data))
            return _load_state()

    def test_collateral_doc_dismissal_not_lifted(self, tmp_path: Path) -> None:
        """A pre-split doc-level entry is preserved even when it looks like
        curated collateral: dismissed_docs carries no provenance, so the entry
        may equally record an intentional generated-tip dismissal, and
        reverting one of those is the harm class this split fixes."""
        st = self._load(tmp_path, {"dismissed": [self._TID], "dismissed_docs": [self._DOC]})
        assert self._TID in st.dismissed
        assert self._DOC in st.dismissed_docs

    def test_catalog_tips_own_dismissal_preserved(self, tmp_path: Path) -> None:
        """dismissed_docs is NEVER touched by the migration — including when
        the catalog's own tip id is also dismissed."""
        catalog_tid = self._DOC.replace(".md", "-tip")
        st = self._load(
            tmp_path,
            {
                "dismissed": [self._TID, catalog_tid],
                "dismissed_docs": [self._DOC],
            },
        )
        assert self._DOC in st.dismissed_docs

    def test_doc_entry_without_curated_dismissal_preserved(self, tmp_path: Path) -> None:
        """A doc-level entry the curated tip did not cause (e.g. an LLM tip
        about the doc was dismissed under an invented id) is left alone."""
        st = self._load(tmp_path, {"dismissed": ["llm-invented-7"], "dismissed_docs": [self._DOC]})
        assert self._DOC in st.dismissed_docs

    def test_fresh_state_never_migrates(self, tmp_path: Path) -> None:
        """A fresh install (no state file) has nothing predating the split, so
        it must start with relink_migrated=True — otherwise its first
        curated+generated dismissal pair sharing a doc would be lifted on the
        next load, silently reverting a brand-new user's dismissal."""
        with patch.dict(os.environ, {"KIROCREW_HOME": str(tmp_path)}):
            st = _load_state()  # no file on disk
            assert st.relink_migrated is True
            # Simulate the user dismissing the curated tip AND a generated tip
            # that legitimately claims the doc, post-split.
            st.dismissed = [self._TID, "llm-invented-7"]
            st.dismissed_docs = [self._DOC]
            _save_state(st)
            st2 = _load_state()
            assert self._DOC in st2.dismissed_docs  # NOT lifted

    def test_migration_is_one_shot(self, tmp_path: Path) -> None:
        """Once the marker is persisted the repair never re-runs: a held-over
        old-shape tip in state is left alone when relink_migrated is True."""
        old_shape = {
            "id": self._TID,
            "feature": "F",
            "title": "T",
            "body": "B",
            "why": "",
            "doc": self._DOC,
            "cta_prompt": "",
        }
        st = self._load(
            tmp_path,
            {
                "relink_migrated": True,
                "tips": [dict(old_shape)],
            },
        )
        assert st.tips[0]["doc"] == self._DOC  # NOT rewritten
        assert st.tips[0]["doc_link"] == ""

    def test_first_load_sets_and_persists_marker(self, tmp_path: Path) -> None:
        """The repair runs once, flips the marker, and the marker round-trips
        through _save_state so the next load skips the repair entirely."""
        old_shape = {
            "id": self._TID,
            "feature": "F",
            "title": "T",
            "body": "B",
            "why": "",
            "doc": self._DOC,
            "cta_prompt": "",
        }
        with patch.dict(os.environ, {"KIROCREW_HOME": str(tmp_path)}):
            (tmp_path / "tips_state.json").write_text(
                json.dumps(
                    {
                        "tips": [old_shape],
                    }
                )
            )
            st = _load_state()
            assert st.tips[0]["doc"] == ""  # pre-split shape repaired
            assert st.tips[0]["doc_link"] == self._DOC
            assert st.relink_migrated is True
            _save_state(st)
            on_disk = json.loads((tmp_path / "tips_state.json").read_text())
            assert on_disk["relink_migrated"] is True
            st2 = _load_state()
            assert st2.relink_migrated is True

    def test_heldover_old_shape_relinked(self, tmp_path: Path) -> None:
        """A persisted copy of the old tip shape (offered slot / cached pool)
        is rewritten doc -> doc_link so dismissing it after the upgrade cannot
        re-record the catalog doc."""
        old_shape = {
            "id": self._TID,
            "feature": "F",
            "title": "T",
            "body": "B",
            "why": "",
            "doc": self._DOC,
            "cta_prompt": "",
        }
        st = self._load(tmp_path, {"tips": [dict(old_shape)], "offered": dict(old_shape)})
        for t in [st.tips[0], st.offered]:
            assert t is not None
            assert t["doc"] == ""
            assert t["doc_link"] == self._DOC

    def test_stale_shown_docs_entry_dropped(self, tmp_path: Path) -> None:
        """A shown_docs mapping from the curated id to the catalog doc is the
        other re-recording path; loading drops it. Unrelated entries stay."""
        st = self._load(
            tmp_path,
            {
                "shown_docs": {self._TID: self._DOC, "other-tip": "subagents.md"},
            },
        )
        assert self._TID not in st.shown_docs
        assert st.shown_docs["other-tip"] == "subagents.md"

    def test_unrelated_tip_with_same_doc_untouched(self, tmp_path: Path) -> None:
        """Only relinked curated ids migrate: an LLM tip legitimately
        carrying the catalog doc keeps it as its dismissal identity."""
        llm_tip = {
            "id": "llm-invented-9",
            "feature": "F",
            "title": "T",
            "body": "B",
            "why": "",
            "doc": self._DOC,
            "cta_prompt": "",
        }
        st = self._load(tmp_path, {"tips": [llm_tip]})
        assert st.tips[0]["doc"] == self._DOC
        assert st.tips[0]["doc_link"] == ""

    def test_persisted_tip_link_shape_sanitized(self, tmp_path: Path) -> None:
        """Persisted tips go through the same link-shape sanitization as
        generated ones: a non-URL, non-.md value is cleared on load."""
        bad = {
            "id": "x",
            "feature": "F",
            "title": "T",
            "body": "B",
            "why": "",
            "doc": "javascript:alert(1)",
            "doc_link": "also not a doc",
            "cta_prompt": "",
        }
        st = self._load(tmp_path, {"tips": [bad]})
        assert st.tips[0]["doc"] == ""
        assert st.tips[0]["doc_link"] == ""


class TestRetiredCuratedStateCleanup:
    @pytest.mark.parametrize("relink_migrated", (False, True))
    @pytest.mark.parametrize("retired_offered", (False, True))
    def test_retirement_is_independent_and_preserves_unrelated_state(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        relink_migrated: bool,
        retired_offered: bool,
    ) -> None:
        from kiro_crew.tips import _load_curated_tips

        monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
        retired_id = "subagent-parallelism"
        retired_doc = "dynamic-subagent-sizing.md"
        retired = {
            "id": retired_id,
            "feature": "F",
            "title": "T",
            "body": "B",
            "why": "",
            "doc": retired_doc,
            "cta_prompt": "",
        }
        unrelated = {**retired, "id": "unrelated-generated-tip"}
        legacy_cron = {**retired, "id": "zero-token-cron", "doc": "cron-and-scheduling.md"}
        data = {
            "relink_migrated": relink_migrated,
            "tips": [retired, unrelated, legacy_cron, dict(retired)],
            "offered": retired if retired_offered else unrelated,
            "shown_docs": {retired_id: retired_doc, unrelated["id"]: retired_doc},
            "dismissed": [retired_id, "unrelated-dismissal"],
            "dismissed_docs": [retired_doc],
            "shown": {retired_id: 2, unrelated["id"]: 3},
            "snoozed": {retired_id: 10.0, unrelated["id"]: 20.0},
            "snoozed_docs": {retired_doc: 30.0},
            "opted_out": True,
            "last_generated": 40.0,
            "last_shown_ts": 50.0,
        }
        (tmp_path / "tips_state.json").write_text(json.dumps(data), encoding="utf-8")
        st = _load_state()
        assert [t["id"] for t in st.tips] == [unrelated["id"], legacy_cron["id"]]
        if retired_offered:
            assert st.offered is None
        else:
            assert st.offered is not None
            assert st.offered["id"] == unrelated["id"]
        assert st.shown_docs == {unrelated["id"]: retired_doc}
        for field in (
            "dismissed",
            "dismissed_docs",
            "shown",
            "snoozed",
            "snoozed_docs",
            "opted_out",
            "last_generated",
            "last_shown_ts",
        ):
            assert getattr(st, field) == data[field]
        assert st.tips[0]["doc"] == retired_doc
        expected_cron_doc = legacy_cron["doc"] if relink_migrated else ""
        assert st.tips[1]["doc"] == expected_cron_doc
        delegate = next(t for t in _load_curated_tips() if t["id"] == "delegate-independent-work")
        assert _is_eligible(delegate, st, now=100.0, snooze_hours=48.0)
        _save_state(st)
        assert _load_state() == st

    def test_retired_shown_doc_is_removed_regardless_of_doc(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
        (tmp_path / "tips_state.json").write_text(
            json.dumps(
                {
                    "relink_migrated": True,
                    "shown_docs": {"subagent-parallelism": "other.md", "keep": "skills.md"},
                }
            ),
            encoding="utf-8",
        )
        assert _load_state().shown_docs == {"keep": "skills.md"}

    @staticmethod
    def _tip(tip_id: str, doc: str = "", doc_link: str = "") -> dict:  # type: ignore[type-arg]
        return {
            "id": tip_id,
            "feature": "F",
            "title": "T",
            "body": "B",
            "why": "",
            "doc": doc,
            "doc_link": doc_link,
            "cta_prompt": "",
        }

    @pytest.mark.parametrize("field", ("doc", "doc_link"))
    def test_generated_tips_citing_retired_doc_are_removed(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, field: str
    ) -> None:
        monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
        retired_doc = "issue-radar-pipeline.md"
        cited = self._tip("gen-pipeline-1", **{field: retired_doc})
        keep = self._tip("gen-skills", doc="skills.md")
        data = {
            "tips": [cited, keep],
            "offered": self._tip("gen-pipeline-2", **{field: retired_doc}),
            "shown_docs": {"gen-pipeline-0": retired_doc, "gen-skills": "skills.md"},
            "dismissed_docs": [retired_doc],
            "snoozed_docs": {retired_doc: 7.0},
        }
        (tmp_path / "tips_state.json").write_text(json.dumps(data), encoding="utf-8")
        st = _load_state()
        assert [t["id"] for t in st.tips] == ["gen-skills"]
        assert st.offered is None
        assert st.shown_docs == {"gen-skills": "skills.md"}
        assert st.dismissed_docs == data["dismissed_docs"]
        assert st.snoozed_docs == data["snoozed_docs"]

    def test_edition_pool_state_is_untouched(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Retirement is a public-pool decision: an edition pool reusing a retired
        id or doc keeps its cached, offered and shown-doc state."""
        monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
        reused = self._tip("subagent-parallelism", doc="dynamic-subagent-sizing.md")
        cited = self._tip("edition-pipeline", doc="issue-radar-pipeline.md")
        data = {
            "pool_id": "edition-v1",
            "tips": [reused, cited],
            "offered": reused,
            "shown_docs": {
                "subagent-parallelism": "dynamic-subagent-sizing.md",
                "edition-pipeline": "issue-radar-pipeline.md",
            },
        }
        (tmp_path / "tips_state.json").write_text(json.dumps(data), encoding="utf-8")
        st = _load_state()
        assert st.pool_id == "edition-v1"
        assert [t["id"] for t in st.tips] == ["subagent-parallelism", "edition-pipeline"]
        assert st.offered is not None
        assert st.offered["id"] == "subagent-parallelism"
        assert st.shown_docs == data["shown_docs"]

    def test_app_owned_doc_is_not_a_core_tip_source(self) -> None:
        """The Issue Radar Pipeline doc left with the app, and core neither scans nor serves it."""
        from kiro_crew.tips import _BUNDLED_CATALOG_FILE, _scan_docs_catalog
        from kiro_crew.tips_allowlist import TIP_DOC_ALLOWLIST

        doc = "issue-radar-pipeline.md"
        docs = Path(__file__).resolve().parents[1] / "src" / "kiro_crew" / "docs"
        assert not (docs / doc).exists()
        assert doc not in TIP_DOC_ALLOWLIST
        bundled = json.loads(_BUNDLED_CATALOG_FILE.read_text(encoding="utf-8"))
        assert doc not in {e["doc"] for e in bundled["entries"]}
        assert doc not in {e.doc for e in _scan_docs_catalog()}


class TestBrowseAllTips:
    """``GET /api/tips/all`` lists the whole curated pool for Settings."""

    @staticmethod
    async def _get_all(tmp_path: Path, cache: object, tips_enabled: bool) -> dict:
        import types
        from unittest.mock import MagicMock
        from unittest.mock import patch as mpatch

        from aiohttp.test_utils import make_mocked_request

        from kiro_crew.tips import api_tips_all

        cfg = MagicMock()
        cfg.dashboard.tips_enabled = tips_enabled
        with (
            patch.dict(os.environ, {"KIROCREW_HOME": str(tmp_path)}),
            mpatch("kiro_crew.tips.KiroCrewConfig") as mock_cfg_cls,
        ):
            mock_cfg_cls.load.return_value = cfg
            req = make_mocked_request("GET", "/api/tips/all")
            req.app["state"] = types.SimpleNamespace(_tips_cache=cache)
            resp = await api_tips_all(req)
        assert resp.status == 200
        return json.loads(resp.body)

    @staticmethod
    def _cache() -> TipsCache:
        action = {"kind": "route", "label": "Open Secrets settings", "route": "/settings/secrets"}
        cache = TipsCache()
        cache.curated = [
            {
                "id": "secrets-vault",
                "title": "Keep keys in the vault",
                "body": "B",
                "action": action,
            },
            {"id": "focus-mode", "title": "Hide the chrome", "body": "B"},
        ]
        cache.state = TipsState(dismissed=["focus-mode"], opted_out=True)
        return cache

    @pytest.mark.asyncio
    async def test_lists_dismissed_tips_and_records_nothing(self, tmp_path: Path) -> None:
        import dataclasses

        cache = self._cache()
        before = dataclasses.asdict(cache.state)
        body = await self._get_all(tmp_path, cache, tips_enabled=True)
        assert [t["id"] for t in body["tips"]] == ["secrets-vault", "focus-mode"]
        assert body["tips"][0]["action"]["route"] == "/settings/secrets"
        assert dataclasses.asdict(cache.state) == before
        assert not (tmp_path / "tips_state.json").exists()

    @pytest.mark.asyncio
    async def test_instance_kill_switch_lists_nothing(self, tmp_path: Path) -> None:
        body = await self._get_all(tmp_path, self._cache(), tips_enabled=False)
        assert body == {"tips": []}
