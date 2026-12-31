"""Which turns carry the reply-style rules, for each ``dashboard.verbosity`` level.

The full ``[RESPONSE PREFERENCES]`` frame rides the session start, a resume and the
first turn after a compaction. Every other follow-up (a Slack message, a worker
report, a work-ledger wake) carries only the short refresh, which must name the
style level the user chose, in that level's own words, and nothing under
``default``. A Bot whose Soul sets its voice is pinned in ``test_member_soul``.
"""

from __future__ import annotations

import json

import pytest

from kiro_crew.config.loader import config_path
from kiro_crew.context import ContextBuilder
from kiro_crew.learn import LessonStore
from kiro_crew.memory import MemoryStore
from kiro_crew.skills import SkillsLoader

#: level -> (a line only the full rules hold, the short reminder's heading)
LEVELS = {
    "answer_only": (
        "## Reply style: Answer Only\n\nSay only the answer.",
        "## Reply style: Answer Only (still on)",
    ),
    # The retired name reads as its replacement everywhere.
    "ultra": (
        "## Reply style: Answer Only\n\nSay only the answer.",
        "## Reply style: Answer Only (still on)",
    ),
    "concise": (
        "## Reply style: Concise\n\nConcise mode is on.",
        "## Reply style: Concise (still on)",
    ),
    "default": ("", ""),
}
LANGUAGE = "## Reply language"

#: turn -> build_message keywords
TURNS = {
    "new session": {"is_new_session": True},
    "plain follow-up": {"is_new_session": False},
    "after compaction": {"is_new_session": False, "needs_reinjection": True},
    "resume owing re-injection": {
        "is_new_session": True,
        "resumed": True,
        "needs_reinjection": True,
    },
    "plain resume": {"is_new_session": True, "resumed": True},
}


def _turn(tmp_path, level: str, **kw) -> str:
    p = config_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(
        json.dumps({"dashboard": {"verbosity": level, "preferred_language": "zh-CN"}}),
        encoding="utf-8",
    )
    builder = ContextBuilder(
        memory=MemoryStore(workspace=tmp_path / "ws"),
        skills=SkillsLoader(skills_path=tmp_path / "skills", install_builtins=False),
        lessons=LessonStore(base_dir=tmp_path),
    )
    msg, _ = builder.build_message(
        "[work-ledger wake] item it_1 reported done.",
        session_key="dashboard:member-writer",
        agent="kirocrew",
        **kw,
    )
    return msg


@pytest.mark.parametrize("level", list(LEVELS))
@pytest.mark.parametrize("turn", list(TURNS))
def test_each_turn_carries_the_style_it_needs(tmp_path, close_skills_loaders, turn, level):
    msg = _turn(tmp_path, level, **TURNS[turn])
    full_marker, short_marker = LEVELS[level]
    full = msg.count(full_marker) if full_marker else 0
    short = msg.count(short_marker) if short_marker else 0
    language = msg.count(LANGUAGE)
    print(f"ROW | {level} | {turn} | full={full} | short={short} | language={language}")
    styled = level != "default"
    if turn == "plain follow-up":
        assert (full, short) == (0, int(styled))
    else:
        assert (full, short) == (int(styled), 0)
    assert language == 1
    # Under default no level is named anywhere.
    if not styled:
        assert "## Reply style" not in msg
