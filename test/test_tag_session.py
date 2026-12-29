"""Tests for the background auto-tag task (chat_auto_tag.maybe_auto_tag).

Covers:
- Derives tag from slot.project basename (project=/x/repos/MyRepo -> tag 'MyRepo')
- No project -> no-op
- Second call -> no extra write (idempotency)
- Status-name collision -> skipped
- Creates missing tag definitions
- Reuses existing tags case-insensitively
- Merges without duplication (dedup)
- Credential redaction in derived tag name
- Concurrent calls race-safe (one definition only)
- Non-dashboard slot -> no-op
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from kiro_crew.dashboard import chat_auto_tag
from kiro_crew.dashboard.chat_auto_tag import maybe_auto_tag
from kiro_crew.testing.synthetic_credentials import github_classic
from kiro_crew.testing.wait import await_until


def _make_state(tags=None):
    """Build a minimal mock DashboardState for testing."""
    from kiro_crew.dashboard.state import DashboardState

    state = MagicMock()
    state._tags = list(tags or [])
    state._TAGS_FILE = "chat_tags.json"
    state.save_tags = MagicMock()
    state._atomic_write_json = DashboardState._atomic_write_json
    state._atomic_write_json_strict = DashboardState._atomic_write_json_strict
    state.save_tags_snapshot = lambda snapshot: DashboardState.save_tags_snapshot(state, snapshot)
    state.push_slots_update = MagicMock()
    return state


def _make_slot(project="", tags=None):
    """Build a minimal mock slot.

    Real ``_ChatSlot.key`` values are BARE names (the ``dashboard:`` prefix
    exists only on the derived session key), so the mock uses a bare key to
    match production shape.
    """
    slot = SimpleNamespace(
        tags=list(tags or []),
        key="test-slot",
        project=project,
    )
    return slot


@pytest.fixture
def patch_save_slot(tmp_path):
    mock = AsyncMock()
    # chat_auto_tag binds save_slot_off_loop at import time (module-level
    # import), so the patch target must be chat_auto_tag's binding — patching
    # chat_persistence would be a silent no-op.
    with patch(
        "kiro_crew.dashboard.chat_auto_tag.save_slot_off_loop",
        mock,
    ):

        async def _sync_to_thread(fn, *args, **kwargs):
            return fn(*args, **kwargs)

        with patch("kiro_crew.dashboard.chat_tags.asyncio.to_thread", side_effect=_sync_to_thread):
            with patch("kiro_crew.dashboard.state.config_dir", return_value=tmp_path):
                yield mock


# ── Core derivation ─────────────────────────────────────────────────────────


@pytest.mark.asyncio
class TestAutoTagDerivation:
    """Derive tag name from slot.project basename."""

    async def test_project_basename_becomes_tag(self, patch_save_slot, tmp_path):
        state = _make_state()
        slot = _make_slot(project="/x/repos/MyRepo")

        await maybe_auto_tag(state, slot)

        # Tag definition created with project basename
        assert len(state._tags) == 1
        assert state._tags[0]["name"] == "MyRepo"
        assert state._tags[0]["status"] is False
        # Tag id assigned to slot
        assert state._tags[0]["id"] in slot.tags
        # Persistence
        tags_file = tmp_path / "chat_tags.json"
        assert tags_file.exists()
        written = json.loads(tags_file.read_text())
        assert len(written) == 1
        assert written[0]["name"] == "MyRepo"
        assert patch_save_slot.await_args.kwargs["expected_history_key"] == "dashboard:test-slot"

    async def test_no_project_is_noop(self, patch_save_slot):
        state = _make_state()
        slot = _make_slot(project="")

        await maybe_auto_tag(state, slot)

        assert len(state._tags) == 0
        assert len(slot.tags) == 0
        patch_save_slot.assert_not_awaited()

    async def test_dot_project_is_noop(self, patch_save_slot):
        state = _make_state()
        slot = _make_slot(project=".")

        await maybe_auto_tag(state, slot)

        assert len(state._tags) == 0
        assert len(slot.tags) == 0

    async def test_tilde_project_is_noop(self, patch_save_slot):
        state = _make_state()
        slot = _make_slot(project="~")

        await maybe_auto_tag(state, slot)

        assert len(state._tags) == 0
        assert len(slot.tags) == 0

    async def test_nested_path_uses_basename(self, patch_save_slot):
        state = _make_state()
        slot = _make_slot(project="/home/user/workspace/src/DisapereBackend")

        await maybe_auto_tag(state, slot)

        assert len(state._tags) == 1
        assert state._tags[0]["name"] == "DisapereBackend"

    @pytest.mark.parametrize(
        "name", ["workspace", "workspaces", "workplace", "kirocrew-workspace", "default"]
    )
    async def test_trivial_workspace_basenames_are_noop(self, patch_save_slot, name):
        """Default/generic workspace dir names carry no signal — suppress them."""
        state = _make_state()
        slot = _make_slot(project=f"/home/user/.kiro/crew/{name}")

        await maybe_auto_tag(state, slot)

        assert len(state._tags) == 0
        assert len(slot.tags) == 0
        patch_save_slot.assert_not_awaited()


# ── Idempotency ─────────────────────────────────────────────────────────────


@pytest.mark.asyncio
class TestAutoTagIdempotency:
    """Second call with same project does not produce extra writes."""

    async def test_second_call_is_noop(self, patch_save_slot):
        """After the first attempt sets _auto_tagged, second call short-circuits."""
        state = _make_state()
        slot = _make_slot(project="/x/repos/MyRepo")

        await maybe_auto_tag(state, slot)
        assert slot._auto_tagged is True
        assert len(slot.tags) == 1
        patch_save_slot.reset_mock()

        # Second call: flag already set -> immediate return
        await maybe_auto_tag(state, slot)
        patch_save_slot.assert_not_awaited()

    async def test_manual_removal_not_retagged(self, patch_save_slot):
        """If user removes auto-tag manually, flag prevents re-tagging."""
        state = _make_state()
        slot = _make_slot(project="/x/repos/MyRepo")

        # First call: tag is applied
        await maybe_auto_tag(state, slot)
        assert slot._auto_tagged is True
        assert len(slot.tags) == 1

        # Simulate user removing the tag manually
        slot.tags = []

        # Second call: flag prevents re-tagging
        patch_save_slot.reset_mock()
        await maybe_auto_tag(state, slot)
        assert slot.tags == []
        patch_save_slot.assert_not_awaited()


# ── Case-insensitive reuse ──────────────────────────────────────────────────


@pytest.mark.asyncio
class TestAutoTagCaseInsensitive:
    """Reuses existing tag case-insensitively."""

    async def test_reuses_existing_case_insensitively(self, patch_save_slot):
        existing = {
            "id": "abc123",
            "name": "myrepo",
            "color": "#6b7280",
            "order": 0,
            "status": False,
        }
        state = _make_state(tags=[existing])
        slot = _make_slot(project="/x/repos/MyRepo")

        await maybe_auto_tag(state, slot)

        # No new tag created
        assert len(state._tags) == 1
        # Existing id assigned
        assert "abc123" in slot.tags


# ── Status tag collision ────────────────────────────────────────────────────


@pytest.mark.asyncio
class TestAutoTagStatusSkip:
    """Status/workflow tags with same name are skipped."""

    async def test_status_tag_collision_skipped(self, patch_save_slot):
        status_tag = {
            "id": "status-id",
            "name": "MyRepo",
            "color": "#22c55e",
            "order": 0,
            "status": True,
        }
        state = _make_state(tags=[status_tag])
        slot = _make_slot(project="/x/repos/MyRepo")

        await maybe_auto_tag(state, slot)

        # No tag assigned (status tag skipped)
        assert "status-id" not in slot.tags
        assert len(slot.tags) == 0
        patch_save_slot.assert_not_awaited()


# ── Credential redaction ────────────────────────────────────────────────────


@pytest.mark.asyncio
class TestAutoTagRedaction:
    """Credential patterns in derived tag name are redacted."""

    async def test_credential_in_project_name_is_redacted(self, patch_save_slot):
        state = _make_state()
        # This extreme case: project dir named with a GitHub token (a bare
        # 40-character run with no label or key ID beside it is no credential)
        secret = github_classic(seed=57)
        slot = _make_slot(project="/x/deploy-" + secret)

        await maybe_auto_tag(state, slot)

        # Credential must NOT survive into the tag definition name
        if state._tags:
            tag_name = state._tags[0]["name"]
            assert secret not in tag_name


# ── Production-shaped slot keys ─────────────────────────────────────────────


@pytest.mark.asyncio
class TestAutoTagBareSlotKey:
    """Real ``_ChatSlot.key`` values are BARE names — the ``dashboard:``
    prefix exists only on the derived session key. Regression: an early
    guard that required a ``dashboard:`` prefix made auto-tagging a
    permanent no-op for every real slot (the once-flag was still set,
    suppressing retries)."""

    async def test_bare_key_slot_gets_tagged(self, patch_save_slot):
        state = _make_state()
        slot = _make_slot(project="/x/repos/MyRepo")
        slot.key = "chat-1712793600123"  # production shape: bare, no prefix

        await maybe_auto_tag(state, slot)

        assert [t["name"] for t in state._tags] == ["MyRepo"]
        assert len(slot.tags) == 1
        patch_save_slot.assert_awaited()


# ── Once-flag persisted with the slot save ──────────────────────────────────


@pytest.mark.asyncio
class TestAutoTagFlagSetBeforeSave:
    """The once-flag must be True at the moment the slot is persisted — the
    save writes the metadata line, so a flag set only afterwards (e.g. in a
    ``finally``) never reaches disk; after a restart the flag is lost and a
    later message re-adds a tag the user removed."""

    async def test_flag_is_set_when_slot_is_saved(self, tmp_path, monkeypatch):
        state = _make_state()
        slot = _make_slot(project="/x/repos/MyRepo")

        flag_at_save: list[bool] = []

        async def _recording_save(state_arg, slot_arg, **kwargs):
            flag_at_save.append(bool(getattr(slot_arg, "_auto_tagged", False)))

        monkeypatch.setattr("kiro_crew.dashboard.chat_auto_tag.save_slot_off_loop", _recording_save)

        async def _sync_to_thread(fn, *args, **kwargs):
            return fn(*args, **kwargs)

        with patch("kiro_crew.dashboard.chat_tags.asyncio.to_thread", side_effect=_sync_to_thread):
            with patch("kiro_crew.dashboard.state.config_dir", return_value=tmp_path):
                await maybe_auto_tag(state, slot)

        assert flag_at_save == [True]
        assert len(slot.tags) == 1

    async def test_refused_save_rolls_back_with_fresh_revision(self, tmp_path, monkeypatch):
        """A rebind mid-persist rolls the provisional tag back under a FRESH
        revision (not the prior one a client that saw the leaked provisional
        frame already treats as stale) and broadcasts the rollback."""
        state = _make_state()
        slot = _make_slot(project="/x/repos/MyRepo")
        slot.tags_revision = "rev-prior"

        async def _refuse(*_args, **_kwargs):
            return False

        monkeypatch.setattr("kiro_crew.dashboard.chat_auto_tag.save_slot_off_loop", _refuse)

        async def _sync_to_thread(fn, *args, **kwargs):
            return fn(*args, **kwargs)

        with patch("kiro_crew.dashboard.chat_tags.asyncio.to_thread", side_effect=_sync_to_thread):
            with patch("kiro_crew.dashboard.state.config_dir", return_value=tmp_path):
                await maybe_auto_tag(state, slot)

        assert slot.tags == []
        assert slot.tags_revision != "rev-prior"
        state.push_slots_update.assert_called()


# ── Concurrent calls produce one definition ─────────────────────────────────


@pytest.mark.asyncio
class TestAutoTagConcurrency:
    """Concurrent maybe_auto_tag calls for the same project yield one definition."""

    async def test_concurrent_creates_one_definition(self, patch_save_slot):
        state = _make_state()
        slot_a = _make_slot(project="/x/repos/ConcurrentRepo")
        slot_b = _make_slot(project="/x/repos/ConcurrentRepo")

        await asyncio.gather(
            maybe_auto_tag(state, slot_a),
            maybe_auto_tag(state, slot_b),
        )

        # Exactly one definition
        matching = [t for t in state._tags if t["name"].lower() == "concurrentrepo"]
        assert len(matching) == 1
        # Both slots have the tag
        the_id = matching[0]["id"]
        assert the_id in slot_a.tags
        assert the_id in slot_b.tags


# ── Delete race ─────────────────────────────────────────────────────────────


@pytest.mark.asyncio
class TestAutoTagDeleteRace:
    """Concurrent auto_tag + tag delete must not leave dangling references."""

    async def test_no_dangling_reference(self, tmp_path, monkeypatch):
        from aiohttp import web
        from aiohttp.test_utils import make_mocked_request

        from kiro_crew.dashboard.chat_tags import api_chat_tag_delete

        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)

        async def _sync_to_thread(fn, *args, **kwargs):
            return fn(*args, **kwargs)

        violations = 0
        iterations = 20

        for _ in range(iterations):
            state = _make_state()
            tag_t = {
                "id": "race_tag_id",
                "name": "RaceRepo",
                "color": "#6b7280",
                "order": 0,
                "status": False,
            }
            state._tags = [tag_t]
            state._slots = {}
            state._tag_boards = []
            state.save_tag_boards = MagicMock()
            slot = _make_slot(project="/x/repos/RaceRepo")
            slot.tags = []
            state._slots["test-slot"] = slot

            with patch(
                "kiro_crew.dashboard.chat_tags.asyncio.to_thread", side_effect=_sync_to_thread
            ):
                with patch(
                    "kiro_crew.dashboard.chat_tags.save_slot_off_loop", new_callable=AsyncMock
                ):
                    with patch(
                        "kiro_crew.dashboard.chat_persistence.save_slot_off_loop",
                        new_callable=AsyncMock,
                    ):

                        async def do_tag():
                            await maybe_auto_tag(state, slot)

                        async def do_delete():
                            # A real request: the vocabulary fence reads the caller's
                            # claims, which a bare MagicMock answers with a truthy app.
                            web_app = web.Application()
                            web_app["state"] = state
                            request = make_mocked_request(
                                "DELETE",
                                "/api/chat/tags/race_tag_id",
                                app=web_app,
                                match_info={"id": "race_tag_id"},
                            )
                            await api_chat_tag_delete(request)

                        await asyncio.gather(do_tag(), do_delete())

            tag_exists = any(t.get("id") == "race_tag_id" for t in state._tags)
            slot_has_tag = "race_tag_id" in slot.tags
            if not tag_exists and slot_has_tag:
                violations += 1

        assert violations == 0, f"Dangling reference in {violations}/{iterations} iterations"


# ── Trigger integration ─────────────────────────────────────────────────────


@pytest.mark.asyncio
class TestAutoTagTrigger:
    """Verify chat_handlers imports and fires maybe_auto_tag."""

    async def test_import_succeeds(self):
        """chat_handlers can import maybe_auto_tag without cycle."""
        from kiro_crew.dashboard.chat_handlers import maybe_auto_tag as imported

        assert callable(imported)


# ── Persist-failure rollback ─────────────────────────────────────────────────


@pytest.mark.asyncio
class TestAutoTagPersistFailureRollback:
    """If the tags.json snapshot write fails after the definition was
    appended in memory, the append must be rolled back — the once-flag
    suppresses retries, so an undurable definition would otherwise linger
    visible and unassigned until restart."""

    async def test_snapshot_failure_rolls_back_definition(self, patch_save_slot, monkeypatch):
        state = _make_state()
        slot = _make_slot(project="/x/repos/MyRepo")

        async def _failing_persist(st):
            raise IOError("disk full")

        monkeypatch.setattr(
            "kiro_crew.dashboard.chat_auto_tag.persist_tags_snapshot_unlocked",
            _failing_persist,
        )
        await maybe_auto_tag(state, slot)

        assert state._tags == []  # rolled back
        assert slot.tags == []  # never assigned
        patch_save_slot.assert_not_awaited()
        assert slot._auto_tagged is True  # attempt still consumed


# ── Truncation before matching ───────────────────────────────────────────────


@pytest.mark.asyncio
class TestAutoTagTruncationBeforeMatch:
    """Names must be normalized (strip + _NAME_MAX truncation) BEFORE the
    case-insensitive match, or two >60-char basenames differing only past
    the cut would create duplicate definitions with identical names."""

    async def test_long_basenames_reuse_one_definition(self, patch_save_slot):
        from kiro_crew.dashboard.chat_auto_tag import _NAME_MAX

        state = _make_state()
        base = "x" * _NAME_MAX
        slot_a = _make_slot(project=f"/repos/{base}AAAA")
        slot_b = _make_slot(project=f"/repos/{base}BBBB")

        await maybe_auto_tag(state, slot_a)
        await maybe_auto_tag(state, slot_b)

        assert len(state._tags) == 1  # single definition, no duplicate
        assert state._tags[0]["name"] == base
        assert slot_a.tags == slot_b.tags == [state._tags[0]["id"]]


# ── Topic tags (optional model pass) ─────────────────────────────────────────


def _topic_slot(project="/x/repos/MyRepo", tags=None, message="Why does the build fail?"):
    slot = _make_slot(project=project, tags=tags)
    slot.messages = [{"role": "user", "content": message}] if message else []
    slot._app = None
    return slot


@pytest.fixture
def topic_model(monkeypatch):
    """Patch the config gate and the background one-liner; record each call."""
    calls: list[dict] = []
    box = {"enabled": True, "reply": "debugging\ncode review"}

    def _load():
        return SimpleNamespace(dashboard=SimpleNamespace(topic_tags_enabled=box["enabled"]))

    async def _oneliner(_sessions, prompt, **kw):
        calls.append({"prompt": prompt, **kw})
        return box["reply"]

    monkeypatch.setattr("kiro_crew.dashboard.chat_auto_tag.KiroCrewConfig.load", _load)
    monkeypatch.setattr("kiro_crew.dashboard.chat_auto_tag.run_bg_oneliner", _oneliner)
    # Protected grants: a healthy store with no rows unless a test adds them.
    from kiro_crew.dashboard.chat_tag_grants import GrantsSnapshot

    box["rows"] = {}
    box["reduced"] = None
    monkeypatch.setattr("kiro_crew.dashboard.chat_auto_tag.refresh_cache", lambda: None)
    monkeypatch.setattr(
        "kiro_crew.dashboard.chat_auto_tag.capture_grants_snapshot",
        lambda: GrantsSnapshot(None, box["reduced"], box["rows"]),
    )
    box["calls"] = calls
    return box


def _names(state, slot):
    by_id = {t["id"]: t["name"] for t in state._tags}
    return [by_id[i] for i in slot.tags]


def test_topic_tags_are_off_by_default():
    from kiro_crew.config.sections import DashboardConfig

    assert DashboardConfig().topic_tags_enabled is False


@pytest.mark.asyncio
class TestTopicTags:
    async def test_enabled_adds_topic_tags_through_the_background_session(
        self, patch_save_slot, topic_model
    ):
        state = _make_state()
        slot = _topic_slot()

        await maybe_auto_tag(state, slot)

        assert _names(state, slot) == ["MyRepo", "debugging", "code review"]
        assert len(topic_model["calls"]) == 1
        call = topic_model["calls"][0]
        assert call["sel_source"] == "chat_auto_tag"
        assert call["sel_session_key"] == "test-slot"
        assert "Why does the build fail?" in call["prompt"]

    async def test_disabled_makes_no_model_call(self, patch_save_slot, topic_model):
        topic_model["enabled"] = False
        state = _make_state()
        slot = _topic_slot()

        await maybe_auto_tag(state, slot)

        assert _names(state, slot) == ["MyRepo"]
        assert topic_model["calls"] == []

    async def test_cap_of_three_is_enforced_on_the_server(self, patch_save_slot, topic_model):
        # No project tag, so two slots of room are left by one existing tag; the
        # reply offers three names and only two may land.
        topic_model["reply"] = "debugging\noncall\ncode review"
        state = _make_state([{"id": "keep", "name": "keep", "status": False}])
        slot = _topic_slot(project="", tags=["keep"])

        await maybe_auto_tag(state, slot)

        assert len(slot.tags) == 3
        assert _names(state, slot) == ["keep", "debugging", "oncall"]
        assert "code review" not in [t["name"] for t in state._tags]

    async def test_full_session_skips_the_model_call(self, patch_save_slot, topic_model):
        existing = [{"id": f"t{i}", "name": f"t{i}", "status": False} for i in range(3)]
        state = _make_state(existing)
        slot = _topic_slot(project="", tags=["t0", "t1", "t2"])

        await maybe_auto_tag(state, slot)

        assert slot.tags == ["t0", "t1", "t2"]
        assert topic_model["calls"] == []

    async def test_prose_and_none_replies_add_nothing(self, patch_save_slot, topic_model):
        for reply in ("NONE", "Here are some tags: debugging, oncall.", ""):
            topic_model["reply"] = reply
            state = _make_state()
            slot = _topic_slot(project="")

            await maybe_auto_tag(state, slot)

            assert slot.tags == [], reply
            assert state._tags == [], reply

    async def test_list_markers_are_stripped_and_case_folded(self, patch_save_slot, topic_model):
        topic_model["reply"] = "1. Debugging\n- #Oncall"
        state = _make_state()
        slot = _topic_slot(project="")

        await maybe_auto_tag(state, slot)

        assert _names(state, slot) == ["debugging", "oncall"]

    async def test_status_tag_names_are_never_applied(self, patch_save_slot, topic_model):
        topic_model["reply"] = "review\ndebugging"
        state = _make_state([{"id": "st", "name": "Review", "status": True}])
        slot = _topic_slot(project="")

        await maybe_auto_tag(state, slot)

        assert "st" not in slot.tags
        assert _names(state, slot) == ["debugging"]

    async def test_a_status_tag_the_model_names_is_refused_in_the_audit_log(
        self, patch_save_slot, topic_model
    ):
        topic_model["reply"] = "review\ndebugging"
        topic_model["rows"] = {"st": ("add-only", True)}
        state = _make_state([{"id": "st", "name": "Review", "status": True}])
        slot = _topic_slot(project="")

        events: list[dict] = []
        with patch("kiro_crew.dashboard.chat_auto_tag.sel") as fake_sel:
            fake_sel.return_value.log_api_access.side_effect = lambda **kw: events.append(kw)
            await maybe_auto_tag(state, slot)

        assert "st" not in slot.tags
        by_tag = {e["resources"].rsplit("tag=", 1)[1]: e for e in events}
        assert by_tag["st"]["outcome"] == "denied"
        assert by_tag["st"]["error"] == "status_tag_requires_set_state"

    async def test_credentials_are_redacted_before_the_prompt(self, patch_save_slot, topic_model):
        secret = github_classic(seed=58)
        state = _make_state()
        slot = _topic_slot(message=f"my key is {secret} please help")

        await maybe_auto_tag(state, slot)

        assert secret not in topic_model["calls"][0]["prompt"]

    async def test_credential_in_the_reply_is_never_stored(self, patch_save_slot, topic_model):
        # Mixed-case key shape: the redactor must see it before any case folding.
        topic_model["reply"] = "Qh4Tm2Vx9KpRc" + "Z8Nw3HdJf1Lb5Gs0Ye9Ua2WkEQR" + "\ndebugging"
        state = _make_state()
        slot = _topic_slot(project="")

        await maybe_auto_tag(state, slot)

        assert _names(state, slot) == ["debugging"]
        assert all("wjalrxutnfemi" not in t["name"].lower() for t in state._tags)

    async def test_a_tag_the_owner_kept_is_never_applied(self, patch_save_slot, topic_model):
        topic_model["reply"] = "reviewed\ndebugging"
        topic_model["rows"] = {"kept": ("none", False), "open": ("add-only", False)}
        state = _make_state(
            [
                {"id": "kept", "name": "reviewed", "status": False},
                {"id": "open", "name": "debugging", "status": False},
            ]
        )
        slot = _topic_slot(project="")

        events: list[dict] = []
        with patch("kiro_crew.dashboard.chat_auto_tag.sel") as fake_sel:
            fake_sel.return_value.log_api_access.side_effect = lambda **kw: events.append(kw)
            await maybe_auto_tag(state, slot)

        assert slot.tags == ["open"]
        # Both grant decisions reach the audit log, the refusal with its reason.
        by_tag = {e["resources"].rsplit("tag=", 1)[1]: e for e in events}
        assert by_tag["kept"]["outcome"] == "denied"
        assert by_tag["kept"]["error"] == "tag_policy_denied"
        assert by_tag["open"]["outcome"] == "success"

    async def test_no_new_tag_is_minted_while_grants_are_reduced(
        self, patch_save_slot, topic_model
    ):
        topic_model["reduced"] = "quarantined"
        state = _make_state()
        slot = _topic_slot()

        await maybe_auto_tag(state, slot)

        # The project tag is not model-chosen and is not gated; topic tags are.
        assert _names(state, slot) == ["MyRepo"]

    async def test_a_send_during_the_model_call_starts_no_second_call(
        self, patch_save_slot, topic_model, monkeypatch
    ):
        entered = asyncio.Event()
        gate = asyncio.Event()

        async def _slow(_sessions, prompt, **_kw):
            topic_model["calls"].append({"prompt": prompt})
            entered.set()
            await gate.wait()
            return "debugging"

        monkeypatch.setattr("kiro_crew.dashboard.chat_auto_tag.run_bg_oneliner", _slow)
        state = _make_state()
        slot = _topic_slot(project="")

        first = asyncio.create_task(maybe_auto_tag(state, slot))
        try:
            # The first attempt is parked inside the model call before the second send.
            await await_until(entered, what="the first attempt entering the model call")
            await maybe_auto_tag(state, slot)
        finally:
            gate.set()
        await await_until(first, what="the first attempt finishing")

        assert len(topic_model["calls"]) == 1
        assert _names(state, slot) == ["debugging"]

    async def test_grants_are_read_while_holding_the_tags_lock(
        self, patch_save_slot, topic_model, monkeypatch
    ):
        # An owner's grant change holds this lock, so a read under it cannot see
        # a grant that change has already replaced.
        from kiro_crew.dashboard.chat_tag_grants import GrantsSnapshot
        from kiro_crew.dashboard.chat_tags import _tags_write_lock

        state = _make_state()
        held: list[bool] = []

        def _snap():
            held.append(_tags_write_lock(state).locked())
            return GrantsSnapshot(None, None, {})

        monkeypatch.setattr("kiro_crew.dashboard.chat_auto_tag.capture_grants_snapshot", _snap)
        slot = _topic_slot(project="")

        await maybe_auto_tag(state, slot)

        assert held == [True]
        assert _names(state, slot) == ["debugging", "code review"]

    async def test_a_rebound_slot_gets_no_tags_from_the_old_message(
        self, patch_save_slot, topic_model, monkeypatch
    ):
        keys = {"k": "dashboard:test-slot"}
        monkeypatch.setattr(
            "kiro_crew.dashboard.chat_auto_tag.slot_history_key", lambda _slot: keys["k"]
        )

        async def _rebinding(_sessions, _prompt, **_kw):
            keys["k"] = "cron:job-1"  # the slot is rebound while the model call runs
            return "debugging"

        monkeypatch.setattr("kiro_crew.dashboard.chat_auto_tag.run_bg_oneliner", _rebinding)
        state = _make_state()
        slot = _topic_slot(project="")

        await maybe_auto_tag(state, slot)

        assert slot.tags == []
        assert state._tags == []
        patch_save_slot.assert_not_awaited()

    async def test_a_credential_across_the_cut_is_still_redacted(
        self, patch_save_slot, topic_model
    ):
        from kiro_crew.dashboard.chat_auto_tag import _TOPIC_MESSAGE_CHARS

        key = github_classic(seed=59)
        pad = "x " * ((_TOPIC_MESSAGE_CHARS - 8) // 2)
        state = _make_state()
        slot = _topic_slot(project="", message=pad + key + " tail")

        await maybe_auto_tag(state, slot)

        prompt = topic_model["calls"][0]["prompt"]
        assert key[:8] not in prompt

    async def test_a_protected_workflow_state_is_never_applied(self, patch_save_slot, topic_model):
        # tags.json says "not a status", but the protected row says it is one.
        topic_model["reply"] = "done\ndebugging"
        topic_model["rows"] = {"done": ("add-remove", True)}
        state = _make_state([{"id": "done", "name": "done", "status": False}])
        slot = _topic_slot(project="")

        await maybe_auto_tag(state, slot)

        assert "done" not in slot.tags
        assert _names(state, slot) == ["debugging"]

    async def test_only_a_session_with_one_user_turn_is_tagged(self, patch_save_slot, topic_model):
        # A resumed session whose once-flag was never saved: no second paid call.
        state = _make_state()
        slot = _topic_slot(project="")
        slot.messages = [
            {"role": "user", "content": "first"},
            {"role": "assistant", "content": "reply"},
            {"role": "user", "content": "second"},
        ]

        await maybe_auto_tag(state, slot)

        assert topic_model["calls"] == []
        assert slot.tags == []

    async def test_the_transcript_is_pinned_before_the_project_tag_write(
        self, patch_save_slot, topic_model, monkeypatch
    ):
        keys = {"k": "dashboard:test-slot"}
        monkeypatch.setattr(
            "kiro_crew.dashboard.chat_auto_tag.slot_history_key", lambda _slot: keys["k"]
        )

        async def _rebinding_load():
            keys["k"] = "cron:job-1"  # rebound during the config read
            return True

        monkeypatch.setattr(
            "kiro_crew.dashboard.chat_auto_tag._topic_tags_enabled", _rebinding_load
        )
        state = _make_state()
        slot = _topic_slot(project="")

        await maybe_auto_tag(state, slot)

        assert slot.tags == []
        patch_save_slot.assert_not_awaited()

    async def test_model_failure_keeps_the_project_tag(self, patch_save_slot, monkeypatch):
        async def _boom(*_a, **_kw):
            raise RuntimeError("model unavailable")

        monkeypatch.setattr(
            "kiro_crew.dashboard.chat_auto_tag.KiroCrewConfig.load",
            lambda: SimpleNamespace(dashboard=SimpleNamespace(topic_tags_enabled=True)),
        )
        monkeypatch.setattr("kiro_crew.dashboard.chat_auto_tag.run_bg_oneliner", _boom)
        state = _make_state()
        slot = _topic_slot()

        await maybe_auto_tag(state, slot)

        assert _names(state, slot) == ["MyRepo"]
        assert slot._auto_tagged is True

    async def test_project_tags_off_creates_and_adds_no_project_tag(
        self, patch_save_slot, topic_model, monkeypatch
    ):
        monkeypatch.setattr(
            "kiro_crew.dashboard.chat_auto_tag.KiroCrewConfig.load",
            lambda: SimpleNamespace(
                dashboard=SimpleNamespace(project_tags_enabled=False, topic_tags_enabled=True)
            ),
        )
        state = _make_state()
        slot = _topic_slot()

        await maybe_auto_tag(state, slot)

        assert "MyRepo" not in [t["name"] for t in state._tags]
        assert _names(state, slot) == ["debugging", "code review"]

    async def test_a_rebind_during_the_project_flag_read_writes_no_project_tag(
        self, patch_save_slot, topic_model, monkeypatch
    ):
        keys = {"k": "dashboard:test-slot"}
        monkeypatch.setattr(
            "kiro_crew.dashboard.chat_auto_tag.slot_history_key", lambda _slot: keys["k"]
        )

        async def _rebinding_flag(_name, _default):
            keys["k"] = "cron:job-1"  # rebound during the config read
            return True

        monkeypatch.setattr("kiro_crew.dashboard.chat_auto_tag._dashboard_flag", _rebinding_flag)
        state = _make_state()
        slot = _topic_slot()

        await maybe_auto_tag(state, slot)

        assert slot.tags == []
        patch_save_slot.assert_not_awaited()


@pytest.mark.asyncio
class TestTopicTagsUiLanguage:
    """Topic tags render beside chrome in ``dashboard.language``."""

    @staticmethod
    def _configure(monkeypatch, language):
        """Serve a config that enables topic tags and carries ``language``."""

        def _load():
            dashboard = SimpleNamespace(topic_tags_enabled=True, language=language)
            return SimpleNamespace(dashboard=dashboard)

        monkeypatch.setattr("kiro_crew.dashboard.chat_auto_tag.KiroCrewConfig.load", _load)

    async def test_prompt_names_the_ui_language(self, patch_save_slot, topic_model, monkeypatch):
        self._configure(monkeypatch, "zh-CN")
        state = _make_state()
        slot = _topic_slot()

        await maybe_auto_tag(state, slot)

        [call] = topic_model["calls"]
        prompt = call["prompt"]
        assert "BCP-47 tag zh-CN" in prompt
        assert "Why does the build fail?" in prompt
        assert "{language}" not in prompt

    async def test_the_none_control_word_stays_literal_under_a_ui_language(
        self, patch_save_slot, topic_model, monkeypatch
    ):
        # A translated NONE would be stored as a tag (``_parse_topic_tags`` only drops
        # the ASCII word), so the language line has to pin it.
        self._configure(monkeypatch, "zh-CN")
        state = _make_state()
        slot = _topic_slot()

        await maybe_auto_tag(state, slot)

        [call] = topic_model["calls"]
        assert "NONE is a control word, not a tag" in call["prompt"]
        assert "reply with the literal ASCII NONE" in call["prompt"]

    @pytest.mark.parametrize("language", ["", "ar"])
    async def test_prompt_has_no_language_line_without_a_usable_ui_language(
        self, patch_save_slot, topic_model, monkeypatch, language
    ):
        # "" is the follow-the-browser sentinel; "ar" names no shipped catalog.
        self._configure(monkeypatch, language)
        state = _make_state()
        slot = _topic_slot()

        await maybe_auto_tag(state, slot)

        [call] = topic_model["calls"]
        prompt = call["prompt"]
        assert "BCP-47" not in prompt and "{language}" not in prompt
        assert prompt.endswith("Reply with exactly NONE when the topic is unclear.\n")

    async def test_a_config_that_cannot_answer_the_ui_language_still_tags(
        self, patch_save_slot, topic_model
    ):
        # The fixture's config has no ``language``: the lookup fails soft to "".
        state = _make_state()
        slot = _topic_slot()

        await maybe_auto_tag(state, slot)

        [call] = topic_model["calls"]
        assert "BCP-47" not in call["prompt"]
        assert _names(state, slot) == ["MyRepo", "debugging", "code review"]

    async def test_ui_language_is_read_off_the_event_loop(
        self, patch_save_slot, topic_model, monkeypatch
    ):
        # ``patch_save_slot`` runs ``asyncio.to_thread`` inline, so the dispatch itself is
        # what is observable here: the lookup must go through it, never be called on the loop.
        self._configure(monkeypatch, "zh-CN")
        dispatched = []

        async def _inline_to_thread(fn, *args, **kwargs):
            dispatched.append(fn)
            return fn(*args, **kwargs)

        state = _make_state()
        slot = _topic_slot()

        # Scoped to the call, not to the test: ``patch_save_slot`` already holds
        # this attribute, and an outer patch that unwinds after the fixture
        # would leave the fixture's mock installed for every later test.
        with patch("kiro_crew.dashboard.chat_auto_tag.asyncio.to_thread", _inline_to_thread):
            await maybe_auto_tag(state, slot)

        assert chat_auto_tag._ui_language in dispatched
