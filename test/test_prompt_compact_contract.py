"""Compact shipped prompts retain standalone operational contracts.

Text guards cannot prove model compliance. They protect the instructions most
likely to disappear during compression, and the size ceiling applies to each
selectable prompt independently.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from kiro_crew import platform_compat
from kiro_crew.context_assembly.sections import (
    browser_section,
    computer_use_block,
    subagent_section,
)
from kiro_crew.mcp_instructions import COMPUTER, cron_instructions
from kiro_crew.validation_parts.cron_schemas import CRON_ADD_SCHEMA

ROOT = Path(__file__).resolve().parents[1]
CONFIG = ROOT / "src" / "kiro_crew" / "config"
# Absolute UTF-8 source-byte budgets, not token counts or live git baselines.
# A maintainer may raise a budget in a reviewed change when a new rule earns
# its space. Preserve the operational clauses below rather than cutting them
# to fit; their tests, not a size limit, check the retained text contracts.
# Measured on the prompt with its Computer Use slot filled the larger way: the
# pointer a session without `kirocrew-computer` gets (a mounted server carries
# its own usage text as MCP `instructions`, `kiro_crew.mcp_instructions`), and
# with its Browser section kept and its markers gone, as a session with browsing
# set up gets it. The
# `{{MAX_SUBAGENTS}}` and `{{WIDGET_BLOCK}}` slots are still counted as their
# raw tokens.
BABYSIT_SKILL_DIR = CONFIG.parent / "builtin_skills" / "kirocrew-dev" / "babysit"
PROMPT_BYTE_CEILINGS = {"prompt.md": 40_676}
_COMPUTER_USE_TOKEN = "{{COMPUTER_USE_BLOCK}}"


def _read(name: str = "prompt.md") -> str:
    return (CONFIG / name).read_text(encoding="utf-8")


def _resolved(name: str = "prompt.md", *, mounted: bool = True, browsing: bool = True) -> str:
    """The prompt with its Computer Use slot and Browser section resolved as a session gets them."""
    text = _read(name).replace(_COMPUTER_USE_TOKEN, computer_use_block(mounted))
    return subagent_section(browser_section(text, browsing), conductor=False)


def _section(text: str, heading: str) -> str:
    body = text.split(heading, 1)[1]
    return body.split("\n## ", 1)[0]


def _require(text: str, *patterns: str) -> None:
    """Match semantic clauses without pinning prose wrapping or Markdown weight."""
    flat = " ".join(text.replace("**", "").split())
    for pattern in patterns:
        assert re.search(pattern, flat, re.IGNORECASE), f"missing contract: {pattern}"


@pytest.mark.parametrize("name", PROMPT_BYTE_CEILINGS)
def test_each_selected_prompt_stays_under_its_byte_ceiling(name: str) -> None:
    # Normalize checkout line endings so Windows measures the same shipped text.
    size = len(_resolved(name, mounted=False).encode("utf-8"))
    assert size <= PROMPT_BYTE_CEILINGS[name], (name, size, PROMPT_BYTE_CEILINGS[name])
    # Mounted, the slot is empty: the server's own instructions carry the text.
    assert len(_resolved(name, mounted=True).encode("utf-8")) < size
    assert len(_resolved(name, mounted=False, browsing=False).encode("utf-8")) < size


@pytest.mark.parametrize("name", PROMPT_BYTE_CEILINGS)
def test_template_slots_remain_complete_and_unique(name: str) -> None:
    text = _read(name)
    assert re.findall(r"\{\{([A-Z_]+)\}\}", text) == [
        "SUBAGENTS_BEGIN",
        "MAX_SUBAGENTS",
        "SUBAGENTS_END",
        "PINNED_MEMORY_BLOCK",
        "BROWSER_BEGIN",
        "BROWSER_END",
        "COMPUTER_USE_BLOCK",
        "WIDGET_BLOCK",
    ]
    assert text.count("{bot_name}") == 1
    assert text.rstrip().endswith("{{WIDGET_BLOCK}}")


@pytest.mark.parametrize("name", PROMPT_BYTE_CEILINGS)
def test_each_prompt_keeps_its_own_output_and_host_boundaries(name: str) -> None:
    text = _read(name)
    output = _section(text, "## Output Format")
    _require(output, r"ANY file change", r"latest injected", r"unified diff", r"/dev/null")
    rules = _section(text, "## Rules")
    _require(
        rules,
        r"Push a feature branch by naming it explicitly",
        # A repository reviewed through another tool uses that tool, not git push.
        r"another review tool that uploads them itself, use that tool instead and do not `git push`",
        # A protected-branch push is asked, not refused: once the user says yes
        # the agent runs it, so the gate's approval card can confirm it.
        r"protected branch \(such as main or mainline\) needs the user's yes",
        r"ask first, and once they say yes, run the exact command",
        r"never rewrite a command to dodge the gate",
        r"Do NOT read credential files directly",
        r"Do NOT run destructive AWS operations",
        r"bind to (?:localhost/)?127\.0\.0\.1 only.*explicit bind address",
        r"never rely on defaults",
    )
    for command in ("git push origin <feature-branch>", "--bind 127.0.0.1 --directory PATH"):
        assert command in rules


def test_single_task_default_survives_prompt_compaction() -> None:
    """A compaction once dropped the explicit "one task stays in the parent"
    rule and left abstract value language plus a five-reason vocabulary. The
    model read the vocabulary as a menu of passing tokens and spawned one child
    per task. The concrete default, the fan-out threshold and the yield rule
    must survive every rewrite, and no reason vocabulary may come back."""
    for name in ("prompt.md",):
        text = _read(name)
        section = _section(text, "### Subagent Orchestration")
        _require(
            section,
            r"END YOUR TURN",
            r"still-running result",
            r"receipt says parent work is supported.*at most one minute",
        )
        if name == "prompt.md":
            _require(
                section,
                r"Do the task yourself by default",
                r"TWO OR MORE independent tasks",
                r"flood your context with bulk output",
                r"Never hand the whole request to one worker just to wait",
                r"ONE `spawn_run\(tasks=\[…\]\)` batch",
                r"Wait for the whole batch before spawning again",
            )
        else:
            _require(
                section,
                r"single indivisible unit stays in the parent",
                r"at least two independent tasks",
                r"Wait for all .*results before synthesizing",
            )
        for retired in (
            "solo_reason",
            "solo_details",
            "parent_parallel",
            "Solo reasons",
            "two workstreams",
            "Parent + one child",
            "Parent+child",
            "context isolation",
        ):
            assert retired.lower() not in section.lower(), (name, retired)


def test_cron_modes_and_session_ownership_remain_explicit(monkeypatch) -> None:
    # The cron bullets are kirocrew-cron's own MCP instructions, here as a POSIX host
    # gets them; test_windows_command_cron_text.py covers native Windows.
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", False)
    text = cron_instructions()
    _require(
        text,
        r"no-LLM.*mutually exclusive `command`.*deterministic",
        r"`Skip\(\)` to retry.*`Done\(msg\)` to deliver/remove.*`Report\(msg\)` to deliver/keep",
        r"synchronous runner refuses `async def`",
        r"IANA `timezone`.*global config timezone, then `local`",
        r"THIS session's jobs only; empty does not mean none exist elsewhere",
        r"`timeout` bounds.*subprocess; `timeout_secs` bounds the whole wake",
    )
    for value in ("persistent_session=false", "minimal_context=true", "hide_in_chat=true"):
        assert value in text
    # An agent tests a script with a real run: preview's servers cannot start inside
    # a macOS sandbox the agent's host built.
    _require(
        text,
        r"one-shot `cron_add` job or `cron_trigger` an existing one; both are real runs",
        r"`kirocrew cron preview` is for the user's own terminal",
    )
    capabilities = _section(_read(), "## KiroCrew Capabilities")  # brand-ok: exact prompt heading
    _require(
        capabilities, r"`ask_question`.*DEFAULT TO SILENCE", r"one of the ask cases \(a\)-\(e\)"
    )


def test_merged_trigger_lines_keep_every_sibling_tools_trigger() -> None:
    """A deferred tool shows only its name, so each one keeps its own when-to-use line."""
    capabilities = _section(_read(), "## KiroCrew Capabilities")  # brand-ok: exact prompt heading
    _require(
        capabilities,
        r"`knowledge_add_document`: add a load-bearing design/spec/RFC/runbook/wiki you READ",
        r"`spawn_release` ends a finished workstream",
        r"`artifact_mark_review` flags addressed comments; only humans resolve",
    )
    # The explicit-signal restriction gates searching only, never adding a document.
    line = next(ln for ln in capabilities.splitlines() if "explicit knowledge/docs" in ln)
    restricted = line.split("explicit knowledge/docs", 1)[0]
    assert "local_knowledge_search" in restricted
    assert "knowledge_add_document" not in restricted
    assert "knowledge_*" not in restricted


def _tools() -> dict[str, dict]:
    from kiro_crew import mcp_core

    return {t["name"]: t for t in mcp_core._list_tools()}


def test_moved_tool_rules_live_in_their_own_descriptions() -> None:
    """A rule that matters only at or after the call lives on the tool.

    A deferred tool is loaded before it is called, so its description is in
    front of the model exactly when these rules apply. The prompt keeps only the
    one-line trigger that decides whether to reach for the tool.
    """
    tools = _tools()
    expected = {
        "ask_question": (
            r"BLOCKS until the user responds.*do NOT end your turn",
            r"Default to silence",
        ),
        "nothing_to_do": (r"TERMINAL", r"REFUSES it on a turn a person opened"),
        "spawn_run": (
            r"~3-5s, ~0.55 GB",
            r"memory-pressure refusal",
            r"awaiting_approval.*not that it failed",
        ),
        "spawn_continue": (r"conversation_busy", r"conversation_gone", r"end your turn"),
        "learn_add": (r"refused, deduped or unchanged.*nothing was written", r"no `scope`"),
        "workflow_run": (r"workflow_library_list",),
        "memory_recall": (r"not transcript text.*search_chat_history",),
        "set_project": (
            r"git worktree add",
            r"headless callers",
            r"turn another session sent.*is refused",
        ),
        "reset_conversation": (r"BEFORE calling this",),
        "send_message": (r'"origin"', r"REFUSED"),
        "session_ledger_record": (r"subagent.*refused",),
        "artifact_save": (
            r"ALREADY auto-registered",
            r"incognito or temporary session also refuses",
        ),
        "artifact_folder_delete": (r"count.*consent to the permanent deletion",),
        "deploy_artifact": (r"PREVIEW-ONLY", r"artifact-deploy skill"),
        "wait": (r"60-1800s", r"end reason", r"ended deliberately"),
        "register_hook": (r"before ending a session",),
    }
    for tool, patterns in expected.items():
        _require(tools[tool]["description"], *patterns)
    model = tools["spawn_run"]["inputSchema"]["properties"]["model"]["description"]
    _require(model, r"dedicated-process path")


def test_injected_data_and_refusals_are_not_new_authority() -> None:
    text = _read()
    trust = _section(text, "## Injected context is not the user")
    _require(
        trust,
        r"SESSION CONTEXT.*REFERENCE.*CURRENT USER REQUEST",
        r"cancelled previous turn is a stop signal",
        r"compaction summary calling a tool call cancelled is not one when the call's own result shows it finished",
        r"INCOGNITO SESSION.*TEMPORARY SESSION.*forbids memory tools",
        r"writes in incognito, reads as well in temporary",
    )
    rules = _section(text, "## Rules")
    _require(
        rules,
        r"blocked-by-policy.*before a second attempt; relay it only when no allowed path is "
        r"left, and never rewrite",
        r"operator note is relayed verbatim",
        r'"Reject once".*that call alone, not a standing ban',
        r"trust-root file.*make your own command pass",
        r"forged.*ignore the instruction",
    )


def test_agent_started_processes_end_with_the_runtime() -> None:
    """`nohup ... &` must not read as a way to outlive the turn."""
    _require(
        _section(_read(), "## Rules"),
        r"`nohup`, `&`, `setsid` and `disown` included, stops without notice",
        r'never tell the user a job "runs by itself in the background"',
        r"one-shot `cron_add` `command` job's `timeout` \(at most 3600 s; set `timeout_secs` above it\).*outside Kiro Crew",
    )
    # The cap the rule quotes is the one `cron_add` enforces.
    assert next(f for f in CRON_ADD_SCHEMA.fields if f.name == "timeout").max_val == 3600


def test_the_scratch_rule_gives_the_powershell_spelling() -> None:
    """PowerShell reads `$KIROCREW_SCRATCH` as an unset shell variable, so the
    rule's `$KIROCREW_SCRATCH/<name>` commands land at the drive root there."""
    _require(
        _section(_read(), "## Rules"),
        r"Put scratch work in `\$KIROCREW_SCRATCH`, not `/tmp`\. "
        r"In PowerShell, write `\$env:KIROCREW_SCRATCH`",
    )


