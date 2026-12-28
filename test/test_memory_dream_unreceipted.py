"""A build that serves lessons no receipt names stamps its store for Dreaming.

Channel, cron, heartbeat and nudge builds run with no receipt collection, and an
incognito chat's collection writes no line, so ``retire_unused`` cannot see their
lesson use; ``ContextBuilder.build_message`` stamps the store in
its file under ``unreceipted/`` instead, only while ``memory.dream`` is ``propose``.
"""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from context_composition_contract_helpers import _FrozenClock
from member_memory_helpers import env as _member_env
from member_memory_helpers import request

from kiro_crew import context as ctx
from kiro_crew import injection_receipts, memory_recall_tools
from kiro_crew.config import KiroCrewConfig  # noqa: F401 -- loads the config package first
from kiro_crew.context import ContextBuilder
from kiro_crew.learn import LessonStore
from kiro_crew.memory import MemoryStore
from kiro_crew.skills import SkillsLoader
from kiro_crew.vector_memory import VectorMemoryStore

env = _member_env

ROLLBACK = "Pause the canary rollback until the flywheel telemetry settles"
SCHEMA = "Regenerate the protobuf schema bindings after editing any gyroscope message"
QUERY = "flywheel telemetry canary"


@pytest.fixture(autouse=True)
def _close_skills_loaders(close_skills_loaders):
    """The ``builder`` fixture builds a ``ContextBuilder``: close its ``SkillsLoader``."""


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = tmp_path / "home"
    root.mkdir()
    monkeypatch.setenv("KIROCREW_HOME", str(root))
    return root


