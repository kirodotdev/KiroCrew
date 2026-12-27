"""The code-channel restart notice masks a credential in a session title.

The notice names sessions in its Resumed and Paused lines and in its Resume and
Stop button labels. A title passes through the code channel's display sink before
the mrkdwn escape, so a credential is masked, the escape runs once, and an
ordinary title reads as written.
"""

from __future__ import annotations

import types

from kiro_crew.slack.code_channels import resume
from kiro_crew.testing.synthetic_credentials import github_classic

TOKEN = github_classic()


class _State:
    def __init__(self, *titles: str) -> None:
        self._titles = dict(zip("abcdefgh", titles))

    def get_slot(self, key: str) -> types.SimpleNamespace:
        return types.SimpleNamespace(title=self._titles[key])


def _notice(state: _State, keys: list[str]) -> str:
    names = resume._names(state, keys)
    blocks = resume.notice_blocks(
        "C0000000000",
        "sig",
        held=True,
        trust=False,
        resumed=True,
        resumed_line=resume.RESUMED_LINE.format(names=names),
        held_line=resume.HELD_LINE.format(names=names),
        resume_label=resume._label(resume.BUTTON_TEXT, state, keys),
        stop_label=resume._label("Stop", state, keys),
    )
    return repr(blocks)


def test_a_credential_in_a_title_is_masked_in_the_notice() -> None:
    state = _State(f"deploy {TOKEN}")
    shown = _notice(state, ["a"])
    assert TOKEN not in shown
    assert TOKEN[4:20] not in shown
    assert "[REDACTED: credential]" in resume._names(state, ["a"])
    assert TOKEN not in resume._label("Stop", state, ["a"])
    assert TOKEN not in resume._label(resume.BUTTON_TEXT, state, ["a"])
    assert "deploy" in resume._names(state, ["a"])


def test_a_plain_title_renders_unchanged() -> None:
    state = _State("Fix login bug")
    assert resume._names(state, ["a"]) == "Fix login bug"
    assert resume._label("Stop", state, ["a"]) == "Stop Fix login bug"
    assert "Fix login bug" in _notice(state, ["a"])


def test_ordinary_titles_keep_their_text() -> None:
    for title in (
        "Billing retry fix",
        "Refactor parse_config_file (snake_case)",
        "Use *bold* and _italic_ in docs",
        "Bump version to 1.2.3 — see #123",
        "日本語のタイトル 🚀",
    ):
        assert resume._names(_State(title), ["a"]) == title


def test_markup_characters_are_escaped_exactly_once() -> None:
    state = _State("A & B <tag> > C")
    assert resume._names(state, ["a"]) == "A &amp; B &lt;tag&gt; &gt; C"
    assert resume._label("Stop", state, ["a"]) == "Stop A & B <tag> > C"


def test_a_long_title_is_cut_outside_an_entity() -> None:
    for pad in range(290, 300):
        state = _State("x" * pad + "&" * 20)
        names = resume._names(state, ["a"])
        assert names.endswith("…")
        body = names[:-1]
        assert len(body) <= 300
        assert "&" not in body.replace("&amp;", ""), body[-12:]


def test_a_credential_is_masked_before_the_cut() -> None:
    names = resume._names(_State("x" * 280 + " " + TOKEN), ["a"])
    assert names.endswith("…")
    assert TOKEN[4:12] not in names


def test_several_titles_are_each_masked() -> None:
    state = _State("Fix login bug", f"rotate {TOKEN}")
    names = resume._names(state, ["a", "b"])
    assert names.startswith("Fix login bug, rotate ")
    assert TOKEN not in names