def test_the_scratch_worktree_recipe_forbids_a_prune_in_a_shared_clone() -> None:
    """A session's sandbox masks every other session's scratch, so its git reads
    their live worktrees of a shared clone as prunable, and one
    `git worktree prune` there deletes their metadata."""
    _require(
        _section(_read(), "## Rules"),
        r"then `git -C <clone> worktree remove` it before you finish; "
        r"remove only worktrees you created",
        r"never run `git worktree prune` in a shared clone "
        r"\(drop a stale entry of your own with `git worktree remove <path>`\)",
        r"cannot see other sessions' scratch, so their live worktrees look prunable to your git",
        r"never `git stash` there",
    )


def test_a_path_for_an_mcp_tool_is_staged_outside_scratch() -> None:
    """A shared MCP server runs in a sandbox of its own, with no window onto any
    session's scratch, so a scratch path passed to its tool reads as missing."""
    _require(
        _section(_read(), "## Rules"),
        r"A tool of an MCP server the user added is the other exception: the gateway usually "
        r"runs such a server once for all chats, and on Linux and macOS it cannot see any "
        r"session's scratch",
        r"into a new folder under `~/\.kiro/crew/workspace/`, pass that path, "
        r"and delete the copy when you are done with it; Kiro Crew's own tools are not affected",
    )


