"""Tests for the first-message project suggestion (chat_project_suggest)."""

from __future__ import annotations

import asyncio
import os
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from kiro_crew.dashboard import chat_project_suggest as ps


def _repo(root, *parts: str) -> str:
    path = root.joinpath(*parts)
    (path / ".git").mkdir(parents=True)
    return os.path.realpath(path)


@pytest.fixture
def tree(tmp_path):
    workspace = tmp_path / "ws"
    workspace.mkdir()
    app = _repo(tmp_path, "repos", "app")
    (tmp_path / "repos" / "app" / "src" / "lib").mkdir(parents=True)
    (tmp_path / "plain").mkdir()
    return SimpleNamespace(root=tmp_path, ws=os.path.realpath(workspace), app=app)


# ── _path_candidates ────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "message,expected",
    [
        ("work in /r/app please", ["/r/app"]),
        ("look at `~/repos/app`.", ["~/repos/app"]),
        ("see ./app, then ../lib", ["./app", "../lib"]),
        ('fix "repos/app"!', ["repos/app"]),
        ("open https://example.com/x and /r/y", ["/r/y"]),
        ("no path here", []),
    ],
)
def test_path_candidates(message, expected) -> None:
    assert ps._path_candidates(message) == expected


# ── _pick ───────────────────────────────────────────────────────────────────


def test_absolute_path(tree) -> None:
    assert ps._pick(f"work in {tree.app}", tree.ws, []) == tree.app


def test_home_path(tree, monkeypatch) -> None:
    monkeypatch.setenv("HOME", str(tree.root))
    assert ps._pick("work in ~/repos/app", tree.ws, []) == tree.app


def test_relative_path_resolves_against_current_project(tree) -> None:
    base = os.path.realpath(tree.root / "repos")
    assert ps._pick("fix app/src please", base, []) == tree.app
    assert ps._pick("fix ./app", base, []) == tree.app


def test_subfolder_suggests_repo_root(tree) -> None:
    assert ps._pick(f"bug in {tree.app}/src/lib", tree.ws, []) == tree.app


def test_non_git_and_missing_give_nothing(tree) -> None:
    assert ps._pick(f"see {tree.root}/plain", tree.ws, []) == ""
    assert ps._pick(f"see {tree.root}/missing", tree.ws, []) == ""


def test_current_project_is_not_suggested(tree) -> None:
    assert ps._pick(f"stay in {tree.app}", tree.app, []) == ""


def test_sensitive_gives_nothing(tree) -> None:
    def probe(raw):
        resolved = os.path.realpath(raw)
        return resolved, os.path.isdir(resolved), True

    with patch("kiro_crew.dashboard.chat_handlers.probe_project_dir", probe):
        assert ps._pick(f"work in {tree.app}", tree.ws, []) == ""


def test_unc_is_refused_before_any_probe(tree) -> None:
    probed: list[str] = []

    def probe(raw):
        probed.append(raw)
        return None

    with (
        patch("kiro_crew.hook_runtime.windows_paths.unc_root_refused", lambda _raw: True),
        patch("kiro_crew.dashboard.chat_handlers.probe_project_dir", probe),
    ):
        assert ps._pick("work in //host/share/app", tree.ws, [tree.app]) == ""
    assert probed == []


def test_unique_known_basename(tree) -> None:
    assert ps._pick("let's fix the app build", tree.ws, [tree.app]) == tree.app


def test_two_repos_with_same_basename_are_ambiguous(tree) -> None:
    other = _repo(tree.root, "other", "app")
    assert ps._pick("fix app", tree.ws, [tree.app, other]) == ""


def test_two_words_naming_two_projects_are_ambiguous(tree) -> None:
    lib = _repo(tree.root, "repos", "libx")
    assert ps._pick("move app code into libx", tree.ws, [tree.app, lib]) == ""


