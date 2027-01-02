"""No suggestions by Crew before the first message, with the ``first_run_cards`` preview on.

``GET /api/suggestions`` then answers an empty list and asks no model, so the start
screen draws its first-run cards. The home is the test's own folder.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from aiohttp.test_utils import make_mocked_request

from kiro_crew import milestones, suggestions
from kiro_crew.config.paths import data_home
from kiro_crew.dashboard.instance_pane_marker import PANE_RELAY_MARKER
from kiro_crew.github_runner import SetupError
from kiro_crew.remote_session import git_gateway
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

_CONTEXT = "## Recent Sessions\n" + "- **An imported chat about the auth module** " * 3
_KEPT = [{"text": "Keep going", "kind": "code"}]
_FRESH = [{"text": "Fresh", "kind": "code"}]
_REAL_POLICY_PERMITS = milestones._policy_permits
_REAL_WAIT_SECS = suggestions._GITHUB_WAIT_SECS


@pytest.fixture(autouse=True)
def _home(tmp_path: Path, _floor_monkeypatch: pytest.MonkeyPatch) -> Path:
    _floor_monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    # No platform context is installed in a unit test; the policy test restores the check.
    _floor_monkeypatch.setattr(milestones, "_policy_permits", lambda: True)
    return tmp_path


@pytest.fixture(autouse=True)
def gh(_floor_monkeypatch: pytest.MonkeyPatch) -> Mock:
    """The GitHub CLI's run: signed in, and no test starts the real one."""
    run = Mock(return_value=subprocess.CompletedProcess([], 0))
    runner = SimpleNamespace(resolve_gh=lambda **_: "/gh", run_gh=run, SetupError=SetupError)
    _floor_monkeypatch.setattr(suggestions, "github_runner", runner)
    # Neither a slow test host nor Windows' account lookup decides an answer here.
    _floor_monkeypatch.setattr(suggestions, "_GITHUB_WAIT_SECS", FALLBACK_TIMEOUT_SECS)
    _floor_monkeypatch.setattr(git_gateway, "lending_unverifiable", lambda: False)
    return run


@pytest.fixture
def prompts(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    asked: list[str] = []

    async def _fake_oneliner(_sessions, prompt, **_kw):
        asked.append(prompt)
        return json.dumps(_FRESH)

    monkeypatch.setattr(suggestions, "_build_context", lambda _state: _CONTEXT)
    monkeypatch.setattr(suggestions, "run_bg_oneliner", _fake_oneliner)
    return asked


def _configure(home: Path, *, preview: bool, language: str = "en", sandbox: str = "auto") -> None:
    dashboard = {"language": language, "feature_previews": {"first_run_cards": preview}}
    config = {"dashboard": dashboard, "agent": {"sandbox": sandbox}}
    (home / "config.json").write_text(json.dumps(config), encoding="utf-8")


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


async def _get(
    state: SimpleNamespace, query: str = "", *, user: str = "local-app", headers: dict | None = None
) -> dict:
    request = make_mocked_request(
        "GET", f"/api/suggestions{query}", headers=headers, app={"state": state}
    )
    request["user"], request["app"] = user, ""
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
        "github_signed_in": True,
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


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("preview", "served", "sandbox", "asked"),
    [
        (True, 2, "auto", True),
        (True, 3, "auto", False),
        (False, 2, "auto", False),
        (True, 2, "strict", False),
    ],
)
async def test_github_is_asked_only_while_the_code_card_can_show_and_an_agent_can_use_it(
    _home: Path, gh: Mock, preview: bool, served: int, sandbox: str, asked: bool
) -> None:
    _configure(_home, preview=preview, sandbox=sandbox)
    _sent(_home, 1)
    state = _state_with_kept_set()
    suggestions.get_suggestions_cache(state).suggestions = _KEPT * served

    assert (await _get(state))["github_signed_in"] is asked
    assert gh.call_count == asked


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "ends", [1, subprocess.TimeoutExpired("gh", 0.7), SetupError("no gh here")], ids=repr
)
async def test_no_sign_in_no_cli_and_no_answer_in_time_are_a_no(
    _home: Path, gh: Mock, ends: int | Exception
) -> None:
    gh.side_effect = [subprocess.CompletedProcess([], 1) if ends == 1 else ends]
    _configure(_home, preview=True)

    assert (await _get(_state_with_kept_set()))["github_signed_in"] is False