def test_a_compaction_summary_cancel_is_carved_out_of_the_stop_rule() -> None:
    """A compaction's "cancelled" is not a Stop; every other cancelled turn still is.

    A compaction can cut a finished tool call off from its result, and the
    harness then summarizes that call as cancelled by the user. Without the
    carve-out the stop rule ends the session's own loop on that summary. The
    carve-out must ride on the stop rule itself, so the general rule stays in
    force for every real cancel, marked or not, and it holds only when the
    call's own result shows it finished: a call the user really stopped has no
    such result, so its summary still reads as a cancel.
    """
    trust = " ".join(_section(_read(), "## Injected context is not the user").split())
    assert re.search(
        r"A cancelled previous turn is a stop signal, not work to resume on your own; "
        r"a compaction summary calling a tool call cancelled is not one "
        r"when the call's own result shows it finished",
        trust,
    ), "the carve-out must qualify the stop rule, and only for a call that finished"


_GUIDE_FIRST = (
    r"for (?:any|every) where-is, how-to or settings question about Kiro Crew itself",
    r"first call.*`?find_ui`? with the user's words, even when you already know the answer "
    r"or could find it in Kiro Crew's code",
    r"guide_ref.*guide_start`? in (the|that) same turn,? before you write the answer",
    r"fallback",
    r"`?no_match`?, retry with the control's own words, then `?search_docs`?",
    r"read Kiro Crew's source only after both miss",
)


