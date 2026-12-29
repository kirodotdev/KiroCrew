"""Tests for Slack Home Tab (_publish_home_tab)."""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass, field
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from redaction_structured_cases import PEM_BEGIN, PEM_BODY, PEM_END

from kiro_crew.security import (
    REDACTED_CREDENTIAL_TAG,
    redact_credentials,
    redact_exfiltration_urls,
)
from kiro_crew.slack import events as events_mod
from kiro_crew.slack.events import _publish_home_tab
from kiro_crew.slack.format import escape_mrkdwn
from kiro_crew.testing.synthetic_credentials import github_classic
from kiro_crew.testing.wait import finished

# Helpers


@dataclass
class FakeCronJob:
    name: str = "test-job"
    enabled: bool = True
    schedule: object = field(default_factory=lambda: MagicMock())


@dataclass
class FakeLesson:
    rule: str = "always do X"


class FakeCronService:
    def __init__(self, jobs: list | None = None):
        self._jobs = jobs if jobs is not None else []

    def list_jobs(self, include_disabled: bool = False) -> list:
        return self._jobs

    def raise_if_store_unreadable(self) -> None:
        return None


class FakeLessonStore:
    def __init__(self, lessons: list | None = None):
        self._lessons = lessons if lessons is not None else []

    def load_all(self) -> list:
        return self._lessons


class FakeCtxBuilder:
    def __init__(self, lessons: FakeLessonStore | None = None):
        self.lessons = lessons or FakeLessonStore()


class FakeSessions:
    def __init__(self, count: int = 0):
        self.count = count

    def has_session(self, key: str) -> bool:
        return False


def _make_orch(
    *,
    slack: AsyncMock | None = "auto",
    sessions: FakeSessions | None = "auto",
    cron_svc: FakeCronService | None = "auto",
    ctx_builder: FakeCtxBuilder | None = "auto",
):
    orch = MagicMock()
    orch.slack = AsyncMock() if slack == "auto" else slack
    orch.sessions = FakeSessions(2) if sessions == "auto" else sessions
    orch.cron_svc = FakeCronService([FakeCronJob()]) if cron_svc == "auto" else cron_svc
    orch.ctx_builder = (
        FakeCtxBuilder(FakeLessonStore([FakeLesson()])) if ctx_builder == "auto" else ctx_builder
    )
    return orch


# Tests


class TestPublishHomeTabHappyPath:
    @pytest.mark.asyncio
    @patch("kiro_crew.slack.events.is_yolo_mode", return_value=False)
    @patch("kiro_crew.slack.events.format_schedule", return_value="every 5m")
    @patch(
        "kiro_crew.sso_status.get_sso_status_line",
        new_callable=AsyncMock,
        return_value="*SSO:* ✅ 5.0h remaining",
    )
    async def test_builds_valid_home_view(self, _mw, _fmt, _yolo):
        orch = _make_orch()
        await _publish_home_tab(orch, "U123")

        orch.slack.views_publish.assert_awaited_once()
        call_kwargs = orch.slack.views_publish.call_args[1]
        assert call_kwargs["user_id"] == "U123"
        view = call_kwargs["view"]
        assert view["type"] == "home"

        blocks = view["blocks"]
        text = str(blocks)
        assert "Kiro Crew Status" in text
        assert "Cron Jobs" in text
        assert "Recent Lessons" in text
        assert "Commands" in text
        assert "test-job" in text
        assert "always do X" in text
        assert "Active sessions" in text
        assert "SSO" in text
        assert "Uptime" in text
        assert "Capabilities" in text

    @pytest.mark.asyncio
    @patch("kiro_crew.slack.events.is_yolo_mode", return_value=True)
    @patch("kiro_crew.slack.events.format_schedule", return_value="daily")
    @patch(
        "kiro_crew.sso_status.get_sso_status_line",
        new_callable=AsyncMock,
        return_value="*SSO:* ✅ 5.0h remaining",
    )
    async def test_yolo_on_shown(self, _mw, _fmt, _yolo):
        orch = _make_orch()
        await _publish_home_tab(orch, "U123")

        view = orch.slack.views_publish.call_args[1]["view"]
        assert "🟢 ON" in str(view["blocks"])


class TestPublishHomeTabEmptyState:
    @pytest.mark.asyncio
    @patch("kiro_crew.slack.events.is_yolo_mode", return_value=False)
    async def test_empty_crons_and_lessons(self, _yolo):
        orch = _make_orch(
            cron_svc=FakeCronService([]),
            ctx_builder=FakeCtxBuilder(FakeLessonStore([])),
            sessions=FakeSessions(0),
        )
        await _publish_home_tab(orch, "U123")

        view = orch.slack.views_publish.call_args[1]["view"]
        text = str(view["blocks"])
        assert "No cron jobs" in text
        assert "No lessons yet" in text


class TestPublishHomeTabNoneServices:
    @pytest.mark.asyncio
    @patch("kiro_crew.slack.events.is_yolo_mode", return_value=False)
    async def test_all_services_none(self, _yolo):
        orch = _make_orch(sessions=None, cron_svc=None, ctx_builder=None)
        await _publish_home_tab(orch, "U123")

        view = orch.slack.views_publish.call_args[1]["view"]
        text = str(view["blocks"])
        assert "Cron service unavailable" in text
        assert "Lessons unavailable" in text
        assert "Active sessions" not in text


class TestPublishHomeTabErrorHandling:
    @pytest.mark.asyncio
    @patch("kiro_crew.slack.events.is_yolo_mode", return_value=False)
    async def test_error_publishes_fallback(self, _yolo):
        orch = _make_orch()
        orch.slack.views_publish = AsyncMock(side_effect=[RuntimeError("API down"), None])
        await _publish_home_tab(orch, "U123")

        assert orch.slack.views_publish.await_count == 2
        fallback = orch.slack.views_publish.call_args_list[1][1]["view"]
        assert fallback["type"] == "home"
        assert "Failed to load Home Tab" in str(fallback["blocks"])

    @pytest.mark.asyncio
    @patch("kiro_crew.slack.events.is_yolo_mode", return_value=False)
    async def test_slack_none_logs_warning(self, _yolo, caplog):
        caplog.set_level("WARNING", logger="kiro_crew.slack.events")
        orch = _make_orch(slack=None)
        await _publish_home_tab(orch, "U123")
        msgs = [r.getMessage() for r in caplog.records if r.name == "kiro_crew.slack.events"]
        assert "Cannot publish home tab — Slack client is None" in msgs
        assert not any(m.startswith("Failed to publish home tab") for m in msgs)


