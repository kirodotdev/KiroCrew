"""Compaction method arithmetic and startup-projection contracts.

The numeric tests pin method decisions. The AST inventory pins every context
append site to the projection class that owns it, without line-number coupling.
"""

from __future__ import annotations

import ast
import dataclasses
from collections import Counter
from pathlib import Path

import pytest

from kiro_crew import context as ctx
from kiro_crew import session_compaction_methods as scm
from kiro_crew import session_compaction_rotation as rotation
from kiro_crew.config.sections import COMPACTION_METHODS
from kiro_crew.context_assembly import budget as context_budget
from kiro_crew.context_assembly.replay import replay_budget_chars


class TestConstants:
    def test_advance_outcomes_are_distinct_strings(self):
        assert {scm.OUTCOME_UNAVAILABLE, scm.OUTCOME_INSUFFICIENT} == {
            "unavailable",
            "insufficient",
        }

    def test_method_names_come_from_the_config_section(self):
        # The name set is owned by the config layer; the module re-exports it
        # rather than restating the names, so the two cannot drift apart.
        assert scm.COMPACTION_METHODS is COMPACTION_METHODS
        assert set(scm.COMPACTION_METHODS) == {
            scm.COMPACTION_METHOD_NATIVE,
            scm.COMPACTION_METHOD_SOFT,
        }


class TestTokenArithmetic:
    @pytest.mark.parametrize(
        ("chars", "expected"),
        [(0, 0), (-5, 0), (1, 1), (4, 1), (5, 2), (80_000, 20_000)],
    )
    def test_estimate_rounds_up(self, chars, expected):
        assert scm.estimate_tokens(chars) == expected

    def test_no_second_tail_budget_exists(self):
        # The tail figure is the replay's own (``replay.replay_budget_chars``);
        # a module-local token->chars budget would be a second number, so its
        # absence is pinned.
        assert not hasattr(scm, "tail_budget_chars")


class TestProjection:
    def test_unknown_window_yields_no_projection(self):
        assert scm.project_pct_after(window_tokens=0, carried_tokens=1000) is None
        assert scm.project_pct_after(window_tokens=-1, carried_tokens=1000) is None

    def test_projection_is_carried_plus_overhead_over_window(self):
        pct = scm.project_pct_after(
            window_tokens=1_000_000, carried_tokens=20_000, overhead_tokens=40_000
        )
        assert pct == pytest.approx(6.0)

    def test_projection_clamps_at_one_hundred(self):
        assert scm.project_pct_after(window_tokens=100, carried_tokens=500) == 100.0

    def test_negative_inputs_count_as_zero(self):
        assert scm.project_pct_after(window_tokens=100, carried_tokens=-7) == 0.0

    @pytest.mark.parametrize(
        ("pct_after", "sufficient"),
        [
            (None, False),  # no figure, no verdict
            (90.0, False),  # at the threshold
            (86.0, False),  # inside the min-effect band
            (85.0, True),  # exactly the margin
            (10.0, True),
        ],
    )
    def test_sufficiency_requires_the_min_effect_margin(self, pct_after, sufficient):
        assert (
            scm.method_sufficient(pct_after, threshold_pct=90.0, min_effect_pct_points=5.0)
            is sufficient
        )


class TestIsRotationNotice:
    @pytest.mark.parametrize(
        ("row", "expected"),
        [
            (
                {
                    "role": "assistant",
                    "meta": {"kind": "compaction", scm.ROTATION_NOTICE_META_KEY: "soft"},
                },
                True,
            ),
            ({"role": "assistant", "meta": {"kind": "compaction"}}, False),
            ({"role": "user", "meta": {"kind": "compaction", "rotation_method": "soft"}}, False),
            ({"role": "assistant", "meta": {"rotation_method": "soft"}}, False),
            ({"role": "assistant", "meta": "not a mapping"}, False),
            ({"role": "assistant"}, False),
        ],
    )
    def test_only_the_whole_dashboard_shape_counts(self, row, expected):
        assert scm.is_rotation_notice(row) is expected


@pytest.fixture
def default_skill_allowances(monkeypatch):
    monkeypatch.setattr(context_budget, "_policy_skill_allowances", lambda: (0, 0))
    monkeypatch.setattr(context_budget, "_configured_skill_allowances", lambda: (0, 0))


class TestStartupProjection:
    def test_default_projection_counts_all_six_builder_caps(self, default_skill_allowances) -> None:
        caps = ctx._resolve_caps(200_000)

        assert context_budget.startup_context_chars(200_000) == sum(
            getattr(caps, field) for field in context_budget._STARTUP_CONTEXT_CAP_FIELDS
        )
        assert context_budget.startup_context_chars(200_000) == 148_700

    def test_member_envelope_is_added_to_the_non_member_projection(
        self, default_skill_allowances
    ) -> None:
        carried = scm.estimate_tokens(replay_budget_chars(200_000))
        startup = context_budget.startup_context_chars(200_000)

        assert rotation.project_rotation(200_000, carried, startup) == pytest.approx(20.5875)
        assert rotation.project_rotation(200_000, carried, startup + 65_000) == pytest.approx(
            28.7125
        )