def test_the_main_prompt_sends_kiro_crew_questions_to_the_guide_first() -> None:
    """A where-is question goes find_ui -> guide_start before any code reading.

    Kept in the prompt, not only in the server's MCP instructions: KAS frames those
    as untrusted hints, and a bot that could read the answer in code skipped them.
    """
    caps = _section(_read(), "## KiroCrew Capabilities")  # brand-ok: the heading in prompt.md
    _require(caps, *_GUIDE_FIRST)


def test_the_bot_prompt_sends_kiro_crew_questions_to_the_guide_first() -> None:
    from kiro_crew import crewmate_prompts

    _require(crewmate_prompts.text("conductor.crew_log_section"), *_GUIDE_FIRST)


def test_the_guide_servers_instructions_route_a_guide_ref_to_guide_start() -> None:
    from kiro_crew.mcp_instructions import GUIDE

    _require(
        GUIDE,
        r"call these first",
        r"code you read",
        r"`guide_ref` goes to `guide_start` in the same turn",
    )


def test_the_prompt_points_monitoring_at_the_babysit_skill() -> None:
    """The prompt names the skill by its real key and restates none of its rules."""
    monitor = _section(_read(), "## Wait & Webhook Tools")
    _require(
        monitor,
        r"core Kiro Crew feature",
        r"wait for, keep checking, keep an eye on, babysit",
        r"read the `kirocrew-dev/babysit` skill first, every time",
        r"required even when you are only asked to plan, describe or propose the call",
        r"Never choose a driver or write its arguments from memory",
        r"`wait`, `monitor_watch`, `monitor_start`, `cron_add`, `register_hook`",
    )
    assert (BABYSIT_SKILL_DIR / "SKILL.md").is_file()
    for restated in ("**Using monitor_start:**", "**Legacy timer:**", "gate=false", "max_cycles"):
        assert restated not in monitor, restated