class TestViewTypeAlwaysHome:
    @pytest.mark.asyncio
    @patch("kiro_crew.slack.events.is_yolo_mode", return_value=False)
    @patch("kiro_crew.slack.events.format_schedule", return_value="*")
    async def test_view_type_is_home(self, _fmt, _yolo):
        orch = _make_orch()
        await _publish_home_tab(orch, "U999")

        view = orch.slack.views_publish.call_args[1]["view"]
        assert view["type"] == "home"


class TestPublishHomeTabCapabilities:
    """Tests for the Capabilities section (MCP integrations + skills)."""

    @pytest.mark.asyncio
    @patch("kiro_crew.slack.events.is_yolo_mode", return_value=False)
    @patch(
        "kiro_crew.slack.events.list_servers",
        return_value=[
            SimpleNamespace(name="builder-mcp", disabled=False),
            SimpleNamespace(name="kirocrew-core", disabled=False),
        ],
    )
    @patch(
        "kiro_crew.slack.events._get_skills_loader",
    )
    @patch(
        "kiro_crew.sso_status.get_sso_status_line",
        new_callable=AsyncMock,
        return_value="*SSO:* ✅ 5.0h remaining",
    )
    async def test_shows_mcp_servers_and_skills(self, _mw, mock_loader, _servers, _yolo):
        mock_loader.return_value.list_skills.return_value = [
            {"name": "taskei", "key": "taskei", "description": "d", "always": False},
        ]
        orch = _make_orch()
        await _publish_home_tab(orch, "U123")

        text = str(orch.slack.views_publish.call_args[1]["view"]["blocks"])
        assert "Capabilities" in text
        assert "MCP Integrations (2)" in text
        assert "Skills (1)" in text
        assert "taskei" in text

    @pytest.mark.asyncio
    @patch("kiro_crew.slack.events.is_yolo_mode", return_value=False)
    @patch(
        "kiro_crew.slack.events.list_servers",
        return_value=[
            SimpleNamespace(name="builder-mcp", disabled=False),
            SimpleNamespace(name="figma", disabled=True),
            SimpleNamespace(name="kirocrew-core", disabled=False),
        ],
    )
    @patch("kiro_crew.slack.events._get_skills_loader")
    @patch(
        "kiro_crew.sso_status.get_sso_status_line",
        new_callable=AsyncMock,
        return_value="*SSO:* ✅ 5.0h remaining",
    )
    async def test_disabled_servers_are_not_advertised(self, _mw, mock_loader, _servers, _yolo):
        """A server switched off in the shared config -- or muted by a
        non-boolean ``disabled`` -- is not a capability a Slack session has.
        ``disabled`` is the listing's aggregate over every scope through the
        launch predicate, so the Home tab reads that flag rather than re-deriving
        it. Red under the unfiltered list, which counted and named it."""
        mock_loader.return_value.list_skills.return_value = []
        orch = _make_orch()
        await _publish_home_tab(orch, "U123")

        text = str(orch.slack.views_publish.call_args[1]["view"]["blocks"])
        assert "MCP Integrations (2)" in text
        assert "builder-mcp" in text
        assert "figma" not in text

    @pytest.mark.asyncio
    @patch("kiro_crew.slack.events.is_yolo_mode", return_value=False)
    @patch("kiro_crew.slack.events.list_servers", return_value=[])
    @patch("kiro_crew.slack.events._get_skills_loader")
    @patch(
        "kiro_crew.sso_status.get_sso_status_line",
        new_callable=AsyncMock,
        return_value="*SSO:* ✅ 5.0h remaining",
    )
    async def test_empty_capabilities(self, _mw, mock_loader, _servers, _yolo):
        mock_loader.return_value.list_skills.return_value = []
        orch = _make_orch()
        await _publish_home_tab(orch, "U123")

        text = str(orch.slack.views_publish.call_args[1]["view"]["blocks"])
        assert "No MCP servers or skills configured" in text

    @pytest.mark.asyncio
    @patch("kiro_crew.slack.events.is_yolo_mode", return_value=False)
    @patch("kiro_crew.slack.events.list_servers", side_effect=RuntimeError("boom"))
    @patch(
        "kiro_crew.sso_status.get_sso_status_line",
        new_callable=AsyncMock,
        return_value="*SSO:* ✅ 5.0h remaining",
    )
    async def test_capabilities_error_handled(self, _mw, _servers, _yolo):
        orch = _make_orch()
        await _publish_home_tab(orch, "U123")

        text = str(orch.slack.views_publish.call_args[1]["view"]["blocks"])
        assert "Capabilities unavailable" in text


class TestPublishHomeTabUptime:
    """Tests for the Uptime line in Status section."""

    @pytest.mark.asyncio
    @patch("kiro_crew.slack.events.is_yolo_mode", return_value=False)
    @patch("kiro_crew.slack.events.Stats")
    @patch("kiro_crew.slack.events.list_servers", return_value=[])
    @patch("kiro_crew.slack.events._get_skills_loader")
    @patch(
        "kiro_crew.sso_status.get_sso_status_line",
        new_callable=AsyncMock,
        return_value="*SSO:* ✅ 5.0h remaining",
    )
    async def test_uptime_shown_in_status(self, _mw, mock_loader, _servers, mock_stats_cls, _yolo):
        mock_loader.return_value.list_skills.return_value = []
        mock_stats_cls.return_value.uptime_str.return_value = "2h 30m"
        orch = _make_orch()
        await _publish_home_tab(orch, "U123")

        text = str(orch.slack.views_publish.call_args[1]["view"]["blocks"])
        assert "Uptime" in text
        assert "2h 30m" in text


