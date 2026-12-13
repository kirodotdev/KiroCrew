"""The backend SDK's ``redact_log_line`` (seam level 96), by reference.

What is pinned: the name is published at its level and takes ``text`` alone; it calls
``kiro_crew.platform.context.redact_log_via_context`` at call time with the caller's own
string, so a change to that pass reaches it, and it neither resolves a platform context
nor runs the outbound pass; with no context, a composed one, one whose policy cannot be
composed and a policy whose pass fails, it answers exactly as the gateway's own log-line
pass does; a credential stays masked inside every output seam whose audience is the owner
alone, and inside the owner's file view, with redaction published off, where the outbound
pass keeps it; a cut taken after the pass keeps no part of the credential; and the module
keeps no state. Every credential here is synthetic.
"""

from __future__ import annotations

import dataclasses
import inspect
import typing
from collections.abc import Callable, Iterator
from contextlib import contextmanager

import pytest

from kiro_crew import redaction_seams, security
from kiro_crew.apps import backend_sdk as sdk
from kiro_crew.apps import scrub_sdk
from kiro_crew.apps.backend_sdk import _platform, redaction
from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.platform import bootstrap, context
from kiro_crew.platform.context import (
    LOG_WITHHELD_PLACEHOLDER,
    PROFILE_ENTERPRISE,
    PlatformCompositionError,
)
from kiro_crew.security import redaction_switch
from kiro_crew.testing.synthetic_credentials import aws_secret, github_classic

_LEVEL = 96
_NAME = "redact_log_line"

#: A GitHub token, which the public baseline masks wherever it stands in a line.
_TOKEN = github_classic(seed=96)
#: A 40-character AWS secret value, masked after its label in the real shape.
_SECRET = aws_secret()
#: A shape the public baseline does not know: only the installed policy below masks it.
_COMPANION_SHAPE = "SSO-COOKIE"

#: One line an app logs from a child's stderr, and the credential it carries.
_TOKEN_LINE = f"git push failed for {_COMPANION_SHAPE}: remote said {_TOKEN} here"
_SECRET_LINE = "aws_secret_access_key = " + _SECRET
_LINES = [
    pytest.param(_TOKEN_LINE, _TOKEN, id="token"),
    pytest.param(_SECRET_LINE, _SECRET, id="labelled-secret"),
]

#: Every output seam whose audience is the owner alone, so each stands down when the
#: owner's redaction is published off.
_OWNER_SEAMS = (
    redaction_seams.ACP_PROMPT,
    redaction_seams.LOGS,
    redaction_seams.CHAT,
    redaction_seams.TRANSCRIPT,
)


class _CompanionPolicy:
    """An edition's policy: the public pass, then one shape of its own."""

    def redact(self, text: str) -> str:
        return security.redact(text).replace(_COMPANION_SHAPE, "[REDACTED-SSO]")


class _FailingPolicy:
    """A policy whose pass fails with an error that is not a composition failure."""

    def redact(self, text: str) -> str:
        raise RuntimeError("the edition's adapter failed")


def _install(policy: object) -> None:
    """Install a context whose credential policy is *policy* (the floor resets it)."""
    composed = bootstrap.build_default_context(KiroCrewConfig(), profile=PROFILE_ENTERPRISE)
    context.set_context(dataclasses.replace(composed, credentials=policy))


@contextmanager
def _scope(name: str) -> Iterator[None]:
    """The output seam *name*, or the owner's file view for ``"owner_view"``."""
    if name == "owner_view":
        with redaction_switch.owner_view():
            yield
        return
    with redaction_seams.output_seam(name):
        yield


# ── the name and its level ──────────────────────────────────────────────────


def test_the_pass_is_exported_at_its_level() -> None:
    assert sdk._LAZY_EXPORTS[_NAME] == "redaction"
    assert sdk._EXPORT_LEVELS[_NAME] == _LEVEL
    assert _NAME in sdk.__all__ and _NAME in redaction.__all__
    assert sdk.SDK_LEVEL >= _LEVEL
    assert getattr(sdk, _NAME) is redaction.redact_log_line


def test_the_signature_is_text_alone() -> None:
    assert list(inspect.signature(sdk.redact_log_line).parameters) == ["text"]
    assert typing.get_type_hints(sdk.redact_log_line) == {"text": str, "return": str}


# ── it is the gateway's pass, looked up at each call ────────────────────────


def test_it_calls_the_gateway_pass_at_call_time(monkeypatch: pytest.MonkeyPatch) -> None:
    bound = sdk.redact_log_line
    seen: list[str] = []
    answer = "<the gateway's answer>"

    def _owner(text: str) -> str:
        seen.append(text)
        return answer

    monkeypatch.setattr(context, "redact_log_via_context", _owner)
    line = "".join(["a line ", "built at run time"])

    assert bound(line) is answer
    assert len(seen) == 1 and seen[0] is line