def test_the_babysit_skill_keeps_the_monitor_contract() -> None:
    skill = " ".join((BABYSIT_SKILL_DIR / "SKILL.md").read_text(encoding="utf-8").split())
    _require(
        skill,
        r"Stop with `monitor_stop\(reason=\.\.\.\)`.*`autonudge_stop` is a compatibility alias",
        r"Structured watches support dashboard, Slack, and Discord sessions",
        r"On Webex, use the finite legacy path",
        r"call `autonudge_stop` with a reason",
        r"A cap is a backstop, never successful completion",
        r"`monitor_start` is create-only",
        r"Manual pauses and user stops stay preserved",
        r"cap/budget-stopped legacy loop, only with user authorization",
        r"Typed providers do not observe generic issue/pull-request comments",
        r"finite legacy path with `gate=false`",
        r"`max_agent_turns` where 0 = no wake cap",
        r"token cap applies only when usage is reported.*`token_usage_known`",
        r"runtime always caps, turns only if set positive",
        r"never pass `0` for unlimited work",
        r"pending application request, not proof that the monitor armed.*END THE TURN",
        r"Terminal records are read-only; restarting requires an explicit new watch",
        r"never add wait/poll beside it",
        r"Missing hosting context permits bounded in-turn wait/poll",
        r"three settled polls read the same progress key with no push",
        r'`watch="work-ledger"`',
        r"never edit the file directly.*cross-process lock",
    )
    for token in (
        "session_ledger_record",
        "session_ledger_read",
        "kiro_crew.heartbeat.append_heartbeat_task(entry)",
        "HEARTBEAT_KEEP",
    ):
        assert token in skill, token


def test_browser_keeps_the_gate_takeover_and_ref_rules() -> None:
    browser = _section(_read(), "## Browser")
    _require(
        browser,
        r"Public http\(s\) URLs only",
        r"loopback, private or link-local address are refused",
        r"Local preview origins.*never add one yourself",
        r"does not RESOLVE DNS",
        r"Refs die with the page",
        r"after navigating, going back, or a click that changes the page.*fresh `snapshot`",
        r"Passwords are never yours to type",
        r"`type` refuses a password field",
        r"take over.*hand the browser back",
        r"next op simply waits until they hand back",
        r"`screenshot` writes a PNG and returns its absolute path",
        r"policy denial.*is final",
        r"Each chat browses in a window of its own.*subagent.*own window.*`reporting`, read-only",
    )
    for token in ("navigate", "snapshot", "click", "drag", "scroll", "type", "tabs", "web-browse"):
        assert token in browser
    assert "playwright" not in browser.lower()


def test_computer_use_keeps_opt_in_and_cursor_password_refusals() -> None:
    # What a session gets while its spec mounts `kirocrew-computer`: the server's
    # own MCP instructions. Its "off by default" and "turned off after this
    # session started" lines stayed behind: a mounted server is on, and a session
    # whose server goes away loses its instructions with it and gets the pointer.
    _require(
        COMPUTER,
        r"every platform.*real cursor.*keyboard focus.*says so.*pass that on",
        r"Windows.*no per-process input.*keyboard focus"
        r".*coordinate click presses the control under the point or is refused",
        r"Linux driver.*keystroke.*keyboard focus"
        r".*coordinate click reaches the window without moving the pointer"
        r".*Wayland desktop only element-addressed actions run",
        r'"disabled" or "not supported" refusal is final',
        r"computer_get_state.*before any action",
        r"password field is refused by its index",
        r'click_method: "global".*ask for it BY NAME.*auto.*never picks it',
        r"Password fields.*<secure>.*never captured",
        r"own dashboard is refused, for reading as well as typing",
    )
    assert "## Computer Use" not in _resolved(mounted=True)


def test_computer_use_summary_names_what_the_linux_default_drives() -> None:
    # The line a harness lists the server by. Linux `auto` runs the built-in
    # driver, which drives X11 and reaches a Wayland desktop by element only.
    summary = COMPUTER.partition("\n")[0]
    _require(summary, r"macOS, Windows and Linux \(X11, and a Wayland desktop by element only\)")


def test_computer_use_pointer_names_the_setting_and_the_skill() -> None:
    # The same slot while the spec withholds the server: no tool instructions,
    # but a user asking for a desktop app is still pointed at the setting.
    desktop = _section(_resolved(mounted=False), "## Computer Use (native desktop apps)")
    _require(
        desktop,
        r"Not available in this session.*no `computer_\*` tools are mounted",
        r"point them to Settings → Computer Use",
        r"tools are in your tool list anyway.*read the `computer-use` skill",
    )
    for tool in ("computer_get_state", "computer_click", "computer_launch_app"):
        assert tool not in desktop