@pytest.mark.asyncio
async def test_an_expired_account_beside_the_active_one_hides_no_sign_in(
    _home: Path, gh: Mock
) -> None:
    # As the real CLI: `auth status` fails for any stored account, a request only for the active one.
    gh.side_effect = lambda argv, **_: subprocess.CompletedProcess(argv, int(argv[1] == "auth"))
    _configure(_home, preview=True)

    assert (await _get(_state_with_kept_set()))["github_signed_in"] is True
    assert gh.call_args.args[0] == ["/gh", "api", "user", "--hostname", "github.com", "--silent"]
    assert gh.call_args.kwargs["audit_source"] == "dashboard"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "caller",
    [{"user": "somebody"}, {"headers": {PANE_RELAY_MARKER: "1"}}],
    ids=["not-the-owner", "relayed-pane"],
)
async def test_the_hosts_sign_in_is_not_read_for_who_may_not_know_it(
    _home: Path, gh: Mock, caller: dict
) -> None:
    _configure(_home, preview=True)

    assert (await _get(_state_with_kept_set(), **caller))["github_signed_in"] is False
    assert gh.call_count == 0


@pytest.mark.asyncio
async def test_three_suggestions_for_another_language_leave_room_for_the_code_card(
    _home: Path, prompts: list[str]
) -> None:
    _configure(_home, preview=True, language="de")
    _sent(_home, 1)
    state = _state_with_kept_set("en")
    suggestions.get_suggestions_cache(state).suggestions = _KEPT * 3

    assert (await _get(state))["github_signed_in"] is True


@pytest.mark.asyncio
async def test_a_check_past_its_time_holds_no_ready_suggestion_back(
    _home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert _REAL_WAIT_SECS < 1  # the page draws its cards after one second
    # The limit is the whole check's, not the CLI's own: this CLI would say yes.
    monkeypatch.setattr(suggestions, "_GITHUB_WAIT_SECS", 0)
    _configure(_home, preview=True)
    _sent(_home, 1)

    body = await _get(_state_with_kept_set())

    assert (body["suggestions"], body["github_signed_in"]) == (_KEPT, False)


@pytest.mark.asyncio
async def test_the_check_keeps_the_home_of_its_request(
    _home: Path, gh: Mock, monkeypatch: pytest.MonkeyPatch
) -> None:
    homes: list[Path] = []

    def _move(*_a, **_kw):
        monkeypatch.setenv("KIROCREW_HOME", str(_home / "another"))
        homes.append(data_home())
        return subprocess.CompletedProcess([], 0)

    gh.side_effect = _move
    _configure(_home, preview=True)

    await _get(_state_with_kept_set())

    assert homes == [_home.resolve()]


@pytest.mark.asyncio
async def test_a_refresh_that_ends_during_the_check_takes_no_card_away(
    _home: Path, gh: Mock
) -> None:
    _configure(_home, preview=True)
    _sent(_home, 1)
    state = _state_with_kept_set()

    def _fail(*_a, **_kw):
        suggestions.get_suggestions_cache(state).suggestions = []
        return subprocess.CompletedProcess([], 0)

    gh.side_effect = _fail

    assert (await _get(state))["suggestions"] == _KEPT


@pytest.mark.asyncio
async def test_a_language_changed_during_the_check_is_the_answers(_home: Path, gh: Mock) -> None:
    def _change(*_a, **_kw):
        _configure(_home, preview=True, language="de")
        return subprocess.CompletedProcess([], 0)

    gh.side_effect = _change
    _configure(_home, preview=True)

    assert (await _get(_state_with_kept_set()))["language"] == "de"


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