def test_known_subfolder_of_a_repo_is_not_suggested(tree) -> None:
    sub = os.path.realpath(tree.root / "repos" / "app" / "src")
    assert ps._pick("edit src", tree.ws, [sub]) == ""


# ── schedule / maybe_suggest_project ────────────────────────────────────────


class _Slot:
    def __init__(self, project: str, **kw):
        self.key = "dashboard_chat-1"
        self.project = project
        self._project_suggest_from = kw.get("birth", project)
        self._project_picked = kw.get("picked", False)
        self.messages = kw.get("messages", [{"role": "user", "content": "x"}])
        self.memory_mode = kw.get("memory_mode", "persistent")

    @property
    def blocks_reads(self) -> bool:
        return self.memory_mode == "temporary"


def _state(slot):
    sent: list[tuple[str, dict]] = []

    async def deliver(msg_type, data):
        sent.append((msg_type, data))
        return 1

    state = SimpleNamespace(
        _slots={slot.key: slot},
        _folders=[],
        _background_tasks=set(),
        deliver_ws_host_owners=deliver,
    )
    return state, sent


def _run(state, slot, message, *, enabled=True, auto_apply=False, known=()):
    cfg = SimpleNamespace(
        dashboard=SimpleNamespace(
            project_suggestions_enabled=enabled, project_suggestions_auto_apply=auto_apply
        )
    )

    async def go():
        ps.schedule_project_suggestion(state, slot, message)
        await asyncio.gather(*list(state._background_tasks))

    with (
        patch.object(ps.KiroCrewConfig, "load", staticmethod(lambda: cfg)),
        patch.object(ps, "slot_history_key", lambda s: s.key),
        patch(
            "kiro_crew.dashboard.file_api.project_dirs._known_project_dirs",
            lambda snap: [*snap, *known],
        ),
    ):
        asyncio.run(go())


def test_sends_one_card_and_spends_the_shot(tree) -> None:
    slot = _Slot(tree.ws)
    state, sent = _state(slot)
    _run(state, slot, f"work in {tree.app}")
    assert [t for t, _ in sent] == ["slot_project_suggestion"]
    payload = sent[0][1]
    assert payload["path"] == tree.app
    assert payload["previous"] == tree.ws
    assert payload["applied"] is False
    assert slot._project_suggest_from == ""
    sent.clear()
    _run(state, slot, f"work in {tree.app}")
    assert sent == []


def test_auto_apply_marks_the_card(tree) -> None:
    slot = _Slot(tree.ws)
    state, sent = _state(slot)
    _run(state, slot, f"work in {tree.app}", auto_apply=True)
    assert sent[0][1]["applied"] is True


@pytest.mark.parametrize(
    "kw",
    [
        {"picked": True},
        {"birth": ""},
        {"memory_mode": "temporary"},
        {"messages": [{"role": "user", "content": "a"}, {"role": "user", "content": "b"}]},
    ],
)
def test_guards_hold(tree, kw) -> None:
    slot = _Slot(tree.ws, **kw)
    state, sent = _state(slot)
    _run(state, slot, f"work in {tree.app}")
    assert sent == []


def test_setting_off_sends_nothing(tree) -> None:
    slot = _Slot(tree.ws)
    state, sent = _state(slot)
    _run(state, slot, f"work in {tree.app}", enabled=False)
    assert sent == [] and slot._project_suggest_from == ""


def test_project_moved_meanwhile_sends_nothing(tree) -> None:
    slot = _Slot(tree.ws)
    state, sent = _state(slot)
    real_pick = ps._pick

    def pick_then_move(*args):
        out = real_pick(*args)
        slot.project = "/elsewhere"
        return out

    with patch.object(ps, "_pick", pick_then_move):
        _run(state, slot, f"work in {tree.app}")
    assert sent == []


def test_name_match_uses_known_projects(tree) -> None:
    slot = _Slot(tree.ws)
    state, sent = _state(slot)
    _run(state, slot, "fix the app tests", known=[tree.app])
    assert sent and sent[0][1]["path"] == tree.app