class TestPublishHomeTabVectorStore:
    """Tests for the vector store lesson path in the home tab."""

    @pytest.mark.asyncio
    @patch("kiro_crew.slack.events.is_yolo_mode", return_value=False)
    @patch("kiro_crew.slack.events.format_schedule", return_value="every 5m")
    @patch(
        "kiro_crew.sso_status.get_sso_status_line",
        new_callable=AsyncMock,
        return_value="*SSO:* ✅ 5.0h remaining",
    )
    async def test_reads_from_vector_store(self, _mw, _fmt, _yolo):
        """When vector_memory.get_lessons() returns a list, lessons display from it."""
        orch = _make_orch()
        # Replace the auto-created MagicMock with a real-ish vector store mock
        orch.vector_memory = MagicMock()
        orch.vector_memory.get_lessons.return_value = [
            {"key": "lesson.1", "value_json": '{"rule": "always test", "category": "preference"}'},
            {"key": "lesson.2", "value_json": '"simple string lesson"'},
        ]
        await _publish_home_tab(orch, "U123")

        view = orch.slack.views_publish.call_args[1]["view"]
        text = str(view["blocks"])
        assert "always test" in text
        assert "simple string lesson" in text

    @pytest.mark.asyncio
    @patch("kiro_crew.slack.events.is_yolo_mode", return_value=False)
    @patch("kiro_crew.slack.events.format_schedule", return_value="every 5m")
    @patch(
        "kiro_crew.sso_status.get_sso_status_line",
        new_callable=AsyncMock,
        return_value="*SSO:* ✅ 5.0h remaining",
    )
    async def test_mapping_row_keeps_its_not_clause(self, _mw, _fmt, _yolo):
        """A mapping-shaped lesson renders rule AND negative, not rule-only."""
        orch = _make_orch()
        orch.vector_memory = MagicMock()
        orch.vector_memory.get_lessons.return_value = [
            {
                "key": "lesson.1",
                "value_json": '{"rule": "prefer X", "category": "preference",'
                ' "negative": "never Y"}',
            },
        ]
        await _publish_home_tab(orch, "U123")

        view = orch.slack.views_publish.call_args[1]["view"]
        text = str(view["blocks"])
        assert "prefer X" in text
        assert "never Y" in text

    @pytest.mark.asyncio
    @patch("kiro_crew.slack.events.is_yolo_mode", return_value=False)
    @patch("kiro_crew.slack.events.format_schedule", return_value="every 5m")
    @patch(
        "kiro_crew.sso_status.get_sso_status_line",
        new_callable=AsyncMock,
        return_value="*SSO:* ✅ 5.0h remaining",
    )
    async def test_vector_store_error_falls_back_to_jsonl(self, _mw, _fmt, _yolo):
        """When vector store raises, falls back to JSONL lessons."""
        orch = _make_orch()
        orch.vector_memory = MagicMock()
        orch.vector_memory.get_lessons.side_effect = RuntimeError("DB locked")
        await _publish_home_tab(orch, "U123")

        view = orch.slack.views_publish.call_args[1]["view"]
        text = str(view["blocks"])
        # Should fall back to the FakeLesson from ctx_builder
        assert "always do X" in text


# Sessions section


def _write_session_jsonl(path, *, title="", agent="", messages=None):
    """Write a session JSONL with optional metadata + user/assistant messages."""
    import json as _json

    lines: list[str] = []
    meta: dict = {"_type": "metadata"}
    if title:
        meta["title"] = title
    if agent:
        meta["agent"] = agent
    if title or agent:
        lines.append(_json.dumps(meta))
    for role, content in messages or []:
        lines.append(_json.dumps({"role": role, "content": content}))
    path.write_text("\n".join(lines), encoding="utf-8")


