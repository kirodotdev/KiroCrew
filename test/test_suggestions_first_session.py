"""No suggestions by Crew before the first message, with the ``first_run_cards`` preview on.

``GET /api/suggestions`` then answers an empty list and asks no model, so the start
screen draws its first-run cards. The home is the test's own folder.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from aiohttp.test_utils import make_mocked_request

from kiro_crew import milestones, suggestions

_CONTEXT = "## Recent Sessions\n" + "- **An imported chat about the auth module** " * 3
_KEPT = [{"text": "Keep going", "kind": "code"}]
_FRESH = [{"text": "Fresh", "kind": "code"}]
_REAL_POLICY_PERMITS = milestones._policy_permits


@pytest.fixture(autouse=True)
def _home(tmp_path: Path, _floor_monkeypatch: pytest.MonkeyPatch) -> Path:
    _floor_monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    # No platform context is installed in a unit test; the policy test restores the check.
    _floor_monkeypatch.setattr(milestones, "_policy_permits", lambda: True)
    return tmp_path


@pytest.fixture
def prompts(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    asked: list[str] = []

    async def _fake_oneliner(_sessions, prompt, **_kw):
        asked.append(prompt)
        return json.dumps(_FRESH)

    monkeypatch.setattr(suggestions, "_build_context", lambda _state: _CONTEXT)
    monkeypatch.setattr(suggestions, "run_bg_oneliner", _fake_oneliner)
    return asked


def _configure(home: Path, *, preview: bool, language: str = "en") -> None:
    dashboard = {"language": language, "feature_previews": {"first_run_cards": preview}}
    (home / "config.json").write_text(json.dumps({"dashboard": dashboard}), encoding="utf-8")


def _sent(home: Path, count: int) -> None:
    counters = {"turns-sent": {"count": count, "first_seen": 1.0}}
    (home / "milestones.json").write_text(json.dumps({"counters": counters}), encoding="utf-8")


def _state_with_kept_set(language: str = "en") -> SimpleNamespace:
    state = SimpleNamespace(sessions=None, _background_tasks=set())
    cache = suggestions.get_suggestions_cache(state)
    cache.suggestions = list(_KEPT)
    cache.generated_at = suggestions.time.time()  # fresh, well inside the interval
    cache.language = language
    return state


async def _get(state: SimpleNamespace, query: str = "") -> dict:
    request = make_mocked_request("GET", f"/api/suggestions{query}", app={"state": state})
    return json.loads((await suggestions.api_suggestions(request)).text)


@pytest.mark.asyncio
@pytest.mark.parametrize("query", ["", "?force=1"], ids=["plain", "force"])
@pytest.mark.parametrize("count_file", [False, True], ids=["no-file", "count-0"])
async def test_before_a_message_the_answer_is_empty_and_no_model_is_asked(
    _home: Path, prompts: list[str], query: str, count_file: bool
) -> None:
    _configure(_home, preview=True, language="de")
    if count_file:
        _sent(_home, 0)
    state = _state_with_kept_set("en")  # a set kept from before, in another language
    cache = suggestions.get_suggestions_cache(state)
    kept = (list(cache.suggestions), cache.generated_at, cache.language)

    body = await _get(state, query)

    assert body == {
        "suggestions": [],
        "generated_at": 0.0,
        "language": "de",
        "language_changed": False,
        "stale": True,
    }
    assert prompts == []
    # The kept set is neither served nor dropped, and no refresh was started.
    assert (cache.suggestions, cache.generated_at, cache.language) == kept
    assert cache._task is None


@pytest.mark.asyncio
async def test_after_one_message_the_route_answers_as_before(
    _home: Path, prompts: list[str]
) -> None:
    _configure(_home, preview=True)
    _sent(_home, 1)
    state = _state_with_kept_set()

    body = await _get(state)
    assert (body["suggestions"], body["language"], body["stale"]) == (_KEPT, "en", False)
    assert prompts == []

    body = await _get(state, "?force=1")
    assert body["suggestions"] == _FRESH
    assert len(prompts) == 1


@pytest.mark.asyncio
async def test_a_first_generation_runs_after_one_message(_home: Path, prompts: list[str]) -> None:
    _configure(_home, preview=True)
    _sent(_home, 1)

    body = await _get(SimpleNamespace(sessions=None, _background_tasks=set()))

    assert body["suggestions"] == _FRESH
    assert len(prompts) == 1


@pytest.mark.asyncio
async def test_with_the_preview_off_the_route_answers_as_before(
    _home: Path, prompts: list[str]
) -> None:
    _configure(_home, preview=False)

    assert (await _get(_state_with_kept_set()))["suggestions"] == _KEPT
    body = await _get(SimpleNamespace(sessions=None, _background_tasks=set()))
    assert body["suggestions"] == _FRESH
    assert len(prompts) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("content", ["{not json", "[]"], ids=["damaged", "not-an-object"])
async def test_a_count_that_cannot_be_read_answers_as_before(
    _home: Path, prompts: list[str], content: str
) -> None:
    _configure(_home, preview=True)
    (_home / "milestones.json").write_text(content, encoding="utf-8")

    assert milestones.no_message_sent_yet() is False
    assert (await _get(_state_with_kept_set()))["suggestions"] == _KEPT
    assert (await _get(_state_with_kept_set(), "?force=1"))["suggestions"] == _FRESH
    assert len(prompts) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("installed", [True, False], ids=["policy-denies", "no-context"])
async def test_a_count_off_by_policy_answers_as_before(
    _home: Path, prompts: list[str], monkeypatch: pytest.MonkeyPatch, installed: bool
) -> None:
    _configure(_home, preview=True)
    context = object() if installed else None
    monkeypatch.setattr(milestones, "_policy_permits", _REAL_POLICY_PERMITS)
    monkeypatch.setattr("kiro_crew.platform.context.installed_context", lambda: context)
    monkeypatch.setattr("kiro_crew.edition_locks.policy_permits", lambda *_a, **_k: False)

    assert milestones.no_message_sent_yet() is False
    assert (await _get(_state_with_kept_set()))["suggestions"] == _KEPT
    assert (await _get(_state_with_kept_set(), "?force=1"))["suggestions"] == _FRESH
    assert len(prompts) == 1


def test_the_count_of_a_sent_message_ends_the_first_session(
    _home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(milestones, "_probe", lambda _signal: False)
    _configure(_home, preview=True)
    assert milestones.no_message_sent_yet() is True
    assert suggestions._first_session() is True

    milestones.record("turns-sent")  # no event loop here: written before it returns

    assert milestones.no_message_sent_yet() is False
    assert suggestions._first_session() is False
