"""A hand-written ``hooks.auto_approve_tools`` pattern for shell is matched against
the command that runs, one segment at a time (``kiro_crew.shell_grant_match``).

Every case judges a call through a fresh :class:`HookManager`, the way the gate
judges it, with no governance installed.
"""

from __future__ import annotations

from pathlib import Path

import pytest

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


@pytest.mark.parametrize("pattern", ["*", "Running: *"])
def test_the_blanket_pattern_still_approves_every_shell_call(pattern):
    cmd = f"npm test && {OTHER}"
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


# ── syntax the splitter does not model asks; confirm reads the whole command ──


@pytest.mark.parametrize("cmd", ["echo $'a' ; make lint", "cat <<E\nline\nE\nmake lint"])
def test_a_command_with_unmodelled_quoting_asks(cmd):
    assert not _approved(_shell(cmd, cmd), auto_approve_tools=["echo *", "cat *", "make lint"])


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


# ── one place answers for every reader of the two lists ──────────────────────

#: Every function in ``src/kiro_crew`` that reads ``auto_approve_tools`` or
#: ``confirm_tools`` off a hooks config. A shell call reaches the two lists only
#: through ``kiro_crew.shell_grant_match``; a new reader must be added here on purpose.
KNOWN_READERS = {
    ("hook_runtime/gate_tiers.py", "_operator_confirms", "confirm_tools"),
    ("hook_runtime/gate_tiers.py", "_tier_operator_grants", "auto_approve_tools"),
    ("hook_runtime/hook_manager.py", "_grants", "auto_approve_tools"),
    ("hook_runtime/hook_manager.py", "_on_config_change", "auto_approve_tools"),
    ("hook_runtime/hook_manager.py", "_on_config_change", "confirm_tools"),
    ("hook_runtime/hook_types.py", "to_dict", "auto_approve_tools"),
    ("hook_runtime/hook_types.py", "to_dict", "confirm_tools"),
    ("slack/gateway_runtime/tool_policy.py", "_build_heartbeat_hooks", "confirm_tools"),
    ("dashboard/chat_turn/tool_approval.py", "_operator_confirms_call", "confirm_tools"),
}
#: The readers that judge a call; each must reach ``shell_grant_match``.
JUDGING_READERS = {
    ("hook_runtime/gate_tiers.py", "_operator_confirms"),
    ("hook_runtime/gate_tiers.py", "_tier_operator_grants"),
    ("dashboard/chat_turn/tool_approval.py", "_operator_confirms_call"),
}


def _readers():
    import ast

    import kiro_crew

    root = Path(kiro_crew.__file__).parent
    found: dict[tuple[str, str, str], ast.AST] = {}
    for path in root.rglob("*.py"):
        if "tests" in path.parts:
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        rel = path.relative_to(root).as_posix()
        for fn in ast.walk(tree):
            if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            for node in ast.walk(fn):
                attr = None
                if isinstance(node, ast.Attribute) and isinstance(node.ctx, ast.Load):
                    attr = node.attr
                elif (
                    isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Name)
                    and node.func.id == "getattr"
                    and len(node.args) >= 2
                    and isinstance(node.args[1], ast.Constant)
                ):
                    attr = node.args[1].value
                if attr in ("auto_approve_tools", "confirm_tools"):
                    found[(rel, fn.name, attr)] = fn
    return found


def test_every_reader_of_the_grant_lists_is_known():
    assert set(_readers()) == KNOWN_READERS


def test_every_judging_reader_reaches_the_shared_shell_matcher():
    import ast

    readers = _readers()
    for rel, name in JUDGING_READERS:
        fn = next(f for (r, n, _), f in readers.items() if (r, n) == (rel, name))
        modules = {n.module for n in ast.walk(fn) if isinstance(n, ast.ImportFrom)}
        assert "kiro_crew.shell_grant_match" in modules, (rel, name)


# ── the trust matcher asks for commands it cannot split the way the shell does ──


@pytest.mark.parametrize("quote", ["'", '"'])
def test_a_quote_inside_a_comment_does_not_join_two_lines(quote):
    cmd = f"npm test #{quote}\n{OTHER}\n#{quote}"
    assert not _approved(_shell(cmd, cmd), auto_approve_tools=BARE_PATTERN)


def test_a_chat_trust_grant_does_not_join_two_lines_either():
    from kiro_crew.trust_patterns import matches_trusted_pattern

    assert matches_trusted_pattern(f"npm test #'\n{OTHER}\n#'", {"npm test*"}) is None
    assert matches_trusted_pattern("npm test --watch", {"npm test*"}) == "npm test*"


@pytest.mark.parametrize("blank", ["\u00a0", "\r", "\v"])
def test_a_segment_that_is_not_ascii_blanks_must_match_too(blank):
    cmd = f"npm test ;{blank}"
    assert not _approved(_shell(cmd, cmd), auto_approve_tools=BARE_PATTERN)


def test_a_segment_of_spaces_is_still_skipped():
    cmd = "npm test ;  "
    assert _approved(_shell(cmd, cmd), auto_approve_tools=BARE_PATTERN)


def test_a_confirm_list_asks_for_a_command_it_cannot_split():
    call = _shell("Build it", "make $(cat target)")
    assert not _approved(call, auto_approve_tools=["*"], confirm_tools=["rm *"])
    assert _approved(call, auto_approve_tools=["*"])


def test_a_confirm_pattern_reads_a_command_with_leading_blanks():
    call = _shell("Clean", "  rm -rf build")
    assert not _approved(call, auto_approve_tools=["*"], confirm_tools=["rm *"])


def test_the_dashboard_confirm_rung_asks_for_a_command_it_cannot_split():
    from types import SimpleNamespace

    from kiro_crew.dashboard.chat_turn.tool_approval import _operator_confirms_call

    config = HooksConfig(confirm_tools=["rm *"])
    state = SimpleNamespace(context_builder=SimpleNamespace(hooks=SimpleNamespace(_config=config)))
    event = SimpleNamespace(
        title="Build it",
        is_shell=True,
        shell_command="make $(cat target)",
        mcp_server_name="",
        tool_name="",
    )
    assert _operator_confirms_call(state, event)


@pytest.mark.parametrize(
    "cmd",
    [
        f"git log # it's\n{OTHER}",
        f"cat <<E\nit's\nE\n{OTHER}",
        f"echo $'a' ; {OTHER}",
    ],
)
def test_a_confirm_list_asks_when_the_split_cannot_be_judged(cmd):
    call = _shell("Look around", cmd)
    assert not _approved(call, auto_approve_tools=["*"], confirm_tools=["make deploy*"])


def test_a_blank_looking_segment_is_never_matched_by_a_one_character_glob():
    cmd = "npm test ;\u00a0"
    assert not _approved(_shell(cmd, cmd), auto_approve_tools=["npm test", "?"])


def test_a_quoted_multiline_message_keeps_its_grant():
    cmd = 'git commit -m "Subject\n\nBody line"'
    assert _approved(_shell(cmd, cmd), auto_approve_tools=["git *"])


def test_a_confirm_pattern_reads_a_command_with_trailing_blanks():
    call = _shell("Lint", "  make lint  ")
    assert not _approved(call, auto_approve_tools=["*"], confirm_tools=["make lint"])


def test_a_line_continuation_asks():
    cmd = "npm test \\\n  --watch"
    assert not _approved(_shell(cmd, cmd), auto_approve_tools=BARE_PATTERN)