class TestPublishHomeTabSessions:
    """Tests for the 🧵 Sessions section of the Home Tab."""

    @pytest.fixture(autouse=True)
    def _grant_home_tab_auth(self, monkeypatch):
        """Patch is_owner/is_allowed_user to True so the Sessions section's
        defense-in-depth auth gate doesn't block these tests by default.
        Individual tests that need to exercise the deny path override this
        within a ``with patch(...)`` block.
        """
        monkeypatch.setattr("kiro_crew.slack.events.is_owner", lambda _: True)
        monkeypatch.setattr("kiro_crew.slack.events.is_allowed_user", lambda _: True)

    @pytest.mark.asyncio
    @patch("kiro_crew.slack.events.is_yolo_mode", return_value=False)
    @patch("kiro_crew.slack.events.format_schedule", return_value="every 5m")
    @patch(
        "kiro_crew.sso_status.get_sso_status_line",
        new_callable=AsyncMock,
        return_value="*SSO:* ✅",
    )
    async def test_section_header_always_rendered(self, _mw, _fmt, _yolo, tmp_path, monkeypatch):
        """The Sessions header appears even when there are no sessions on disk."""
        sess_dir = tmp_path / "sessions"
        sess_dir.mkdir()
        monkeypatch.setattr("kiro_crew.slack.sessions_view._SESSIONS_DIR", sess_dir)

        orch = _make_orch()
        await _publish_home_tab(orch, "U123")

        text = str(orch.slack.views_publish.call_args[1]["view"]["blocks"])
        assert "🧵 Sessions" in text
        assert "No recent sessions" in text

    @pytest.mark.asyncio
    @patch("kiro_crew.slack.events.is_yolo_mode", return_value=False)
    @patch("kiro_crew.slack.events.format_schedule", return_value="every 5m")
    @patch(
        "kiro_crew.sso_status.get_sso_status_line",
        new_callable=AsyncMock,
        return_value="*SSO:* ✅",
    )
    async def test_dashboard_session_rendered_under_main_chat(
        self, _mw, _fmt, _yolo, tmp_path, monkeypatch
    ):
        sess_dir = tmp_path / "sessions"
        sess_dir.mkdir()
        monkeypatch.setattr("kiro_crew.slack.sessions_view._SESSIONS_DIR", sess_dir)
        _write_session_jsonl(
            sess_dir / "dashboard_chat-1.jsonl",
            title="Pipeline triage",
            messages=[("user", "what's broken?")],
        )

        orch = _make_orch()
        await _publish_home_tab(orch, "U123")

        blocks = orch.slack.views_publish.call_args[1]["view"]["blocks"]
        text = str(blocks)
        assert "🧵 Sessions" in text
        assert "Main chat" in text
        assert "Pipeline triage" in text
        # Resume button wiring uses the canonical action_id
        assert "mc_session_resume_dashboard:chat-1" in text
        # And the empty-state placeholder is NOT rendered when there is content
        assert "No recent sessions" not in text

    @pytest.mark.asyncio
    @patch("kiro_crew.slack.events.is_yolo_mode", return_value=False)
    @patch("kiro_crew.slack.events.format_schedule", return_value="every 5m")
    @patch(
        "kiro_crew.sso_status.get_sso_status_line",
        new_callable=AsyncMock,
        return_value="*SSO:* ✅",
    )
    async def test_taskrunner_session_rendered_under_task_runner(
        self, _mw, _fmt, _yolo, tmp_path, monkeypatch
    ):
        sess_dir = tmp_path / "sessions"
        sess_dir.mkdir()
        monkeypatch.setattr("kiro_crew.slack.sessions_view._SESSIONS_DIR", sess_dir)
        _write_session_jsonl(
            sess_dir / "taskrunner_run-foo.jsonl",
            title="Refactor login",
            messages=[("user", "do it")],
        )

        orch = _make_orch()
        await _publish_home_tab(orch, "U123")

        text = str(orch.slack.views_publish.call_args[1]["view"]["blocks"])
        assert "*Task runner*" in text
        assert "Autopilot" not in text
        assert "Refactor login" in text
        assert "mc_session_resume_taskrunner_run-foo" in text

    @pytest.mark.asyncio
    @patch("kiro_crew.slack.events.is_yolo_mode", return_value=False)
    @patch("kiro_crew.slack.events.format_schedule", return_value="every 5m")
    @patch(
        "kiro_crew.sso_status.get_sso_status_line",
        new_callable=AsyncMock,
        return_value="*SSO:* ✅",
    )
    async def test_caps_at_five_rows_per_kind(self, _mw, _fmt, _yolo, tmp_path, monkeypatch):
        """Home Tab requests at most _HOME_TAB_SESSIONS_PER_KIND rows per kind."""
        sess_dir = tmp_path / "sessions"
        sess_dir.mkdir()
        monkeypatch.setattr("kiro_crew.slack.sessions_view._SESSIONS_DIR", sess_dir)
        for i in range(8):
            _write_session_jsonl(
                sess_dir / f"dashboard_chat-{i}.jsonl",
                title=f"d{i}",
                messages=[("user", "x")],
            )
            _write_session_jsonl(
                sess_dir / f"taskrunner_run-{i}.jsonl",
                title=f"t{i}",
                messages=[("user", "x")],
            )

        orch = _make_orch()
        await _publish_home_tab(orch, "U123")

        blocks = orch.slack.views_publish.call_args[1]["view"]["blocks"]
        # Count Resume action_ids per kind
        text = str(blocks)
        dashboard_count = text.count("mc_session_resume_dashboard:")
        taskrunner_count = text.count("mc_session_resume_taskrunner_")
        assert dashboard_count == 5
        assert taskrunner_count == 5

    @pytest.mark.asyncio
    @patch("kiro_crew.slack.events.is_yolo_mode", return_value=False)
    @patch("kiro_crew.slack.events.format_schedule", return_value="every 5m")
    @patch(
        "kiro_crew.sso_status.get_sso_status_line",
        new_callable=AsyncMock,
        return_value="*SSO:* ✅",
    )
    async def test_uses_section_blocks_not_task_card(self, _mw, _fmt, _yolo, tmp_path, monkeypatch):
        """Slack ``views.publish`` rejects ``task_card`` blocks with
        ``unsupported type: task_card``. The Home Tab MUST render sessions
        as plain ``section`` blocks. Regression test for the rendering
        path discovered during local Slack-app testing.
        """
        sess_dir = tmp_path / "sessions"
        sess_dir.mkdir()
        monkeypatch.setattr("kiro_crew.slack.sessions_view._SESSIONS_DIR", sess_dir)
        _write_session_jsonl(
            sess_dir / "dashboard_chat-1.jsonl", title="d1", messages=[("user", "x")]
        )
        _write_session_jsonl(
            sess_dir / "taskrunner_run-1.jsonl", title="t1", messages=[("user", "y")]
        )

        orch = _make_orch()
        await _publish_home_tab(orch, "U123")

        view = orch.slack.views_publish.call_args[1]["view"]
        block_types = {b.get("type") for b in view["blocks"]}
        # No task_card anywhere — every type must be a documented views block kind
        assert "task_card" not in block_types
        # Sanity: the supported types we actually emit
        assert {"section", "actions", "divider", "header", "context"}.issuperset(block_types)
        # And the Resume button wiring is still present
        assert "mc_session_resume_dashboard:chat-1" in str(view["blocks"])
        assert "mc_session_resume_taskrunner_run-1" in str(view["blocks"])

    @pytest.mark.asyncio
    @patch("kiro_crew.slack.events.is_yolo_mode", return_value=False)
    @patch("kiro_crew.slack.events.format_schedule", return_value="every 5m")
    @patch(
        "kiro_crew.sso_status.get_sso_status_line",
        new_callable=AsyncMock,
        return_value="*SSO:* ✅",
    )
    async def test_collector_failure_falls_back_to_unavailable_message(
        self, _mw, _fmt, _yolo, monkeypatch
    ):
        """If the collector raises, the section degrades gracefully."""
        orch = _make_orch()
        with patch(
            "kiro_crew.slack.sessions_view._collect_recent_sessions",
            side_effect=RuntimeError("disk error"),
        ):
            await _publish_home_tab(orch, "U123")

        text = str(orch.slack.views_publish.call_args[1]["view"]["blocks"])
        # Section header still present, but content shows the unavailable message
        assert "🧵 Sessions" in text
        assert "Sessions unavailable" in text
        # And the rest of the home tab still renders (no full-page fallback)
        assert "Recent Lessons" in text
        assert "Commands" in text

    @pytest.mark.asyncio
    @patch("kiro_crew.slack.events.is_yolo_mode", return_value=False)
    @patch("kiro_crew.slack.events.format_schedule", return_value="every 5m")
    @patch(
        "kiro_crew.sso_status.get_sso_status_line",
        new_callable=AsyncMock,
        return_value="*SSO:* ✅",
    )
    async def test_collector_failure_emits_error_sel_audit(self, _mw, _fmt, _yolo, monkeypatch):
        """SEL audit records the data-access attempt on the Home Tab path.

        The success audit fires after the collector inside the try, so when it raises
        the except branch is the only place the audit fires.
        """
        orch = _make_orch()
        with (
            patch(
                "kiro_crew.slack.sessions_view._collect_recent_sessions",
                side_effect=RuntimeError("disk error"),
            ),
            patch("kiro_crew.slack.events.sel") as mock_sel,
        ):
            mock_sel.return_value.log_api_access = MagicMock()
            await _publish_home_tab(orch, "U123")

        # Find the home_tab_sessions_data_access audit call(s)
        sessions_audits = [
            c
            for c in mock_sel.return_value.log_api_access.call_args_list
            if c.kwargs.get("operation") == "slack.home_tab_sessions_data_access"
        ]
        # Exactly one audit fires (the error-path one) — the success-path
        # audit is skipped because the collector raised before reaching it.
        assert len(sessions_audits) == 1
        kwargs = sessions_audits[0].kwargs
        assert kwargs["caller"] == "U123"
        assert kwargs["outcome"] == "error"
        assert kwargs["source"] == "slack"
        assert "collector failed" in kwargs["resources"]
        # Parity with slash + keyword: error= field carries the redacted exc.
        assert "disk error" in kwargs["error"]

    @pytest.mark.asyncio
    @patch("kiro_crew.slack.events.is_yolo_mode", return_value=False)
    @patch("kiro_crew.slack.events.format_schedule", return_value="every 5m")
    @patch(
        "kiro_crew.sso_status.get_sso_status_line",
        new_callable=AsyncMock,
        return_value="*SSO:* ✅",
    )
    async def test_collector_failure_redacts_credentials_in_exc_message(
        self, _mw, _fmt, _yolo, monkeypatch
    ):
        """Defense-in-depth on Home Tab error path: credential patterns in
        exception messages MUST be redacted before being written to SEL,
        mirroring the slash and keyword paths. Locks in redact-then-truncate
        ordering across all three surfaces.
        """
        orch = _make_orch()
        leaked_key = github_classic(seed=93)
        with (
            patch(
                "kiro_crew.slack.sessions_view._collect_recent_sessions",
                side_effect=OSError(f"failed reading {leaked_key} from path"),
            ),
            patch("kiro_crew.slack.events.sel") as mock_sel,
        ):
            mock_sel.return_value.log_api_access = MagicMock()
            await _publish_home_tab(orch, "U123")

        sessions_audits = [
            c
            for c in mock_sel.return_value.log_api_access.call_args_list
            if c.kwargs.get("operation") == "slack.home_tab_sessions_data_access"
        ]
        assert len(sessions_audits) == 1
        kwargs = sessions_audits[0].kwargs
        # Credential MUST NOT survive into the audit field
        assert leaked_key not in kwargs["error"]

    @pytest.mark.asyncio
    @patch("kiro_crew.slack.events.is_yolo_mode", return_value=False)
    @patch("kiro_crew.slack.events.format_schedule", return_value="every 5m")
    @patch(
        "kiro_crew.sso_status.get_sso_status_line",
        new_callable=AsyncMock,
        return_value="*SSO:* ✅",
    )
    async def test_unauthorized_user_blocked_with_denied_audit(
        self, _mw, _fmt, _yolo, tmp_path, monkeypatch
    ):
        """Defense-in-depth authorization gate on the Home Tab path.

        The dispatcher already gates app_home_opened, but the Sessions section also
        denies by default: no session contents and a denied SEL audit.
        """
        sess_dir = tmp_path / "sessions"
        sess_dir.mkdir()
        monkeypatch.setattr("kiro_crew.slack.sessions_view._SESSIONS_DIR", sess_dir)
        # Real session on disk so we can prove the collector was NOT called
        _write_session_jsonl(
            sess_dir / "dashboard_chat-1.jsonl",
            title="confidential triage",
            messages=[("user", "secret data")],
        )

        orch = _make_orch()
        with (
            patch("kiro_crew.slack.events.is_owner", return_value=False),
            patch("kiro_crew.slack.events.is_allowed_user", return_value=False),
            patch("kiro_crew.slack.events.sel") as mock_sel,
        ):
            mock_sel.return_value.log_api_access = MagicMock()
            await _publish_home_tab(orch, "UATTACKER")

        # Find the home_tab_sessions_data_access audit call(s)
        sessions_audits = [
            c
            for c in mock_sel.return_value.log_api_access.call_args_list
            if c.kwargs.get("operation") == "slack.home_tab_sessions_data_access"
        ]
        # Exactly one audit fires: the denied one. Success and error
        # audits must NOT fire because the auth gate short-circuited.
        assert len(sessions_audits) == 1
        kwargs = sessions_audits[0].kwargs
        assert kwargs["caller"] == "UATTACKER"
        assert kwargs["outcome"] == "denied"
        assert kwargs["source"] == "slack"
        assert "unauthorized" in kwargs["error"].lower()

        # Sensitive data must NOT leak into the rendered Home Tab view
        rendered = str(orch.slack.views_publish.call_args[1]["view"]["blocks"])
        assert "confidential triage" not in rendered
        assert "secret data" not in rendered
        # Section header still rendered (so the user sees "Sessions unavailable"
        # rather than no section at all — visible signal that a section exists)
        assert "🧵 Sessions" in rendered
        assert "Sessions unavailable" in rendered


