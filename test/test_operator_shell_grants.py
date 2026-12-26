"""A hand-written ``hooks.auto_approve_tools`` pattern for shell is matched against
the command that runs, one segment at a time (``kiro_crew.shell_grant_match``).

Every case judges a call through a fresh :class:`HookManager`, the way the gate
judges it, with no governance installed.
"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import pytest

from kiro_crew import platform_compat
from kiro_crew.hooks import TOOL_AUTO_APPROVE, HookManager, HooksConfig, ToolCall
from kiro_crew.platform import context as ctx_mod
from kiro_crew.platform import governance_profiles as gp

TITLE_PATTERN = ["Running: npm test*"]
BARE_PATTERN = ["npm test*"]
OTHER = "make deploy"


@pytest.fixture(autouse=True)
def _no_governance(tmp_path: Path, _floor_monkeypatch: pytest.MonkeyPatch):
    profiles = tmp_path / "profiles"
    profiles.mkdir()
    _floor_monkeypatch.setattr(gp, "_PROFILES_DIR", profiles)
    gp.reset_store()
    yield
    gp.reset_store()
    ctx_mod.reset_context()


def _shell(title: str, command: str) -> ToolCall:
    return ToolCall(title=title, kind="execute", command=command, is_shell=True)


def _approved(call: ToolCall, **config) -> bool:
    return HookManager(HooksConfig(**config)).judge(call).action == TOOL_AUTO_APPROVE


# ── the command decides, never the title ──────────────────────────────────────


def test_a_shell_grant_reads_the_command_not_the_title():
    call = _shell("Running: npm test", OTHER)
    assert not _approved(call, auto_approve_tools=TITLE_PATTERN)


def test_b_title_form_pattern_covers_a_chain_only_when_it_covers_every_part():
    cmd = f"npm test && {OTHER}"
    assert not _approved(_shell(f"Running: {cmd}", cmd), auto_approve_tools=TITLE_PATTERN)


def test_c_a_shortened_title_does_not_decide_the_grant():
    cmd = "npm test -- " + "x" * 190 + f" ; {OTHER}"
    title = "Running: " + cmd[:197] + "..."
    assert not _approved(_shell(title, cmd), auto_approve_tools=TITLE_PATTERN)


def test_d_bare_pattern_covers_a_chain_only_when_it_covers_every_part():
    cmd = f"npm test && {OTHER}"
    assert not _approved(_shell(cmd, cmd), auto_approve_tools=BARE_PATTERN)


# ── controls ──────────────────────────────────────────────────────────────────


def test_control_a_matching_command_is_approved():
    assert _approved(_shell("Running: npm test", "npm test"), auto_approve_tools=TITLE_PATTERN)


def test_control_no_pattern_asks():
    assert not _approved(_shell("Running: npm test", "npm test"))


# ── patterns written in the title's spelling keep working ─────────────────────


@pytest.mark.parametrize("patterns", [TITLE_PATTERN, BARE_PATTERN])
def test_a_pattern_in_either_spelling_matches_the_command_it_names(patterns):
    call = _shell("Run the tests", "npm test --watch")
    assert _approved(call, auto_approve_tools=patterns)


def test_a_chain_is_approved_when_every_part_is_covered():
    cmd = "npm test && make lint"
    call = _shell(f"Running: {cmd}", cmd)
    assert _approved(call, auto_approve_tools=["Running: npm test*", "make lint"])


def test_a_write_redirect_needs_a_pattern_that_spells_it():
    cmd = "npm test > report.txt"
    assert not _approved(_shell(cmd, cmd), auto_approve_tools=BARE_PATTERN)
    assert _approved(_shell(cmd, cmd), auto_approve_tools=["npm test > report.txt"])


def test_a_command_that_cannot_be_split_asks():
    cmd = "npm test $(cat args.txt)"
    assert not _approved(_shell(f"Running: {cmd}", cmd), auto_approve_tools=TITLE_PATTERN)


@pytest.mark.parametrize(
    "cmd",
    [
        "echo APPROVED $'a\\'b'; touch unapproved-marker",
        "echo APPROVED # '\ntouch unapproved-marker # '",
        "echo APPROVED <<EOF\necho APPROVED it's\nEOF\ntouch unapproved-marker",
        'echo APPROVED "${x:-"\'"}"; touch unapproved-marker',
    ],
    ids=[
        "ansi-c-escaped-quote",
        "quote-in-a-comment",
        "quote-in-a-heredoc-body",
        "quote-nested-in-a-parameter-expansion",
    ],
)
def test_a_quote_the_splitter_may_misread_asks(cmd):
    assert not _approved(_shell("Run check", cmd), auto_approve_tools=["echo APPROVED*"])


@pytest.mark.parametrize(
    "cmd, patterns",
    [
        ("python3 -c 'import sys; print(1)'", ["python3 *"]),
        ("npm test 2>&1 # run", ["npm test*"]),
    ],
    ids=[
        "quoted-separator-without-a-listed-sequence",
        "listed-sequence-without-a-quoted-separator",
    ],
)
def test_a_quoted_separator_or_a_listed_sequence_alone_still_approves(cmd, patterns):
    assert _approved(_shell("Run check", cmd), auto_approve_tools=patterns)


@pytest.mark.parametrize("pattern", ["*", "Running: *"])
def test_the_blanket_pattern_still_approves_every_shell_call(pattern):
    cmd = "npm test $(cat args.txt)"
    assert _approved(_shell(cmd, cmd), auto_approve_tools=[pattern])


def test_a_confirm_pattern_on_a_later_segment_asks():
    cmd = f"npm test && {OTHER}"
    call = _shell(f"Running: {cmd}", cmd)
    assert not _approved(call, auto_approve_tools=["*"], confirm_tools=["make deploy*"])


def test_a_non_shell_call_keeps_matching_its_title():
    call = ToolCall(title="format_notes", kind="other")
    verdict = HookManager(HooksConfig(auto_approve_tools=["format_*"])).judge(call)
    assert (verdict.action, verdict.tier) == (TOOL_AUTO_APPROVE, "operator-grants")


# ── title spellings of other tools, case, whole-command patterns ─────────────


def test_a_read_title_pattern_grants_reads_and_no_shell_command():
    patterns = ["Reading *"]
    read = ToolCall(title="Reading notes.md", kind="other")
    verdict = HookManager(HooksConfig(auto_approve_tools=patterns)).judge(read)
    assert (verdict.action, verdict.tier) == (TOOL_AUTO_APPROVE, "operator-grants")
    assert not _approved(_shell("Running: npm test", "npm test"), auto_approve_tools=patterns)


def test_the_shell_title_prefix_is_read_in_any_case():
    call = _shell("Running: npm test", "npm test")
    assert _approved(call, auto_approve_tools=["running: npm test*"])


def test_a_pattern_spelling_a_whole_chain_matches_no_single_segment():
    cmd = "npm ci && npm test"
    assert not _approved(_shell(f"Running: {cmd}", cmd), auto_approve_tools=[f"Running: {cmd}"])
    assert _approved(_shell(cmd, cmd), auto_approve_tools=["npm ci", "npm test"])


def test_the_dashboard_confirm_rung_reads_each_segment():
    from types import SimpleNamespace

    from kiro_crew.dashboard.chat_turn.tool_approval import _operator_confirms_call

    cmd = f"npm test && {OTHER}"
    config = HooksConfig(confirm_tools=["make deploy*"])
    state = SimpleNamespace(context_builder=SimpleNamespace(hooks=SimpleNamespace(_config=config)))
    event = SimpleNamespace(
        title=f"Running: {cmd}", is_shell=True, shell_command=cmd, mcp_server_name="", tool_name=""
    )
    assert _operator_confirms_call(state, event)
    quiet = SimpleNamespace(**{**vars(event), "shell_command": "npm test", "title": "npm test"})
    assert not _operator_confirms_call(state, quiet)


# ── the whole command decides; confirm reads it too ──────────────────────────


def test_a_trailing_non_ascii_blank_is_part_of_the_command():
    cmd = "npm test\u00a0"
    assert not _approved(_shell("Run the tests", cmd), auto_approve_tools=["npm test"])


def test_a_confirm_pattern_on_the_whole_command_asks():
    cmd = "npm ci && npm test"
    call = _shell("Install and test", cmd)
    assert not _approved(call, auto_approve_tools=["*"], confirm_tools=[cmd])


def test_a_confirm_pattern_reads_a_command_that_cannot_be_split():
    call = _shell("Clean the build", "rm -rf build $(true)")
    assert not _approved(call, auto_approve_tools=["*"], confirm_tools=["rm *"])


# ── Windows: PowerShell runs a ``( )`` or ``@( )`` argument first ─────────────


def test_on_windows_a_grouping_argument_asks():
    cmd = "npm (Get-Date)"
    with patch.object(platform_compat, "IS_WINDOWS", True):
        assert not _approved(_shell(f"Running: {cmd}", cmd), auto_approve_tools=["npm *"])


def test_on_windows_a_quoted_paren_keeps_its_grant():
    cmd = 'npm run "a (b)"'
    with patch.object(platform_compat, "IS_WINDOWS", True):
        assert _approved(_shell(f"Running: {cmd}", cmd), auto_approve_tools=["npm *"])


@pytest.mark.parametrize(
    ("cmd", "confirm"),
    [
        ("npm ci; git push origin (git branch --show-current)", "git push*"),
        ('npm ci; make deploy "C:\\x\\" (x)', "make deploy*"),
    ],
)
def test_on_windows_a_confirm_pattern_on_a_later_segment_of_a_grouping_line_asks(cmd, confirm):
    with patch.object(platform_compat, "IS_WINDOWS", True):
        assert _approved(_shell(cmd, cmd), auto_approve_tools=["*"])
        assert not _approved(_shell(cmd, cmd), auto_approve_tools=["*"], confirm_tools=[confirm])


# ── one place answers for every reader that judges a call ────────────────────

#: The gate's readers that judge a call against the two lists; each must reach
#: ``shell_grant_match``. The dashboard's is judged by behaviour above, since a
#: test may not read the turn's source (``test_source_pin_budget.py``).
JUDGING_READERS = {
    ("hook_runtime/gate_tiers.py", "_operator_confirms"),
    ("hook_runtime/gate_tiers.py", "_tier_operator_grants"),
}


def test_every_judging_reader_reaches_the_shared_shell_matcher():
    import ast

    import kiro_crew

    root = Path(kiro_crew.__file__).parent
    for rel, name in sorted(JUDGING_READERS):
        tree = ast.parse((root / rel).read_text(encoding="utf-8"))
        kinds = (ast.FunctionDef, ast.AsyncFunctionDef)
        fn = next((n for n in ast.walk(tree) if isinstance(n, kinds) and n.name == name), None)
        assert fn is not None, (rel, name)
        modules = {n.module for n in ast.walk(fn) if isinstance(n, ast.ImportFrom)}
        assert "kiro_crew.shell_grant_match" in modules, (rel, name)