_COUNTED_CAP_FIELDS = set(context_budget._STARTUP_CONTEXT_CAP_FIELDS)
_EXCLUDED_CAP_FIELDS = {
    "prefs": "section share inside base",
    "projects": "section share inside base",
    "memory_history": "section share inside base",
    "lessons": "section share inside base",
    "lesson_experience": "section share inside base",
    "semantic": "section share inside base",
    "episodic": "section share inside base",
    "history_fallback": "inner history is absent; the outer replay is charged separately",
    "per_message": "per-turn text is settled by the deferred verdict",
    "compressed_history": "history is charged through the outer replay budget",
    "preamble_headroom": "headroom is part of base, not another block",
    "protected_context": "model-safe ceiling, not admitted text",
}


def test_every_resolved_cap_is_classified_for_the_startup_projection() -> None:
    fields = {field.name for field in dataclasses.fields(context_budget._ResolvedCaps)}

    assert not (_COUNTED_CAP_FIELDS & _EXCLUDED_CAP_FIELDS.keys())
    assert _COUNTED_CAP_FIELDS | _EXCLUDED_CAP_FIELDS.keys() == fields


def _argument_source(argument: ast.expr) -> str:
    """A compact, stable source key for one append argument."""
    while isinstance(argument, ast.BinOp):
        argument = argument.left
    if isinstance(argument, ast.Constant) and isinstance(argument.value, str):
        return argument.value.splitlines()[0][:48]
    if isinstance(argument, ast.JoinedStr):
        return next(
            (
                value.value.splitlines()[0][:48]
                for value in argument.values
                if isinstance(value, ast.Constant) and isinstance(value.value, str)
            ),
            "f-string",
        )
    if isinstance(argument, ast.Call):
        first = (
            ast.unparse(argument.args[0])
            if argument.args and isinstance(argument.args[0], (ast.Name, ast.Constant))
            else ""
        )
        return f"{ast.unparse(argument.func)}({first})"
    return ast.unparse(argument)


def _append_calls() -> Counter[tuple[str, str, str]]:
    builders = Path(__file__).parents[1] / "src/kiro_crew/context_assembly"
    owners = (
        ("build_session_context", builders / "session_start.py", "build_session_context"),
        ("build_message", builders / "turn_message.py", "build_message"),
        # build_message hands its parts to this helper for the triggered skills.
        ("build_message", builders / "turn_message_skills.py", "append_triggered_skills"),
        # ... and to this one for the notes on the turn's surroundings.
        ("build_message", builders / "turn_message_rails.py", "append_rail_blocks"),
    )
    calls: Counter[tuple[str, str, str]] = Counter()
    for owner, path, name in owners:
        tree = ast.parse(path.read_text(encoding="utf-8"))
        function = next(
            node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == name
        )
        for node in ast.walk(function):
            if not isinstance(node, ast.Call) or not node.args:
                continue
            callee = node.func
            if isinstance(callee, ast.Name) and callee.id == "append_required":
                append_name = callee.id
            elif (
                isinstance(callee, ast.Attribute)
                and isinstance(callee.value, ast.Name)
                and callee.value.id in {"parts", "blocks"}
                and callee.attr in {"append", "extend", "append_authored", "charge_held"}
            ):
                append_name = f"{callee.value.id}.{callee.attr}"
            else:
                continue
            calls[(owner, append_name, _argument_source(node.args[0]))] += 1
    return calls


def _calls(owner: str, *rows: tuple[str, str, int]) -> Counter[tuple[str, str, str]]:
    return Counter({(owner, call, source): count for call, source, count in rows})


