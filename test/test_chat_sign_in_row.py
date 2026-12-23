"""What a runner chat's signed-out error row carries (``dashboard.chat_turn.sign_in_row``).

The claims: a chat on a connected server's runner (a pool or a shared folder) gets the
server's id and name, the ``sign_in_required`` kind whatever kind the error gave it, and
prose that sends the person to share again rather than to a terminal here, for Claude
Code's own signed-out words too; every other row, a chat's on this machine included, is
untouched.
"""

from __future__ import annotations

from typing import Optional

import pytest

from kiro_crew.dashboard.chat_turn import sign_in_row as mod
from kiro_crew.dashboard.chat_utils_injected_rows import (
    AUTH_REQUIRED_KIND,
    KIRO_CLI_SIGN_IN_KIND,
    SIGN_IN_REQUIRED_KIND,
)

SERVER = "ps-0123456789ab"


class _Choices:
    def __init__(self, choice: Optional[str]) -> None:
        self.choice = choice

    def resolve_choice(self, session_key: str) -> Optional[tuple[str, str, str]]:
        if self.choice is None:
            return None
        return (self.choice, session_key, "connected_server_pool")


@pytest.fixture
def placed(monkeypatch: pytest.MonkeyPatch):
    """Set the chat's environment choice and harness; the server store knows one server."""
    import kiro_crew.session_environment as se
    from kiro_crew.connected_servers import store

    holder: dict[str, object] = {"choice": None, "harness": "claude"}
    monkeypatch.setattr(se, "_choices", lambda: _Choices(holder["choice"]))  # type: ignore[arg-type]
    monkeypatch.setattr(
        store, "server", lambda sid: {"id": sid, "name": "Team box"} if sid == SERVER else None
    )
    # The chat_turn owners share chat_runner's namespace (``chat_turn.compose``).
    from kiro_crew.dashboard import chat_runner

    monkeypatch.setattr(chat_runner, "chat_harness", lambda key: holder["harness"])
    return holder


@pytest.mark.parametrize("kind", [SIGN_IN_REQUIRED_KIND, AUTH_REQUIRED_KIND, KIRO_CLI_SIGN_IN_KIND])
def test_a_chat_on_this_machine_keeps_its_row(placed, kind: str) -> None:
    said = ("OAuth token has expired", {"kind": kind, "notice": "x"})
    assert mod.sign_in_row("dash:1", *said) == said
    assert mod.sign_in_row("dash:1", "Please run /login", None) == ("Please run /login", None)


@pytest.mark.parametrize(
    "choice", [f"{SERVER}_p-pool1", f"{SERVER}_g-abcdefghijklmnop"], ids=["pool", "group"]
)
@pytest.mark.parametrize("kind", [SIGN_IN_REQUIRED_KIND, AUTH_REQUIRED_KIND, KIRO_CLI_SIGN_IN_KIND])
def test_a_runner_chat_is_signed_in_through_its_server(placed, choice: str, kind: str) -> None:
    placed["choice"] = choice
    text, meta = mod.sign_in_row(
        "dash:1", "Run claude in a terminal on the gateway host.", {"kind": kind, "notice": "x"}
    )
    assert meta == {
        "kind": SIGN_IN_REQUIRED_KIND,
        "server": SERVER,
        "serverName": "Team box",
        "harness": "claude",
    }
    assert "gateway host" not in text
    assert "Team box" in text and "share the sign-in with Team box" in text
    # Never signed in there reads the same to the harness: the row must not guess.
    assert "expired" not in text and "revoked" not in text


def test_other_rows_and_other_environments_are_untouched(placed) -> None:
    placed["choice"] = f"{SERVER}_p-pool1"
    assert mod.sign_in_row("dash:1", "boom", {"kind": "usage_limit"}) == (
        "boom",
        {"kind": "usage_limit"},
    )
    assert mod.sign_in_row("dash:1", "boom", None) == ("boom", None)
    placed["choice"] = "my-coder-profile"
    _, meta = mod.sign_in_row("dash:1", "x", {"kind": SIGN_IN_REQUIRED_KIND})
    assert meta is not None and "server" not in meta


@pytest.mark.parametrize(
    "said",
    [
        "API Error: 401 OAuth token has expired. Please obtain a new token.",
        "OAuth token has been revoked",
        "Invalid API key · Please run /login",
    ],
)
def test_claude_codes_signed_out_words_are_a_sign_in_stop_on_a_runner(placed, said: str) -> None:
    placed["choice"] = f"{SERVER}_p-pool1"
    _, meta = mod.sign_in_row("dash:1", said, None)
    assert meta is not None and (meta["kind"], meta["server"]) == (SIGN_IN_REQUIRED_KIND, SERVER)
    # A row that already says what it is stays that.
    assert mod.sign_in_row("dash:1", said, {"kind": "usage_limit"})[0] == said


def test_a_row_is_still_written_when_the_chats_place_cannot_be_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import kiro_crew.session_environment as se
    from kiro_crew.config import loader
    from kiro_crew.connected_servers import store

    def broken(*_args: object, **_kwargs: object) -> object:
        raise OSError("the disk went away")

    monkeypatch.setattr(se, "_choices", lambda: _Choices(f"{SERVER}_p-pool1"))
    assert mod.chat_harness("dashboard:1") is not None
    # The server's name is not known: its id still lets the person share again.
    monkeypatch.setattr(store, "server", broken)
    assert mod.runner_server("dashboard:1") == (SERVER, SERVER)
    monkeypatch.setattr(se, "_choices", broken)
    assert mod.runner_server("dashboard:1") is None
    monkeypatch.setattr(loader.KiroCrewConfig, "load", broken)
    assert mod.chat_harness("dashboard:1") is None
