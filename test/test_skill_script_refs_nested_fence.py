"""A fence of the other kind, or a shorter run, inside an open fence does not close it.

``reconcile_script_references`` promises that a fenced line's text is unchanged:
its markers go on a line after the fence closes. A procedure that shows a
markdown template holds a fence inside a fence (a ``` block inside ``~~~`` or
inside a four-backtick block). Under CommonMark only a run of the opening
character, at least as long as the opener, closes the block, so the inner
lines are fenced text and must stay unchanged. A fence line with text after
its run (```` ```bash ````) opens a block but never closes one. Plain fences,
back-to-back fences, a longer closer and an unterminated fence each close
where their own run says.
"""

from __future__ import annotations

import json
from unittest.mock import patch

import pytest

from kiro_crew.history import ConversationLog, HistoryConsolidator
from kiro_crew.memory import MemoryStore
from kiro_crew.skills import SkillsLoader
from kiro_crew.skills_script_refs import marker_for, reconcile_script_references

_TEMPLATE_IN_TILDES = (
    "## Steps\n"
    "1. Write the PR body from this template:\n"
    "~~~markdown\n"
    "## Testing\n"
    "```bash\n"
    "python3 scripts/run_checks.py\n"
    "```\n"
    "~~~\n"
    "2. Run `scripts/post_check.py` to confirm.\n"
)

_TEMPLATE_IN_FOUR_BACKTICKS = (
    "## Steps\n"
    "````markdown\n"
    "```bash\n"
    "python3 scripts/run_checks.py\n"
    "```\n"
    "````\n"
    "2. done\n"
)


@pytest.mark.parametrize(
    "body, closer",
    [(_TEMPLATE_IN_TILDES, "~~~\n"), (_TEMPLATE_IN_FOUR_BACKTICKS, "````\n")],
    ids=["backticks-inside-tildes", "three-inside-four-backticks"],
)
def test_inner_fence_line_does_not_close_the_outer_fence(body, closer):
    out, missing = reconcile_script_references(body, ["post_check.py"])
    assert missing == ["run_checks.py"]
    # The fenced command is unchanged ...
    assert "python3 scripts/run_checks.py\n" in out
    # ... and its marker sits on its own line right after the OUTER fence closes.
    assert closer + marker_for("run_checks.py") + "\n" in out


def test_tilde_template_still_marks_the_citing_line_after_it():
    out, missing = reconcile_script_references(_TEMPLATE_IN_TILDES, [])
    assert missing == ["run_checks.py", "post_check.py"]
    assert f"2. Run `scripts/post_check.py` to confirm. {marker_for('post_check.py')}\n" in out
    assert "python3 scripts/run_checks.py\n" in out


def test_a_fence_line_with_an_info_string_does_not_close_the_fence():
    body = "```markdown\n```bash\npython3 scripts/run_checks.py\n```\n```\n"
    out, missing = reconcile_script_references(body, [])
    assert missing == ["run_checks.py"]
    assert out == (
        "```markdown\n```bash\npython3 scripts/run_checks.py\n```\n"
        f"{marker_for('run_checks.py')}\n```\n"
    )


def test_a_fence_line_inside_a_fence_is_not_read_for_citations():
    body = "````markdown\n```{literalinclude} scripts/example.py\nprint('example')\n```\n````\n"
    assert reconcile_script_references(body, []) == (body, [])


def test_a_standalone_inline_span_line_opens_no_fence():
    body = (
        "```Prepare the workspace```\n"
        "```Check the inputs```\n"
        "1. Run `scripts/collect.py` next.\n"
        "```bash\n"
        "python3 scripts/run_checks.py\n"
        "```\n"
        "2. Run `scripts/post_check.py` to confirm.\n"
    )
    out, missing = reconcile_script_references(body, [])
    assert missing == ["collect.py", "run_checks.py", "post_check.py"]
    assert out == (
        "```Prepare the workspace```\n"
        "```Check the inputs```\n"
        f"1. Run `scripts/collect.py` next. {marker_for('collect.py')}\n"
        "```bash\n"
        "python3 scripts/run_checks.py\n"
        "```\n"
        f"{marker_for('run_checks.py')}\n"
        f"2. Run `scripts/post_check.py` to confirm. {marker_for('post_check.py')}\n"
    )