def test_it_resolves_no_context_and_runs_no_outbound_pass(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _never(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("redact_log_line resolved a context or ran the outbound pass")

    context.reset_context()
    monkeypatch.setattr(bootstrap, "resolve_context_unbooted", _never)
    monkeypatch.setattr(_platform, "ensure_context", _never)
    monkeypatch.setattr(context, "current_context", _never)
    monkeypatch.setattr(scrub_sdk.ScrubSDK, "outbound", _never)

    assert sdk.redact_log_line(_TOKEN_LINE) == security.redact(_TOKEN_LINE)
    assert context.installed_context() is None


# ── the same answer as the gateway's own log lines, in every state ──────────


def _no_context(monkeypatch: pytest.MonkeyPatch) -> tuple[str, int]:
    context.reset_context()
    assert context.installed_context() is None
    return security.redact(_TOKEN_LINE), 0


def _composed(monkeypatch: pytest.MonkeyPatch) -> tuple[str, int]:
    _install(_CompanionPolicy())
    return _CompanionPolicy().redact(_TOKEN_LINE), 0


def _not_composed(monkeypatch: pytest.MonkeyPatch) -> tuple[str, int]:
    def _refuse(_text: str) -> str:
        raise PlatformCompositionError("the policy could not be composed")

    monkeypatch.setattr(context, "installed_context", lambda: object())
    monkeypatch.setattr(context, "redact_via_context", _refuse)
    return LOG_WITHHELD_PLACEHOLDER, 0


def _policy_fails(monkeypatch: pytest.MonkeyPatch) -> tuple[str, int]:
    _install(_FailingPolicy())
    return security.redact(_TOKEN_LINE), 1


_STATES: list[Callable[[pytest.MonkeyPatch], tuple[str, int]]] = [
    _no_context,
    _composed,
    _not_composed,
    _policy_fails,
]


@pytest.mark.parametrize("state", _STATES, ids=lambda state: state.__name__.strip("_"))
def test_it_answers_as_the_gateway_does_in_every_state(
    state: Callable[[pytest.MonkeyPatch], tuple[str, int]], monkeypatch: pytest.MonkeyPatch
) -> None:
    expected, degrades = state(monkeypatch)
    before = context._redact_degrades()

    answer = sdk.redact_log_line(_TOKEN_LINE)

    assert answer == expected
    assert context._redact_degrades() == before + degrades
    assert answer == context.redact_log_via_context(_TOKEN_LINE)
    assert _TOKEN not in answer
    if state is _composed:
        assert _COMPANION_SHAPE not in answer
    if state is not _not_composed:
        assert answer != LOG_WITHHELD_PLACEHOLDER and "git push failed" in answer


# ── with the owner's redaction published off ────────────────────────────────


@pytest.mark.parametrize("line, credential", _LINES)
@pytest.mark.parametrize("scope", [*_OWNER_SEAMS, "owner_view"])
def test_a_credential_stays_masked_with_redaction_published_off(
    scope: str, line: str, credential: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(redaction_seams, "_redaction_off", True)
    with _scope(scope):
        answer = sdk.redact_log_line(line)
        owner = context.redact_log_via_context(line)
        # The control: in this scope the credential pass the outbound name runs stands
        # down, so the test cannot pass because nothing was ever bypassed.
        assert security.redact(line) == line
        assert credential in scrub_sdk.ScrubSDK().outbound(line).text

    assert answer == owner
    assert credential not in answer


@pytest.mark.parametrize("clip", [-1, 0, 1, 20])
def test_a_cut_after_the_pass_keeps_no_part_of_the_credential(
    clip: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(redaction_seams, "_redaction_off", True)
    text = "x" * 29 + " " + _TOKEN
    half = len(_TOKEN) // 2
    end = len(text) - half + clip
    with redaction_seams.output_seam(redaction_seams.CHAT):
        cut = sdk.redact_log_line(text)[:end]
        # The control: a pass that stood down here leaves a fragment for the cut.
        assert _TOKEN[: half - 1] in security.redact(text)[:end]

    assert _TOKEN[:half] not in cut
    assert _TOKEN[half:] not in cut


# ── no state ────────────────────────────────────────────────────────────────


def test_the_module_keeps_no_state(monkeypatch: pytest.MonkeyPatch) -> None:
    before = dict(vars(redaction))

    context.reset_context()
    sdk.redact_log_line(_TOKEN_LINE)
    _install(_CompanionPolicy())
    sdk.redact_log_line(_TOKEN_LINE)
    monkeypatch.setattr(redaction_seams, "_redaction_off", True)
    with redaction_seams.output_seam(redaction_seams.CHAT):
        sdk.redact_log_line(_SECRET_LINE)

    assert dict(vars(redaction)) == before