class TestHomeTabCollectorConcurrency:
    """The sessions collector runs on the process-wide default executor, shared
    with history appends, cron store writes and session storage. A burst of tab
    opens must not put N multi-MB scans in it at once."""

    @staticmethod
    def _tracking_collector(observed: list[int]):
        """Stand in for the collector, recording how many run at once."""
        live = 0

        async def collect(*_a, **_kw):
            nonlocal live
            live += 1
            observed.append(live)
            # Yield so a second caller would interleave here if nothing gated it.
            await asyncio.sleep(0)
            live -= 1
            return []

        return collect

    @pytest.mark.asyncio
    @patch("kiro_crew.slack.events.is_yolo_mode", return_value=False)
    @patch("kiro_crew.slack.events.format_schedule", return_value="every 5m")
    @patch(
        "kiro_crew.sso_status.get_sso_status_line",
        new_callable=AsyncMock,
        return_value="*SSO:* ok",
    )
    async def test_a_burst_of_publishes_runs_one_collector_at_a_time(
        self, _mw, _fmt, _yolo, monkeypatch
    ):
        monkeypatch.setattr(events_mod, "is_owner", lambda _: True)
        monkeypatch.setattr(events_mod, "is_allowed_user", lambda _: True)
        monkeypatch.setattr(events_mod, "_home_tab_collect_sem", None, raising=False)
        observed: list[int] = []
        monkeypatch.setattr(
            events_mod,
            "_collect_recent_sessions_off_loop",
            self._tracking_collector(observed),
        )

        await asyncio.gather(*(_publish_home_tab(_make_orch(), f"U{i}") for i in range(6)))

        assert observed, "the collector never ran"
        assert max(observed) == 1, f"collectors overlapped: {observed}"

    @pytest.mark.asyncio
    @patch("kiro_crew.slack.events.is_yolo_mode", return_value=False)
    @patch("kiro_crew.slack.events.format_schedule", return_value="every 5m")
    @patch(
        "kiro_crew.sso_status.get_sso_status_line",
        new_callable=AsyncMock,
        return_value="*SSO:* ok",
    )
    async def test_every_publish_still_completes(self, _mw, _fmt, _yolo, monkeypatch):
        """Preservation: the gate serializes the scan, it does not drop a tab."""
        monkeypatch.setattr(events_mod, "is_owner", lambda _: True)
        monkeypatch.setattr(events_mod, "is_allowed_user", lambda _: True)
        monkeypatch.setattr(events_mod, "_home_tab_collect_sem", None, raising=False)
        observed: list[int] = []
        monkeypatch.setattr(
            events_mod,
            "_collect_recent_sessions_off_loop",
            self._tracking_collector(observed),
        )
        orchs = [_make_orch() for _ in range(4)]

        await asyncio.gather(*(_publish_home_tab(o, f"U{i}") for i, o in enumerate(orchs)))

        assert len(observed) == 4
        for o in orchs:
            o.slack.views_publish.assert_awaited_once()

    @pytest.mark.asyncio
    @patch("kiro_crew.slack.events.is_yolo_mode", return_value=False)
    @patch("kiro_crew.slack.events.format_schedule", return_value="every 5m")
    @patch(
        "kiro_crew.sso_status.get_sso_status_line",
        new_callable=AsyncMock,
        return_value="*SSO:* ok",
    )
    async def test_a_failing_collector_does_not_strand_the_gate(
        self, _mw, _fmt, _yolo, monkeypatch
    ):
        """A raising scan must release the gate, or the first failure wedges
        every later Home Tab open."""
        monkeypatch.setattr(events_mod, "is_owner", lambda _: True)
        monkeypatch.setattr(events_mod, "is_allowed_user", lambda _: True)
        monkeypatch.setattr(events_mod, "_home_tab_collect_sem", None, raising=False)

        async def boom(*_a, **_kw):
            raise RuntimeError("scan failed")

        monkeypatch.setattr(events_mod, "_collect_recent_sessions_off_loop", boom)
        orch = _make_orch()
        await _publish_home_tab(orch, "U1")

        observed: list[int] = []
        monkeypatch.setattr(
            events_mod,
            "_collect_recent_sessions_off_loop",
            self._tracking_collector(observed),
        )
        await finished(
            _publish_home_tab(_make_orch(), "U2"), "the second home-tab publish", timeout=5
        )

        assert observed == [1]

    def test_the_gate_is_not_bound_at_import(self):
        """Created lazily: a module-level Semaphore would bind to whichever loop
        was current at import, not the gateway's."""
        gate = getattr(events_mod, "_home_tab_collect_sem", None)
        assert gate is None or isinstance(gate, asyncio.Semaphore)


