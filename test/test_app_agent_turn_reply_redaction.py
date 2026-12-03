"""``ctx.turns``: the reply an app's agent turn hands back has its credentials masked.

The model can repeat a secret it read (a file, a tool result) in its reply, and that
reply goes to the app's own code, which is never the owner alone. So ``run`` and
``run_oneshot`` pass the whole reply through the active credential policy under
``always_scan`` before returning it, whatever the owner's redaction setting. It is
``apps.app_redaction.redacted_for_app``, the one app-facing pass, which the ``gh``
seam's output takes too.

Every manager here is a recorder; ``stream_and_collect`` answers with a planted reply.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
import test_app_agent_turn_sdk as app_turns
from test_app_agent_turn_sdk import (  # noqa: F401 -- fixtures register by import
    _every_agent_is_the_apps_own,
    _every_key_is_a_new_conversation,
    _host_default,
    admitted,
)

import kiro_crew.platform as crew_platform
from kiro_crew import llm_helpers, redaction_seams, security
from kiro_crew.apps.app_redaction import redacted_for_app
from kiro_crew.platform.context import PlatformCompositionError
from kiro_crew.testing.synthetic_credentials import SAMPLE_AWS_SECRET, github_classic

#: Names a hang only; every awaited turn here finishes on its own signal.
_BOUND = 30.0
_KEY = f"{app_turns.APP}-r-1"


def _planted() -> tuple[str, list[str]]:
    """A reply that repeats two secrets the agent read, and those secrets."""
    token = github_classic()
    reply = (
        f"The config file sets GITHUB_TOKEN={token} and "
        f"aws_secret_access_key={SAMPLE_AWS_SECRET} for the deploy job."
    )
    return reply, [token, SAMPLE_AWS_SECRET]


def _answers(monkeypatch: pytest.MonkeyPatch, reply: str) -> None:
    async def _stream(_provider: Any, _message: str, **_kwargs: Any) -> str:
        return reply

    monkeypatch.setattr(llm_helpers, "stream_and_collect", _stream)


def _run(sdk: Any) -> str:
    return asyncio.run(asyncio.wait_for(sdk.run(_KEY, "read the config", agent="a1"), _BOUND))


def _oneshot(sdk: Any) -> str:
    return asyncio.run(asyncio.wait_for(sdk.run_oneshot("summarize", label="sum"), _BOUND))


_TURNS = pytest.mark.parametrize("turn", [_run, _oneshot], ids=["run", "run_oneshot"])


@_TURNS
@pytest.mark.usefixtures("admitted")
def test_a_secret_the_model_repeats_comes_back_masked(monkeypatch, turn):
    reply, secrets = _planted()
    _answers(monkeypatch, reply)

    out = turn(app_turns._sdk(app_turns._Manager()))

    for secret in secrets:
        assert secret not in out
    assert "[REDACTED" in out
    assert out.startswith("The config file sets ")
    assert out.endswith(" for the deploy job.")


@_TURNS
@pytest.mark.usefixtures("admitted")
def test_plain_text_comes_back_as_the_model_wrote_it(monkeypatch, turn):
    reply = "The meeting moved to Thursday at 10:00.\n\nThe agenda is in the shared doc."
    _answers(monkeypatch, reply)

    assert turn(app_turns._sdk(app_turns._Manager())) == reply


@_TURNS
@pytest.mark.usefixtures("admitted")
def test_the_reply_is_masked_inside_a_seam_the_owner_turned_off(monkeypatch, turn):
    """An app is never the owner alone: the owner's off setting never stands the pass down."""
    reply, secrets = _planted()
    _answers(monkeypatch, reply)
    monkeypatch.setattr(redaction_seams, "_redaction_off", True)

    with redaction_seams.output_seam(redaction_seams.CHAT):
        # The control: inside this seam an ordinary pass stands down and keeps the text.
        assert security.redact_credentials(reply)[0] == reply
        out = turn(app_turns._sdk(app_turns._Manager()))

    for secret in secrets:
        assert secret not in out


@_TURNS
@pytest.mark.usefixtures("admitted")
def test_a_redactor_that_cannot_run_fails_the_turn_never_hands_back_the_reply(monkeypatch, turn):
    reply, _secrets = _planted()
    _answers(monkeypatch, reply)

    def _uncomposed(_text: str) -> str:
        raise PlatformCompositionError("the host's credential policy did not compose")

    monkeypatch.setattr(crew_platform, "redact_via_context", _uncomposed)
    manager = app_turns._Manager()

    with pytest.raises(PlatformCompositionError):
        turn(app_turns._sdk(manager))
    # The lease is still released on the failure.
    assert any(event[0] == "release" for event in manager.events)


def test_the_gh_seam_takes_the_same_app_pass():
    """One app-facing pass: the gh output is masked by the same function, empty stays empty."""
    from kiro_crew.apps import github_cli_sdk

    reply, secrets = _planted()
    out = github_cli_sdk._redacted(reply)

    assert out == redacted_for_app(reply)
    for secret in secrets:
        assert secret not in out
    assert github_cli_sdk._redacted(None) == github_cli_sdk._redacted("") == ""
