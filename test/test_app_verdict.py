"""One function says whether an app may run, and asks the questions in the order boot does."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from kiro_crew.apps import verdict
from kiro_crew.apps.execution import UnreadDenial
from kiro_crew.apps.verdict import AppRefusal, app_refusal


@pytest.fixture
def asked(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """Each question's answer, by name; what it was asked with goes to ``calls``."""
    state: dict[str, Any] = {"governance": None, "admission": None, "execution": None, "calls": []}

    def _question(name: str) -> Any:
        def _ask(app: str, **said: Any) -> str | None:
            state["calls"].append((name, app, said))
            if isinstance(state[name], Exception):
                raise state[name]
            return state[name]

        return _ask

    monkeypatch.setattr("kiro_crew.apps.manager._app_activation_denied", _question("governance"))
    monkeypatch.setattr("kiro_crew.apps.manager.get_app_manifest", lambda _app: "the manifest")
    monkeypatch.setattr("kiro_crew.apps.admission.app_admission_denied", _question("admission"))
    monkeypatch.setattr("kiro_crew.apps.execution.app_execution_denied", _question("execution"))
    monkeypatch.setattr("kiro_crew.apps.execution.shipped_builtin_app_root", lambda _app: None)
    return state


def _asked(state: dict[str, Any]) -> list[str]:
    return [name for name, _app, _said in state["calls"]]


def test_an_app_nothing_refuses_is_asked_all_three(asked: dict[str, Any]) -> None:
    assert app_refusal("notes", action="boot", origin="local", execution_action="register") is None
    assert asked["calls"] == [
        ("governance", "notes", {"fail_closed": False}),
        ("admission", "notes", {"manifest": "the manifest", "action": "boot"}),
        (
            "execution",
            "notes",
            {"action": "register", "app_root": None, "caller": "gateway", "admitted": None},
        ),
    ]


@pytest.mark.parametrize("refuses", ["governance", "admission", "execution"])
def test_the_first_refusal_is_the_answer(asked: dict[str, Any], refuses: str) -> None:
    asked[refuses] = "not allowed"
    refusal = app_refusal("notes", action="boot", origin="local", execution_action="register")
    assert refusal == AppRefusal("not allowed", refuses)
    assert _asked(asked)[-1] == refuses


@pytest.mark.parametrize("breaks", ["governance", "admission", "execution"])
def test_a_question_that_raises_refuses(asked: dict[str, Any], breaks: str) -> None:
    asked[breaks] = OSError("policy unreadable")
    refusal = app_refusal("notes", action="boot", origin="local", execution_action="register")
    assert refusal == AppRefusal(
        f"{breaks} re-vet error: policy unreadable", breaks, asked[breaks], unread=True
    )


@pytest.mark.parametrize("refuses", ["governance", "admission", "execution"])
def test_a_refusal_made_by_a_failed_read_says_so(asked: dict[str, Any], refuses: str) -> None:
    """Whoever removes the app's agent files because of it copies them first."""
    asked[refuses] = UnreadDenial("not trusted")
    refusal = app_refusal("notes", action="boot", origin="local", execution_action="register")
    assert refusal == AppRefusal("not trusted", refuses, unread=True)


def test_an_admission_refusal_without_a_manifest_is_a_failed_read(
    asked: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("kiro_crew.apps.manager.get_app_manifest", lambda _name: None)
    asked["admission"] = "unsigned"
    refusal = app_refusal("notes", action="boot", origin="local")
    assert refusal == AppRefusal("unsigned", "admission", unread=True)


@pytest.fixture
def ships(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "kiro_crew.apps.execution.shipped_builtin_app_root", lambda _app: Path("/shipped")
    )


def test_a_built_in_skips_admission_and_nothing_else(asked: dict[str, Any], ships: None) -> None:
    asked["admission"] = "unsigned"
    assert app_refusal("notes", action="boot", origin="builtin", execution_action="use") is None
    assert _asked(asked) == ["governance", "execution"]


def test_a_record_that_says_built_in_is_not_enough(asked: dict[str, Any]) -> None:
    """No copy of it ships here, so admission is asked as for any other app."""
    asked["admission"] = "unsigned"
    refusal = app_refusal("notes", action="boot", origin="builtin")
    assert refusal == AppRefusal("unsigned", "admission")


@pytest.mark.parametrize("origin, skips", [("builtin", True), ("local", False), (None, False)])
def test_whether_it_is_built_in_is_read_from_the_record_when_not_said(
    asked: dict[str, Any],
    ships: None,
    monkeypatch: pytest.MonkeyPatch,
    origin: str | None,
    skips: bool,
) -> None:
    record = None if origin is None else type("Record", (), {"origin": origin})()
    monkeypatch.setattr("kiro_crew.apps.manager._read_installed", lambda _app: record)
    assert app_refusal("notes", action="restart") is None
    assert ("admission" not in _asked(asked)) is skips


def test_a_caller_that_asks_execution_itself_is_not_asked_for(asked: dict[str, Any]) -> None:
    asked["execution"] = "not trusted"
    assert app_refusal("notes", action="restart", origin="local", strict=True) is None
    assert asked["calls"][0] == ("governance", "notes", {"fail_closed": True})
    assert "execution" not in _asked(asked)


def test_every_place_that_vets_a_start_asks_this_function() -> None:
    """A copy of the questions in one of them is how the answers drift apart."""
    from kiro_crew.apps import adopted_seams
    from kiro_crew.apps.backend_runtime import restart, startup

    assert startup.app_refusal is restart.app_refusal is verdict.app_refusal
    for module in (startup, restart, adopted_seams):
        for question in ("_app_activation_denied", "app_admission_denied"):
            assert not hasattr(module, question), f"{module.__name__} asks {question} itself"