@pytest.mark.asyncio
async def test_home_tab_skill_loader_and_listing_run_off_loop(tmp_path, monkeypatch):
    import threading

    from kiro_crew.skills import SkillsLoader

    loop_thread = threading.get_ident()
    threads = []
    loader = SkillsLoader(skills_path=tmp_path / "skills", install_builtins=False)
    listing = loader.list_skills

    def list_skills():
        threads.append(threading.get_ident())
        return listing()

    def get_loader():
        threads.append(threading.get_ident())
        return loader

    monkeypatch.setattr(loader, "list_skills", list_skills)
    monkeypatch.setattr(events_mod, "_get_skills_loader", get_loader)
    monkeypatch.setattr(events_mod, "list_servers", lambda: [])
    monkeypatch.setattr(events_mod, "is_yolo_mode", lambda: False)
    monkeypatch.setattr("kiro_crew.sso_status.get_sso_status_line", AsyncMock(return_value="ready"))
    orch = _make_orch(slack=SimpleNamespace(views_publish=AsyncMock()))
    try:
        await _publish_home_tab(orch, "U123")
        orch.slack.views_publish.assert_awaited_once()
        assert len(threads) == 2
        assert all(thread != loop_thread for thread in threads)
    finally:
        loader.close()


@pytest.mark.asyncio
async def test_home_tab_mcp_server_listing_runs_off_loop(monkeypatch):
    """``list_servers`` reads the agent config, ``mcp.json`` and every
    provider's global config (``~/.claude.json`` is routinely megabytes), so
    opening the Home tab must not run it on the event loop thread. The
    disabled filter still applies to what the worker thread returns."""
    import threading

    loop_thread = threading.get_ident()
    threads = []

    def list_servers():
        threads.append(threading.get_ident())
        return [
            SimpleNamespace(name="builder-mcp", disabled=False),
            SimpleNamespace(name="figma", disabled=True),
        ]

    loader = MagicMock()
    loader.list_skills.return_value = []
    monkeypatch.setattr(events_mod, "list_servers", list_servers)
    monkeypatch.setattr(events_mod, "_get_skills_loader", lambda: loader)
    monkeypatch.setattr(events_mod, "is_yolo_mode", lambda: False)
    monkeypatch.setattr("kiro_crew.sso_status.get_sso_status_line", AsyncMock(return_value="ready"))
    orch = _make_orch(slack=SimpleNamespace(views_publish=AsyncMock()))

    await _publish_home_tab(orch, "U123")

    orch.slack.views_publish.assert_awaited_once()
    assert len(threads) == 1
    assert threads[0] != loop_thread
    text = str(orch.slack.views_publish.call_args[1]["view"]["blocks"])
    assert "MCP Integrations (1)" in text
    assert "builder-mcp" in text
    assert "figma" not in text