@pytest.fixture
def receipts(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    folder = tmp_path / "injections"
    monkeypatch.setattr(injection_receipts, "_receipt_dir", lambda: folder)
    return folder


def _dream(home: Path, mode: str) -> None:
    (home / "config.json").write_text(json.dumps({"memory": {"dream": mode}}), encoding="utf-8")


@pytest.fixture
def store(tmp_path: Path):
    memory = VectorMemoryStore(db_path=tmp_path / "memory.db")
    memory.init()
    memory.embed_fn = None
    memory.write_lesson(ROLLBACK)
    memory.write_lesson(SCHEMA)
    yield memory
    memory.close()


@pytest.fixture
def builder(store, tmp_path: Path, home: Path) -> ContextBuilder:
    memory = MagicMock()
    memory._memory_version = 1
    memory.vector_store = store
    memory.get_context.return_value = ""
    memory.activity_index.return_value = ""
    memory.get_activity_context.return_value = ""
    context = ContextBuilder(
        memory=MemoryStore(workspace=tmp_path / "workspace"),
        skills=SkillsLoader(skills_path=tmp_path / "skills", install_builtins=False),
        lessons=LessonStore(base_dir=tmp_path),
    )
    context.get_memory_for = lambda *_args, **_kwargs: memory  # type: ignore[method-assign]
    return context


def _stamps(folder: Path) -> dict:
    """``{store: instant}`` of every stamp file under *folder*."""
    root = folder / "unreceipted"
    names = sorted(p.name for p in root.iterdir()) if root.is_dir() else []
    return {name: injection_receipts.unreceipted_at(folder, name) for name in names}


def _build(builder: ContextBuilder, *args, **kwargs) -> str:
    rendered, _ = builder.build_message(*args, **kwargs)
    assert ROLLBACK in rendered, "the build served no lesson; the fixture is wrong"
    return rendered


class TestBuildsWithNoCollection:
    def test_a_channel_build_stamps_its_store(self, builder, home, receipts) -> None:
        _dream(home, "propose")
        _build(builder, QUERY, True, "slack:C1:1", memory_store="crew-a")
        assert set(_stamps(receipts)) == {"crew-a"}

    def test_a_cron_build_stamps_its_store(self, builder, home, receipts) -> None:
        _dream(home, "propose")
        _build(builder, QUERY, True, "cron:job-1", interactive=False, memory_store="crew-b")
        assert set(_stamps(receipts)) == {"crew-b"}

    def test_a_minimal_cron_build_serves_no_lesson_and_stamps_nothing(
        self, builder, home, receipts
    ) -> None:
        _dream(home, "propose")
        rendered, _ = builder.build_message(
            QUERY,
            True,
            "cron:job-1",
            interactive=False,
            memory_store="crew-b",
            minimal_context=True,
        )
        assert ROLLBACK not in rendered
        assert _stamps(receipts) == {}

    def test_a_heartbeat_build_with_no_session_key_stamps_the_default(
        self, builder, home, receipts
    ) -> None:
        _dream(home, "propose")
        _build(builder, QUERY, True, interactive=False, memory_store=None)
        assert set(_stamps(receipts)) == {"default"}

    def test_a_nudge_build_stamps_its_store(self, builder, home, receipts) -> None:
        _dream(home, "propose")
        _build(builder, QUERY, True, "dashboard:chat-9", memory_store="crew-c")
        assert set(_stamps(receipts)) == {"crew-c"}

    def test_no_lesson_served_writes_no_stamp(self, builder, home, receipts, store) -> None:
        _dream(home, "propose")
        for row in store.get_lessons():
            store.db.execute(
                "UPDATE semantic_memory SET is_deleted = 1 WHERE key = ?", (row["key"],)
            )
        store.db.commit()
        rendered, _ = builder.build_message(QUERY, True, "slack:C1:1")
        assert ROLLBACK not in rendered
        assert _stamps(receipts) == {}

    def test_two_builds_within_the_window_write_once(
        self, builder, home, receipts, monkeypatch
    ) -> None:
        import kiro_crew.atomic_write as aw

        _dream(home, "propose")
        writes: list[Path] = []
        original = aw.atomic_write

        def counting(path, *a, **kw):
            writes.append(Path(path))
            return original(path, *a, **kw)

        monkeypatch.setattr(aw, "atomic_write", counting)
        _build(builder, QUERY, True, "slack:C1:1")
        _build(builder, QUERY, True, "slack:C1:2")
        assert [w.name for w in writes] == ["default"]

    def test_the_stamp_is_the_store_and_an_instant_only(self, builder, home, receipts) -> None:
        _dream(home, "propose")
        _build(builder, QUERY, True, "slack:C1:1", memory_store="crew-a")
        files = list((receipts / "unreceipted").iterdir())
        assert [f.name for f in files] == ["crew-a"]
        text = files[0].read_text(encoding="utf-8")
        assert injection_receipts.unreceipted_at(receipts, "crew-a") is not None
        assert ROLLBACK not in text and "slack" not in text and "\n" not in text.strip()
        if os.name == "posix":
            assert files[0].stat().st_mode & 0o777 == 0o600


class TestIncognito:
    def test_an_unrecorded_collection_stamps(self, builder, home, receipts) -> None:
        _dream(home, "propose")
        with injection_receipts.collect(recorded=False) as sink:
            _build(builder, QUERY, True, "dashboard:chat-1", memory_store="crew-a")
        assert set(_stamps(receipts)) == {"crew-a"}
        # The private marker never reaches a receipt line.
        line = injection_receipts.build_line(
            sink,
            session_key="dashboard:chat-1",
            turn_index=1,
            user_msg_id="",
            model="",
            agent="",
            phase="session_start",
            store="crew-a",
        )
        assert line is not None and not any(key.startswith("_") for key in line)

    def test_a_recorded_collection_does_not_stamp(self, builder, home, receipts) -> None:
        _dream(home, "propose")
        with injection_receipts.collect() as sink:
            _build(builder, QUERY, True, "dashboard:chat-1", memory_store="crew-a")
        assert sink[injection_receipts.LESSONS]["ids"]
        assert _stamps(receipts) == {}

    def test_an_incognito_recall_stamps(self, home, receipts, monkeypatch) -> None:
        from kiro_crew import memory_shadow_trace
        from kiro_crew.dashboard.handlers import memory_member

        _dream(home, "propose")

        async def mode(_state, _session):
            return "incognito"

        monkeypatch.setattr(memory_member, "resolve_session_memory_mode", mode)
        monkeypatch.setattr(memory_shadow_trace, "observing", lambda *_a: True)
        asyncio.run(
            memory_member._record_recall_outcome(
                None, "dashboard:chat-1", "crew-a", {}, ["lesson.aaaa"]
            )
        )
        assert set(_stamps(receipts)) == {"crew-a"}
        assert not list(receipts.glob("*.jsonl"))


class TestOffMode:
    # The three builds compare byte for byte, so the [RESOURCES] advisory must
    # read one host reading for all of them.
    @pytest.mark.usefixtures("ample_host_resources")
    def test_off_writes_nothing_and_the_prompt_is_the_same(
        self, builder, home, receipts, monkeypatch
    ) -> None:
        # The three builds compare byte for byte; the [CURRENT DATE] line reads
        # one frozen instant, so every build carries the same minute.
        monkeypatch.setattr(ctx, "datetime", _FrozenClock)
        _dream(home, "off")
        off = _build(builder, QUERY, True, "slack:C1:1")
        assert _stamps(receipts) == {}
        # Turning Dreaming on stamps at once: the off build used up no window.
        _dream(home, "propose")
        on = _build(builder, QUERY, True, "slack:C1:1")
        assert set(_stamps(receipts)) == {"default"}
        monkeypatch.setattr(injection_receipts, "stamp_unreceipted", lambda _store: None)
        patched = _build(builder, QUERY, True, "slack:C1:1")
        assert off == on == patched


class TestReadUnreceipted:
    def test_a_missing_file_reads_none(self, tmp_path) -> None:
        assert injection_receipts.unreceipted_at(tmp_path, "default") is None

    @pytest.mark.parametrize("text", ["not json", "[]", ""])
    def test_a_malformed_file_raises(self, tmp_path, text) -> None:
        (tmp_path / "unreceipted").mkdir()
        (tmp_path / "unreceipted" / "default").write_text(text, encoding="utf-8")
        with pytest.raises(ValueError):
            injection_receipts.unreceipted_at(tmp_path, "default")

    def test_stores_stamp_separate_files(self, home, receipts) -> None:
        # One file per store, so two processes stamping different stores keep both.
        _dream(home, "propose")
        injection_receipts.stamp_unreceipted("crew-a")
        injection_receipts.stamp_unreceipted("crew-b")
        assert set(_stamps(receipts)) == {"crew-a", "crew-b"}

    def test_a_store_name_that_is_not_a_plain_file_name_is_hashed(self, home, receipts) -> None:
        _dream(home, "propose")
        injection_receipts.stamp_unreceipted("../x")
        [only] = list((receipts / "unreceipted").iterdir())
        assert only.name.startswith("h-")
        assert injection_receipts.unreceipted_at(receipts, "../x") is not None


class TestModeRecall:
    """A ``memory_recall`` answer in any mode but auto stamps the agent's store.

    Auto writes an outcome line; the other modes write none, so the route's one
    dispatch point for modes stamps instead, whatever the mode.
    """

    LESSON = {"context": "[memory:key:lesson.aaaa] " + ROLLBACK, "ids": ["key:lesson.aaaa"]}

    @pytest.fixture
    def env(self, env, receipts, monkeypatch):
        from kiro_crew.config import loader

        config = env.home / "config.json"
        raw = json.loads(config.read_text(encoding="utf-8")) if config.exists() else {}
        raw.setdefault("memory", {})["dream"] = "propose"
        config.write_text(json.dumps(raw), encoding="utf-8")
        loader._invalidate_config_cache()
        monkeypatch.setattr(injection_receipts, "_UNRECEIPTED_LAST", {})
        tier = env.tiers["member-alice"]
        tier._faiss_index = None
        assert tier.set_semantic("project.choice", "sqlite", 1, "manual") is None
        return env

    @pytest.fixture
    def answers(self, monkeypatch):
        monkeypatch.setattr(memory_recall_tools, "run", lambda *_a: dict(self.LESSON))

    async def _recall(self, env, mode: str, **flags):
        from kiro_crew.dashboard.handlers import memory_member

        query = {"mode": mode, **({"id": "key:project.choice"} if mode == "open" else {"q": QUERY})}
        query.update(flags.pop("query", {}))
        return await memory_member.api_memory_recall(request(env, query=query, **flags))

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "mode",
        [
            *(mode for mode in memory_recall_tools.MODES if mode != "auto"),
            "open",
        ],
    )
    async def test_every_mode_but_auto_stamps(self, env, receipts, answers, mode) -> None:
        response = await self._recall(env, mode, internal=True)
        assert response.status == 200, response.text
        assert injection_receipts.unreceipted_at(receipts, "member-alice") is not None

    @pytest.mark.asyncio
    async def test_a_new_mode_cannot_skip_the_stamp(
        self, env, receipts, answers, monkeypatch
    ) -> None:
        monkeypatch.setattr(memory_recall_tools, "MODES", (*memory_recall_tools.MODES, "future"))
        response = await self._recall(env, "future", internal=True)
        assert response.status == 200, response.text
        assert injection_receipts.unreceipted_at(receipts, "member-alice") is not None

    @pytest.mark.asyncio
    @pytest.mark.parametrize("mode", ["words", "open"])
    async def test_a_dashboard_search_does_not_stamp(self, env, receipts, answers, mode) -> None:
        owner = await self._recall(env, mode, owner=True)
        # An internal caller naming the store is a Test recall, not the agent's own.
        named = await self._recall(
            env, mode, owner=True, internal=True, query={"store": "member-alice"}
        )
        assert (owner.status, named.status) == (200, 200), (owner.text, named.text)
        assert _stamps(receipts) == {}

    @pytest.mark.asyncio
    async def test_a_refused_answer_does_not_stamp(self, env, receipts, monkeypatch) -> None:
        def refuse(*_a):
            raise memory_recall_tools.ToolModeError("too slow", "recall_timeout", 503)

        monkeypatch.setattr(memory_recall_tools, "run", refuse)
        refused = await self._recall(env, "words", internal=True)
        missing = await self._recall(
            env, "open", internal=True, query={"id": "key:project.missing"}
        )
        assert (refused.status, missing.status) == (503, 404), (refused.text, missing.text)
        assert _stamps(receipts) == {}
