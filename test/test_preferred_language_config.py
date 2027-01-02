"""``dashboard.preferred_language``: the reply-language rule in [RESPONSE PREFERENCES].

The setting is the person's own choice of reply language, so it rides the same
trusted frame as ``dashboard.verbosity`` and is built from a fixed table, never
from the stored text.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from dashboard_owner_helpers import as_owner

from kiro_crew import reply_language
from kiro_crew.change_card_catalog_plans import DASHBOARD_SETTINGS
from kiro_crew.config.loader import KiroCrewConfig, config_path
from kiro_crew.config.sections import PREFERRED_LANGUAGES
from kiro_crew.context import (
    _RESPONSE_PREFERENCES_FOOTER,
    _RESPONSE_PREFERENCES_HEADER,
    ContextBuilder,
    _build_response_preferences_section,
    _build_ui_language_section,
)
from kiro_crew.context_assembly.sections import workflow_language_line
from kiro_crew.learn import LessonStore
from kiro_crew.memory import MemoryStore
from kiro_crew.skills import SkillsLoader

_REPO = Path(__file__).resolve().parents[1]


def _section(verbosity: str = "default", preferred_language: object = "") -> str:
    fake_cfg = SimpleNamespace(
        dashboard=SimpleNamespace(
            widget_density="more", verbosity=verbosity, preferred_language=preferred_language
        )
    )
    return _build_response_preferences_section(fake_cfg)


class TestReplyLanguageRule:
    def test_auto_adds_nothing(self):
        """An install that never set the language sees byte-identical context."""
        assert _section("default", "") == ""
        assert "## Reply language" not in _section("answer_only", "")

    def test_a_set_language_emits_the_frame_even_at_default_verbosity(self):
        block = _section("default", "zh-CN")
        assert block.startswith(_RESPONSE_PREFERENCES_HEADER + "\n")
        assert block.rstrip().endswith(_RESPONSE_PREFERENCES_FOOTER)
        assert "## Reply language" in block
        assert "## Reply style" not in block

    def test_the_rule_names_the_language_and_holds_through_mixed_messages(self):
        block = " ".join(_section("default", "zh-CN").split())
        assert "so reply in Simplified Chinese" in block
        assert "not one that follows each message, tool output or file" in block
        assert "only when the user asks for it in this conversation" in block

    def test_the_rule_outranks_the_levels_user_language_line(self):
        """``answer_only``'s own "Reply in the user's language." is written for a
        chat with no language section, so a set language leaves it out; the
        section still says it wins over any such line and [UI LANGUAGE]."""
        block = _section("answer_only", "ja")
        assert "Reply in the user's language." not in block
        assert 'outranks any "user\'s language" rule above' in block
        assert "the reply sentence in [UI LANGUAGE]" in " ".join(block.split())
        # The concise level's bullet is about content as well, so it stays.
        assert "Preserve the user's language" in _section("concise", "ja")

    @pytest.mark.parametrize(
        ("preferred", "auto"),
        [("", reply_language.FOLLOW_USER), ("", "zh"), ("ja", ""), ("zh-CN", "zh")],
    )
    def test_one_language_rule_per_frame(self, preferred, auto):
        cfg = SimpleNamespace(
            dashboard=SimpleNamespace(
                widget_density="more", verbosity="answer_only", preferred_language=preferred
            )
        )
        block = _build_response_preferences_section(cfg, auto_language=auto)
        assert block.count("## Reply language") == 1
        assert "Reply in the user's language." not in block

    @pytest.mark.parametrize("level", ["answer_only", "ultra"])
    def test_with_no_language_section_answer_only_keeps_its_language_line(self, level):
        block = _section(level, "")
        assert block.count("Reply in the user's language.") == 1
        assert "## Reply language" not in block
        # The line closes the level's rules, right before the frame's footer.
        assert block.rstrip().endswith(
            "Reply in the user's language.\n" + _RESPONSE_PREFERENCES_FOOTER
        )

    def test_payload_and_text_for_other_readers_keep_their_language(self):
        block = " ".join(_section("concise", "de").split())
        assert "Code, commands, paths, identifiers, error strings and quoted text" in block
        assert "keep their original form" in block
        assert "commit messages, pull request text, code comments, public posts" in block
        assert "keeps the project's own language" in block

    @pytest.mark.parametrize("raw", ["klingon", "Simplified Chinese", "en-XA", None, ["zh-CN"], {}])
    def test_an_unknown_value_injects_nothing(self, raw):
        """Only table names reach the trusted block; a hand-edited value never does."""
        assert _section("default", raw) == ""
        assert _section("concise", raw) == _section("concise", "")

    def test_a_config_without_the_attribute_is_auto(self):
        fake_cfg = SimpleNamespace(dashboard=SimpleNamespace(verbosity="default"))
        assert _build_response_preferences_section(fake_cfg) == ""


class TestUiLanguageBlockDefers:
    """[UI LANGUAGE] must not tell the model to follow the message's language
    while [RESPONSE PREFERENCES] names a reply language: two disagreeing rules
    in one context is the switching the setting exists to stop."""

    _FOLLOW = "keep following the language the user writes in"
    _DEFER = "take their language from [RESPONSE PREFERENCES]"

    @staticmethod
    def _cfg(preferred_language: object) -> SimpleNamespace:
        return SimpleNamespace(
            dashboard=SimpleNamespace(
                language="zh-CN", verbosity="default", preferred_language=preferred_language
            )
        )

    def test_both_set_the_ui_block_defers_and_the_frame_names_the_language(self):
        cfg = self._cfg("zh-CN")
        ui = " ".join(_build_ui_language_section(cfg, frame_delivered=True).split())
        frame = _build_response_preferences_section(cfg)
        assert ui.startswith("[UI LANGUAGE] zh-CN")
        assert self._FOLLOW not in ui
        assert self._DEFER in ui
        assert "## Reply language" in frame
        assert "code, identifiers, paths, and log output stay verbatim" in ui

    @pytest.mark.parametrize("raw", ["", "klingon", None])
    def test_unset_or_unknown_keeps_follow_the_user(self, raw):
        cfg = self._cfg(raw)
        ui = " ".join(_build_ui_language_section(cfg, frame_delivered=True).split())
        assert self._FOLLOW in ui
        assert self._DEFER not in ui
        assert _build_response_preferences_section(cfg) == ""

    def test_without_the_frame_the_ui_block_keeps_follow_the_user(self):
        """A session that never receives [RESPONSE PREFERENCES] (a sub-agent)
        must not be pointed at it."""
        ui = " ".join(_build_ui_language_section(self._cfg("zh-CN")).split())
        assert self._FOLLOW in ui
        assert self._DEFER not in ui

    def _session_context(self, tmp_path, session_key: str) -> str:
        p = config_path()
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(
            json.dumps({"dashboard": {"language": "zh-CN", "preferred_language": "zh-CN"}}),
            encoding="utf-8",
        )
        builder = ContextBuilder(
            memory=MemoryStore(workspace=tmp_path / "ws"),
            skills=SkillsLoader(skills_path=tmp_path / "skills", install_builtins=False),
            lessons=LessonStore(base_dir=tmp_path),
        )
        return " ".join(builder.build_session_context(session_key=session_key).split())

    def test_a_subagent_session_keeps_follow_the_user(self, tmp_path, close_skills_loaders):
        """The session-start path decides with the same gate the frame uses."""
        ctx = self._session_context(tmp_path, "subagent:abc123")
        assert "[UI LANGUAGE] zh-CN" in ctx
        assert self._FOLLOW in ctx
        assert self._DEFER not in ctx

    def test_a_dashboard_session_defers(self, tmp_path, close_skills_loaders):
        ctx = self._session_context(tmp_path, "dashboard:main")
        assert self._DEFER in ctx
        assert self._FOLLOW not in ctx


class TestFollowUpTurnsRepeatTheLanguage:
    """A nudge, wake or worker-report turn is a follow-up whose text is all
    English; without its own reply-language line the model drifts to English."""

    _WAKE = "[auto-nudge cycle 3]\n[work-ledger wake] item it_1 reported done."

    @staticmethod
    def _follow_up(tmp_path, dashboard: dict, **kw) -> str:
        p = config_path()
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps({"dashboard": dashboard}), encoding="utf-8")
        builder = ContextBuilder(
            memory=MemoryStore(workspace=tmp_path / "ws"),
            skills=SkillsLoader(skills_path=tmp_path / "skills", install_builtins=False),
            lessons=LessonStore(base_dir=tmp_path),
        )
        msg, _ = builder.build_message(
            TestFollowUpTurnsRepeatTheLanguage._WAKE,
            is_new_session=kw.pop("is_new_session", False),
            session_key=kw.pop("session_key", "dashboard:chat-1"),
            **kw,
        )
        return msg

    def test_a_wake_turn_carries_the_language_when_set(self, tmp_path, close_skills_loaders):
        msg = self._follow_up(tmp_path, {"preferred_language": "zh-CN", "verbosity": "concise"})
        folded = " ".join(msg.split())
        # The short form: the turn's English text, tool output or files change nothing.
        assert (
            "Reply in Simplified Chinese, whatever language messages, tool output or files use"
            in folded
        )
        assert "only when the user asks" in folded  # a mid-chat switch still wins
        assert "keeps the project's own language" in folded
        # The full rule's reason rides only the session frame.
        assert "A reader who mixes languages" not in folded
        assert msg.count("## Reply language") == 1
        # The style level rides as one reminder line, not the whole rule set.
        assert "## Reply style: Concise (still on)" in msg
        assert "Concise mode is on" not in msg

    def test_a_new_session_turn_carries_the_frame_once(self, tmp_path, close_skills_loaders):
        msg = self._follow_up(tmp_path, {"preferred_language": "zh-CN"}, is_new_session=True)
        assert msg.count("## Reply language") == 1

    def test_a_wake_turn_carries_nothing_when_unset(self, tmp_path, close_skills_loaders):
        msg = self._follow_up(tmp_path, {"verbosity": "default"})
        assert "## Reply language" not in msg
        assert "[RESPONSE PREFERENCES" not in msg

    def test_a_wake_turn_carries_the_style_level_alone(self, tmp_path, close_skills_loaders):
        msg = self._follow_up(tmp_path, {"verbosity": "answer_only"})
        assert msg.count("## Reply style: Answer Only (still on)") == 1
        assert "## Reply language" not in msg

    def test_a_subagent_turn_carries_nothing(self, tmp_path, close_skills_loaders):
        msg = self._follow_up(
            tmp_path, {"preferred_language": "zh-CN"}, session_key="subagent:abc123"
        )
        assert "## Reply language" not in msg

    def test_post_compaction_sends_the_full_frame_once(self, tmp_path, close_skills_loaders):
        msg = self._follow_up(tmp_path, {"preferred_language": "zh-CN"}, needs_reinjection=True)
        assert msg.count("## Reply language") == 1


class TestAWorkflowStepGetsOneLine:
    """A script reads a step's text, so it gets no [RESPONSE PREFERENCES] frame. The run's
    result is also shown to the person who started it, so their language still holds."""

    @staticmethod
    def _step(tmp_path, dashboard: dict, **kw) -> str:
        kw.setdefault("is_new_session", True)
        return TestFollowUpTurnsRepeatTheLanguage._follow_up(
            tmp_path,
            dashboard,
            session_key="wf-worker:run-1:ab12",
            runtime_source="workflow",
            interactive=False,
            **kw,
        )

    @pytest.mark.parametrize("is_new_session", [True, False])
    def test_a_set_language_is_named_outside_the_frame(
        self, tmp_path, close_skills_loaders, is_new_session
    ):
        """The first step of a named session and each later one."""
        msg = self._step(
            tmp_path,
            {"language": "zh-CN", "preferred_language": "zh-CN", "verbosity": "answer_only"},
            is_new_session=is_new_session,
        )
        assert msg.count("Write the prose of your result in Simplified Chinese,") == 1
        assert "Any output format the task sets, code," in msg
        assert "keep the project's own language" in msg
        assert "This outranks the reply sentence in [UI LANGUAGE]." in msg
        assert "[RESPONSE PREFERENCES" not in msg
        assert "Reply style" not in msg

    @pytest.mark.parametrize("raw", ["", "klingon"])
    def test_auto_or_an_unknown_code_follows_the_user(self, tmp_path, close_skills_loaders, raw):
        msg = self._step(tmp_path, {"preferred_language": raw})
        assert msg.count("Reply in the user's language.") == 1
        assert "Write the prose of your result" not in msg

    @pytest.mark.parametrize(
        ("session_key", "source"),
        [("subagent:abc123", None), ("dashboard:main", None), ("wf:run-1:0", "dashboard")],
    )
    def test_no_other_session_gets_it(self, session_key, source):
        cfg = SimpleNamespace(dashboard=SimpleNamespace(preferred_language="zh-CN"))
        assert workflow_language_line(cfg, session_key, source) == ""
        assert workflow_language_line(cfg, session_key, "workflow") != ""


class TestCodeListsAgree:
    """Three places spell the same code list; each one drifting is a silent gap."""

    def test_the_change_card_plan_offers_auto_and_every_code(self):
        key, values = DASHBOARD_SETTINGS["chat.preferred-reply-language"]
        assert key == "preferred_language"
        assert values == ("", *PREFERRED_LANGUAGES)

    def test_the_config_enum_is_auto_plus_every_code(self):
        field = KiroCrewConfig().dashboard.__dataclass_fields__["preferred_language"]
        assert field.metadata["enum"] == ["", *PREFERRED_LANGUAGES]

    def test_the_codes_are_the_dashboards_pickable_ui_languages(self):
        """The picker reuses each UI language's endonym, so the codes must be
        the shipped UI languages (the pseudolocale excluded)."""
        src = (_REPO / "website/src/i18n/languages.ts").read_text(encoding="utf-8")
        entries = re.findall(r"\{ code: '([^']+)', label: '[^']*'(, devOnly: true)? \}", src)
        ui_codes = [code for code, dev in entries if not dev]
        assert ui_codes == list(PREFERRED_LANGUAGES)


class TestConfigRoundTrip:
    @pytest.fixture()
    def cfg_file(self, tmp_path):
        p = tmp_path / "config.json"
        p.write_text("{}", encoding="utf-8")
        with patch("kiro_crew.config.loader.config_path", return_value=p):
            yield p

    def test_default_is_auto(self, cfg_file):
        assert KiroCrewConfig.load().dashboard.preferred_language == ""

    def test_a_stored_code_loads(self, cfg_file):
        cfg_file.write_text(
            json.dumps({"dashboard": {"preferred_language": "zh-CN"}}), encoding="utf-8"
        )
        assert KiroCrewConfig.load().dashboard.preferred_language == "zh-CN"

    def test_an_invalid_stored_value_loads_as_auto(self, cfg_file):
        cfg_file.write_text(
            json.dumps({"dashboard": {"preferred_language": "klingon"}}), encoding="utf-8"
        )
        assert KiroCrewConfig.load().dashboard.preferred_language == ""


@pytest.fixture()
def handler_app(tmp_path):
    p = tmp_path / "config.json"
    p.write_text("{}", encoding="utf-8")
    try:
        import kiro_crew.dashboard.handlers  # noqa: F401
    except ImportError:
        pytest.skip("dashboard handler deps not available locally")
    from kiro_crew.dashboard.handlers.files import api_dashboard_config

    sel = MagicMock()
    with (
        patch("kiro_crew.config.loader.config_path", return_value=p),
        patch("kiro_crew.dashboard.handlers.sel", return_value=sel),
    ):
        app = web.Application()
        app.router.add_put("/api/dashboard/config", api_dashboard_config)
        app.router.add_get("/api/dashboard/config", api_dashboard_config)
        yield as_owner(app)


@pytest.mark.asyncio
async def test_handler_round_trips_a_code_and_auto(handler_app):
    async with TestClient(TestServer(handler_app)) as client:
        resp = await client.put("/api/dashboard/config", json={"preferred_language": "zh-CN"})
        assert resp.status == 200
        assert (await (await client.get("/api/dashboard/config")).json())[
            "preferred_language"
        ] == "zh-CN"
        resp = await client.put("/api/dashboard/config", json={"preferred_language": ""})
        assert resp.status == 200
    assert KiroCrewConfig.load().dashboard.preferred_language == ""


@pytest.mark.asyncio
@pytest.mark.parametrize("bad", ["klingon", "en-XA", 7, None, ["zh-CN"]])
async def test_handler_rejects_values_outside_the_list(handler_app, bad):
    async with TestClient(TestServer(handler_app)) as client:
        resp = await client.put("/api/dashboard/config", json={"preferred_language": bad})
        assert resp.status == 400
        assert "zh-CN" in (await resp.json())["error"]
    assert KiroCrewConfig.load().dashboard.preferred_language == ""