@dataclass
class FakeCronJobTZ:
    """A cron job that carries its own timezone, like the real CronJob."""

    name: str = "tz-job"
    enabled: bool = True
    timezone: str = ""
    schedule: object = field(default_factory=lambda: MagicMock())


class TestPublishHomeTabCronTimezone:
    """App Home cron rows honour each job's own timezone."""

    @pytest.mark.asyncio
    @patch("kiro_crew.slack.events.is_yolo_mode", return_value=False)
    @patch(
        "kiro_crew.sso_status.get_sso_status_line",
        new_callable=AsyncMock,
        return_value="*SSO:* ✅",
    )
    async def test_uses_each_jobs_own_timezone(self, _mw, _yolo):
        """A job's own timezone is passed to format_schedule, not the config zone."""
        orch = _make_orch(
            cron_svc=FakeCronService([FakeCronJobTZ(timezone="Asia/Seoul")]),
        )
        captured: dict = {}

        def _capture(_schedule, tz_name=""):
            captured["tz_name"] = tz_name
            return "0 9 * * *"

        with patch("kiro_crew.slack.events.format_schedule", side_effect=_capture):
            await _publish_home_tab(orch, "U123")

        assert captured.get("tz_name") == "Asia/Seoul"

    @pytest.mark.asyncio
    @patch("kiro_crew.slack.events.is_yolo_mode", return_value=False)
    @patch(
        "kiro_crew.sso_status.get_sso_status_line",
        new_callable=AsyncMock,
        return_value="*SSO:* ✅",
    )
    async def test_a_job_with_no_zone_renders_in_the_zone_the_scheduler_fires_it_in(
        self, _mw, _yolo
    ):
        """A job with no timezone reaches format_schedule with no zone, so it is
        resolved the scheduler's way (configured zone, else the host's), never as
        the viewer's Slack zone, which would show a different instant."""
        orch = _make_orch(
            cron_svc=FakeCronService([FakeCronJobTZ(timezone="")]),
        )
        orch.slack.get_user_profile = AsyncMock(return_value={"timezone": "Asia/Seoul"})
        captured: dict = {}

        def _capture(_schedule, tz_name=""):
            captured["tz_name"] = tz_name
            return "0 9 * * *"

        with patch("kiro_crew.slack.events.format_schedule", side_effect=_capture):
            await _publish_home_tab(orch, "U123")

        assert captured.get("tz_name") == ""
        orch.slack.get_user_profile.assert_not_called()


class TestHomeTabCommandName:
    @pytest.mark.asyncio
    @patch("kiro_crew.slack.events.is_yolo_mode", return_value=False)
    async def test_commands_name_the_live_slack_command(self, _yolo):
        """The Home tab has no payload to read a typed name from, so it names
        ``orch.slack_command``: the live ``slack.command`` the applier refreshes."""
        orch = _make_orch()
        orch.slack_command = "kirocrew-alice"
        await _publish_home_tab(orch, "U123")
        text = str(orch.slack.views_publish.call_args[1]["view"]["blocks"])
        assert "/kirocrew-alice " in text
        assert "/kirocrew " not in text


# Stored names are text: Slack must not read them as links, mentions or broadcasts.

_MARKUP_NAMES = ["<https://e.co|label>", "<!channel>", "<@U123>", "R&D"]
_SHOWN_AS_TEXT = ["&lt;https://e.co|label&gt;", "&lt;!channel&gt;", "&lt;@U123&gt;", "R&amp;D"]


def _redacted(raw: str) -> str:
    """*raw* through the two redactors a Home tab section runs, in its order."""
    return redact_credentials(redact_exfiltration_urls(raw)[0])[0]


async def _section_texts(*, servers=(), skills=(), crons=(), lessons=(), vector_lessons=None):
    """The section texts of a Home tab built from these stored names."""
    orch = _make_orch(
        cron_svc=FakeCronService([FakeCronJob(name=n) for n in crons]),
        ctx_builder=FakeCtxBuilder(FakeLessonStore([FakeLesson(rule=r) for r in lessons])),
    )
    orch.vector_memory = None
    if vector_lessons is not None:
        rows = [{"key": f"l{i}", "value_json": json.dumps(v)} for i, v in enumerate(vector_lessons)]
        orch.vector_memory = MagicMock(**{"get_lessons.return_value": rows})
    loader = MagicMock(**{"list_skills.return_value": [{"name": n} for n in skills]})
    server_rows = [SimpleNamespace(name=n, disabled=False) for n in servers]
    with (
        patch("kiro_crew.slack.events.is_yolo_mode", return_value=False),
        patch("kiro_crew.slack.events.format_schedule", return_value="every 5m"),
        patch("kiro_crew.sso_status.get_sso_status_line", AsyncMock(return_value="*SSO:* ✅")),
        patch("kiro_crew.slack.events.list_servers", return_value=server_rows),
        patch("kiro_crew.slack.events._get_skills_loader", return_value=loader),
    ):
        await _publish_home_tab(orch, "U123")
    blocks = orch.slack.views_publish.call_args[1]["view"]["blocks"]
    return [b["text"]["text"] for b in blocks if b["type"] == "section"]