def test_a_fence_opened_in_a_numbered_step_keeps_its_command_unchanged():
    body = (
        "## Steps\n"
        "1. ```bash\n"
        "   python3 ./scripts/collect.py\n"
        "   ```\n"
        "2. Run `scripts/post_check.py` to confirm.\n"
    )
    out, missing = reconcile_script_references(body, [])
    assert missing == ["collect.py", "post_check.py"]
    assert out == (
        "## Steps\n"
        "1. ```bash\n"
        "   python3 ./scripts/collect.py\n"
        "   ```\n"
        f"{marker_for('collect.py')}\n"
        f"2. Run `scripts/post_check.py` to confirm. {marker_for('post_check.py')}\n"
    )


@pytest.mark.parametrize("quote", [">", ">>"], ids=["blockquote", "nested-blockquote"])
def test_a_fence_opened_in_a_blockquote_keeps_its_command_unchanged(quote):
    body = (
        f"{quote} ```bash\n{quote} python3 scripts/run_checks.py\n{quote} ```\nThen report back.\n"
    )
    out, missing = reconcile_script_references(body, [])
    assert missing == ["run_checks.py"]
    assert out == (
        f"{quote} ```bash\n{quote} python3 scripts/run_checks.py\n{quote} ```\n"
        f"{marker_for('run_checks.py')}\nThen report back.\n"
    )


def test_leaving_the_blockquote_ends_its_fence():
    body = "> ```bash\n> python3 scripts/a.py\n\npython3 scripts/b.py\n"
    out, missing = reconcile_script_references(body, [])
    assert missing == ["a.py", "b.py"]
    assert out == (
        f"> ```bash\n> python3 scripts/a.py\n{marker_for('a.py')}\n\n"
        f"python3 scripts/b.py {marker_for('b.py')}\n"
    )


@pytest.mark.parametrize(
    "body, expected",
    [
        (
            "```bash\npython3 scripts/a.py\n```\n~~~\nbash scripts/b.sh\n~~~\n",
            "```bash\npython3 scripts/a.py\n```\n"
            f"{marker_for('a.py')}\n~~~\nbash scripts/b.sh\n~~~\n{marker_for('b.sh')}\n",
        ),
        (
            "````\npython3 scripts/a.py\n`````\n1. python3 scripts/b.py\n",
            f"````\npython3 scripts/a.py\n`````\n{marker_for('a.py')}\n"
            f"1. python3 scripts/b.py {marker_for('b.py')}\n",
        ),
        (
            "```\npython3 scripts/a.py",
            f"```\npython3 scripts/a.py\n{marker_for('a.py')}",
        ),
    ],
    ids=["back-to-back-fences", "longer-closer", "unterminated"],
)
def test_plain_fences_keep_their_behaviour(body, expected):
    out, _ = reconcile_script_references(body, [])
    assert out == expected


@pytest.mark.asyncio
async def test_staged_skill_keeps_a_nested_fenced_command_unchanged(tmp_path):
    conv_log = ConversationLog(base_dir=tmp_path / "sessions")
    conv_log.init()
    mem = MemoryStore(workspace=tmp_path / "memory")
    mem.init()
    skills = SkillsLoader(skills_path=tmp_path / "skills", install_builtins=False)
    consolidator = HistoryConsolidator(
        log=conv_log,
        memory=mem,
        skills_loader=skills,
        auto_skills_enabled=True,
        auto_min_tool_calls=2,
        approval_required=True,
        generate_scripts=True,
    )
    key = "dashboard:chat-nested-fence"
    for i in range(3):
        conv_log.append(key, "assistant", f"s{i}", tools=["fs_read"])
    new_skill = {
        "slug": "pr-body",
        "description": "write a pull request body",
        "triggers": "pull request, body",
        "procedure_md": _TEMPLATE_IN_TILDES,
    }

    async def fake_llm(_p, *, memory_store: str = "", session_key: str = ""):
        return {"history_entry": "x", "new_skill": new_skill}

    with patch.object(consolidator, "_call_llm", side_effect=fake_llm):
        await consolidator._consolidate(key, include_history=True)

    pending = tmp_path / "skills" / "auto" / ".pending" / "pr-body"
    staged = (pending / "SKILL.md").read_text(encoding="utf-8")
    assert "```bash\npython3 scripts/run_checks.py\n```\n~~~\n" in staged
    assert f"~~~\n{marker_for('run_checks.py')}\n" in staged
    meta = json.loads((pending / ".meta.json").read_text(encoding="utf-8"))
    assert meta["missing_scripts"] == ["run_checks.py", "post_check.py"]