_APPEND_CLASSIFICATIONS = {
    "counted by base: fixed startup framing and pooled protected blocks": _calls(
        "build_session_context",
        ("append_required", "## Recent Session Context", 1),
        ("append_required", "[Steering resources]", 1),
        ("append_required", "_member_section", 1),
        ("append_required", "_mode_block", 1),
        ("append_required", "_sections.runtime_identity_block(agent_label)", 1),
        ("append_required", "_stop_notes", 1),
        ("append_required", "active_model", 1),
        ("append_required", "ctx._build_context_scope_section(context_groups)", 1),
        ("append_required", "current_date_block()", 1),
        ("append_required", "language_part(_cfg)", 1),
        ("append_required", "required_skill", 1),
        ("append_required", "rules", 1),
        ("append_required", "tool_names", 1),
        ("blocks.charge_held", "rules", 1),
        ("blocks.charge_held", "tool_names", 1),
        ("parts.append", "part", 1),
    ),
    "counted by skills: the authored startup index has its own cap": _calls(
        "build_session_context", ("blocks.append_authored", "skills_ctx", 1)
    ),
    "not counted: the minimal-session branch is not a full dashboard successor": _calls(
        "build_session_context",
        ("parts.append", "", 1),
        ("parts.append", "[CURRENT AGENT] ", 1),
        ("parts.append", "_sections.active_model_block(served_model)", 1),
        ("parts.append", "_sections.runtime_head(runtime)", 1),
        ("parts.append", "_tool_names.tool_names_block(provider_type)", 1),
        ("parts.append", "current_date_block()", 1),
        ("parts.append", "language_part(_min_cfg)", 1),
    ),
    "not counted: inner history is absent and the outer replay is charged separately": _calls(
        "build_session_context", ("parts.append", "_history_header", 2)
    ),
    "counted by steering: the fresh non-member folder block has its own cap": _calls(
        "build_message", ("parts.append", "_folder_ctx", 1)
    ),
    "not counted again: the session wrapper contains the six builder caps": _calls(
        "build_message",
        ("parts.append", "[SESSION CONTEXT — background reference only, NO", 1),
    ),
    "charged separately: the outer conversation replay owns its budget": _calls(
        "build_message",
        ("parts.append", "[CONVERSATION HISTORY — recent session replay, t", 1),
    ),
    "not counted: warm, resumed and post-compaction-only blocks are not fresh": _calls(
        "build_message",
        ("parts.append", "[SESSION RESUMED — this conversation continues f", 1),
        ("parts.append", "_active_model", 1),
        ("parts.append", "_dashboard_notice", 1),
        ("parts.append", "_essentials", 1),
        ("parts.append", "_lang", 1),
        ("parts.append", "_ledger_part", 1),
        ("parts.append", "_markers._neutralize_context_payload(part)", 1),
        ("parts.append", "_reread_part", 1),
        ("parts.append", "_runtime_line", 1),
        ("parts.append", "_session_start.current_date_block()", 1),
        ("parts.append", "_session_start.language_part(_cfg)", 1),
        ("parts.append", "_switched", 1),
        ("parts.append", "ctx._build_context_scope_section(context_groups)", 1),
        ("parts.append", "ctx._neutralize_structural_markers(_member_section)", 1),
        ("parts.append", "ctx._neutralize_structural_markers(_mode_block)", 1),
        ("parts.append", "session_ctx", 1),
        ("parts.extend", "_steering", 1),
        ("parts.extend", "_turn.lessons_parts(self)", 1),
        ("parts.extend", "_turn.pinned_upkeep_parts()", 1),
        ("parts.extend", "_turn.post_compaction_parts(self)", 1),
        ("parts.extend", "_turn.steering_parts()", 1),
    ),
    "not counted: uncapped startup and per-turn blocks use the deferred verdict": _calls(
        "build_message",
        ("parts.append", "JUDGE_NOTE", 1),
        ("parts.append", "RULE_SENTENCE", 1),
        ("parts.append", "TURN_NOTE", 1),
        ("parts.append", "[CURRENT USER REQUEST — respond to this]", 1),
        ("parts.append", "[CURRENT USER] ", 2),
        ("parts.append", "[Hook context:]", 1),
        ("parts.append", "[SLACK CODE CHANNEL — UNTRUSTED DATA]", 1),
        ("parts.append", "[SLACK THREAD REPLIES — UNTRUSTED DATA]", 1),
        ("parts.append", "[Skill: ", 1),
        ("parts.append", "_aws_block", 1),
        ("parts.append", "_followup_block", 1),
        ("parts.append", "_markers._neutralize_context_payload(ch_ctx)", 1),
        ("parts.append", "_mcp_block", 1),
        ("parts.append", "_note", 1),
        ("parts.append", "_pinned", 1),
        ("parts.append", "_prefs", 1),
        ("parts.append", "_rules_block", 1),
        ("parts.append", "_scratch_block", 1),
        ("parts.append", "_session_head.agent_prompt_block(block_prompt)", 1),
        ("parts.append", "_slack.block", 1),
        ("parts.append", "_size_line", 1),
        ("parts.append", "_turn_neutralized", 1),
        ("parts.append", "_worker_block", 1),
        ("parts.append", "ctx._neutralize_structural_markers(action_context)", 1),
        ("parts.append", "ctx._neutralize_structural_markers(hint)", 1),
        ("parts.append", "ctx._neutralize_structural_markers(thread_meta)", 1),
        ("parts.append", "turn_lessons", 1),
        (
            "parts.extend",
            "(_paragraph.lstrip('\\n') + '\\n\\n' for _paragraph in _unattended_guidance)",
            1,
        ),
        ("parts.extend", "_interactive_guidance if interactive else _unattended_guidance", 1),
        ("parts.extend", "_turn.rail_parts()", 1),
        ("parts.extend", "_turn.thread_context_parts()", 1),
    ),
}


def test_every_builder_append_site_is_classified_for_the_fresh_projection() -> None:
    expected: Counter[tuple[str, str, str]] = Counter()
    for calls in _APPEND_CLASSIFICATIONS.values():
        assert not (expected & calls), "an append site has two projection classes"
        expected.update(calls)

    assert _append_calls() == expected