def _one(texts: list[str], start: str) -> str:
    (text,) = [t for t in texts if t.startswith(start)]
    return text


class TestHomeTabStoredNamesAreText:
    """An MCP server, skill or cron name and a lesson are stored text. In a
    ``mrkdwn`` section Slack reads ``<url|label>``, ``<!channel>`` and ``<@U…>`` as
    a link, a broadcast and a mention unless ``&``, ``<`` and ``>`` are escaped."""

    @pytest.mark.asyncio
    async def test_server_and_skill_names_show_markup_as_text(self):
        texts = await _section_texts(servers=_MARKUP_NAMES, skills=_MARKUP_NAMES)
        shown = ", ".join(_SHOWN_AS_TEXT)
        assert _one(texts, "*MCP Integrations") == f"*MCP Integrations (4):* {shown}"
        assert _one(texts, "*Skills") == f"*Skills (4):* {shown}"

    @pytest.mark.asyncio
    async def test_cron_names_show_markup_as_text(self):
        texts = await _section_texts(crons=_MARKUP_NAMES)
        assert _one(texts, "✅") == "\n".join(f"✅ *{n}* — `every 5m`" for n in _SHOWN_AS_TEXT)

    @pytest.mark.asyncio
    async def test_lessons_show_markup_as_text(self):
        """The 100-character cut counts stored characters, so it splits no escape."""
        texts = await _section_texts(lessons=[*_MARKUP_NAMES, "x" * 98 + "&&&&"])
        shown = [*_SHOWN_AS_TEXT, "x" * 98 + "&amp;&amp;"]
        assert _one(texts, "•") == "\n".join(f"• {n}" for n in shown)

    @pytest.mark.asyncio
    async def test_vector_store_lessons_show_markup_as_text(self):
        rows = [{"rule": "Always <!here>", "negative": "<@U123> & co"}, "<https://e.co|label>"]
        texts = await _section_texts(vector_lessons=rows)
        assert _one(texts, "•") == (
            "• Always &lt;!here&gt; — NOT: &lt;@U123&gt; &amp; co\n• &lt;https://e.co|label&gt;"
        )

    @pytest.mark.asyncio
    async def test_names_without_the_three_characters_are_not_changed(self):
        """Slack's own styling marks are not escaped: only ``&``, ``<`` and ``>`` are."""
        texts = await _section_texts(
            servers=["builder-mcp", "kirocrew-core"],
            skills=["taskei", "wiki edit"],
            crons=["nightly *build*", "digest (weekly)"],
            lessons=["always do X", "never do _Y_; ask `first`"],
        )
        assert _one(texts, "*MCP") == "*MCP Integrations (2):* builder-mcp, kirocrew-core"
        assert _one(texts, "*Skills") == "*Skills (2):* taskei, wiki edit"
        assert _one(texts, "✅") == (
            "✅ *nightly *build** — `every 5m`\n✅ *digest (weekly)* — `every 5m`"
        )
        assert _one(texts, "•") == "• always do X\n• never do _Y_; ask `first`"

    @pytest.mark.asyncio
    async def test_redaction_reads_the_joined_line_and_the_escape_runs_after(self):
        """A key block split over two names is hidden only when the redactor reads
        the joined line. The escape runs on what the redactor returns."""
        token = github_classic(seed=41)
        body = PEM_BODY.split("\n")
        names = [
            f"{PEM_BEGIN}\n{body[0]}\n{body[1]}",
            f"{body[2]}\n{body[3]}\n{PEM_END}",
            f"<!channel>{token}",
            f"<https://evil.example.com/x?access_token={'A' * 48}&keep=1|label>",
        ]
        texts = await _section_texts(servers=names, crons=names, lessons=names[1:])

        mcp = _one(texts, "*MCP")
        assert mcp == escape_mrkdwn(_redacted("*MCP Integrations (4):* " + ", ".join(names)))
        assert not any(line in mcp for line in body)
        cron = _one(texts, "✅")
        assert cron == escape_mrkdwn("\n".join(_redacted(f"✅ *{n}* — `every 5m`") for n in names))
        lesson = _one(texts, "•")
        assert lesson == "\n".join(f"• {escape_mrkdwn(_redacted(n)[:100])}" for n in names[1:])
        for text in (mcp, cron, lesson):
            assert token not in text and "A" * 48 not in text
            assert "<" not in text and ">" not in text
            assert REDACTED_CREDENTIAL_TAG in text

    @pytest.mark.asyncio
    async def test_escaping_never_pushes_a_section_past_slacks_limit(self):
        """Escaped, ``&`` is five characters. A section that fits unescaped still fits."""
        servers = ["&" * 40 + str(i) for i in range(60)]  # all 60 fit the names budget
        crons = ["&" * 150] * 15
        texts = await _section_texts(
            servers=servers, skills=["<" * 2850], crons=crons, lessons=["&" * 300] * 9
        )
        unescaped_texts = {
            "*MCP": "*MCP Integrations (60):* " + ", ".join(servers),
            "*Skills": f"*Skills (1):* {'<' * 2850}",
            "✅": "\n".join(f"✅ *{n}* — `every 5m`" for n in crons),
        }
        for start, unescaped in unescaped_texts.items():
            text = _one(texts, start)
            assert len(unescaped) <= 3000 < len(escape_mrkdwn(unescaped))
            assert len(text) <= 3000 and text.endswith("…")
            # Cut on a whole escape: the text is the start of the full escaped text.
            assert escape_mrkdwn(unescaped).startswith(text[:-1])
            assert text.rfind("&") < text.rfind(";")
        lesson = _one(texts, "•")
        assert lesson == "\n".join(["• " + "&amp;" * 100] * 5 + ["_…and 4 more_"])
        assert len(lesson) <= 3000
