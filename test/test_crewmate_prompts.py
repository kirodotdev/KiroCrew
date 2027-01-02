"""The rules ``crewmate_prompts.json`` and the conductor's crew section are held to.

``docs/system-specs/modules/crew-mode.md`` states two rules about the text a crewmate
is told, and this file is where they are checked.

The prompt file rule: every piece in ``src/kiro_crew/crewmate_prompts.json`` is read
by an assembler, every key an assembler names exists in the file, and no sentence of
any piece is left behind as a literal in those modules. The loader itself refuses a
piece with no ``_about`` note; it cannot see the other direction (a key an assembler
asks for that the file lost), which only fails when that line runs.

The tool rule: every crewmate-only tool is named in the assembled conductor prompt,
except a short exempt list. A tool the prompt never names is one the crewmate has no
reason to know it can call.
"""

from __future__ import annotations

import ast
import re
import subprocess
import sys
from functools import lru_cache
from pathlib import Path

import pytest

from kiro_crew import crewmate_prompts

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src" / "kiro_crew"

#: The modules that assemble crewmate prompts from the file, as the spec lists them.
ASSEMBLERS: tuple[str, ...] = (
    "context_assembly/member.py",
    "mate_worker.py",
    "mate_worker_conducts.py",
    "dashboard/goal_reminder.py",
    "dashboard/goal_setup.py",
    "dashboard/mate_thread_wakes.py",
    "dashboard/mate_user_actions.py",
    "dashboard/mate_welcome.py",
    "dashboard/stale_wake.py",
    "mate_upgrade_notice.py",
    "mate_capability_catalog.py",
    "dashboard_agentic.py",
)

#: The call names an assembler reads a piece through: the two loader functions and
#: the local aliases ``member.py`` (``_prompt``, ``_fill``) and ``goal_setup.py``
#: (``T``) bind to them.
_READ_CALLS = frozenset({"text", "fill", "_prompt", "_fill", "T"})

#: A sentence shorter than this is too generic to call a copy ("Reply in chat.").
_MIN_SENTENCE = 40


def _tree(rel: str) -> ast.AST:
    return ast.parse((SRC / rel).read_text(encoding="utf-8"), filename=rel)


def _string_constants(node: ast.AST) -> list[str]:
    return [
        n.value for n in ast.walk(node) if isinstance(n, ast.Constant) and isinstance(n.value, str)
    ]


def _call_name(call: ast.Call) -> str | None:
    func = call.func
    if isinstance(func, ast.Attribute):
        return func.attr
    if isinstance(func, ast.Name):
        return func.id
    return None


def _named_keys(tree: ast.AST) -> set[str]:
    """String constants in the first argument of every read call.

    The whole argument is walked, so a key picked by a conditional
    (``T("a" if x else "b")``) yields both.
    """
    named: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and _call_name(node) in _READ_CALLS and node.args:
            named.update(_string_constants(node.args[0]))
    return named


def _keys_in_variables(tree: ast.AST, keys: frozenset[str]) -> set[str]:
    """Keys an assembler holds in a string constant and passes on by name.

    ``key = "a" if raised else "b"; text(key)`` reads both pieces without either one
    being a call argument. Any constant that IS a key counts as read here; the
    named-key check above is what catches a constant that looks like a key and is not.
    """
    return set(_string_constants(tree)) & keys


def _sentences(piece: str) -> list[str]:
    """The piece's sentences long enough to be distinctive, placeholders removed."""
    out = []
    for part in re.split(r"(?<=[.!?])\s+|\n+", piece):
        part = re.sub(r"\{[^{}]*\}", "", part).strip()
        if len(part) >= _MIN_SENTENCE:
            out.append(part)
    return out


def test_every_assembler_exists() -> None:
    """A renamed module would turn every check below into a vacuous pass."""
    missing = [rel for rel in ASSEMBLERS if not (SRC / rel).is_file()]
    assert missing == [], f"assembler modules not found: {missing}"


def test_every_key_an_assembler_names_exists() -> None:
    keys = crewmate_prompts.keys()
    unknown = sorted(
        f"{rel}: {key!r}" for rel in ASSEMBLERS for key in _named_keys(_tree(rel)) - keys
    )
    assert unknown == [], f"assemblers read pieces the file does not hold: {unknown}"


def test_every_piece_is_read_by_an_assembler() -> None:
    keys = crewmate_prompts.keys()
    read: set[str] = set()
    for rel in ASSEMBLERS:
        tree = _tree(rel)
        read |= _named_keys(tree) | _keys_in_variables(tree, keys)
    unread = sorted(keys - read)
    assert unread == [], f"pieces no assembler reads: {unread}"


@pytest.mark.parametrize("rel", ASSEMBLERS)
def test_no_sentence_of_a_piece_is_left_as_a_literal(rel: str) -> None:
    literals = _string_constants(_tree(rel))
    copies = sorted(
        f"{key}: {sentence[:60]!r}"
        for key in crewmate_prompts.keys()
        for sentence in _sentences(crewmate_prompts.text(key))
        if any(sentence in literal for literal in literals)
    )
    assert copies == [], f"{rel} keeps prompt text of its own: {copies}"


# -- every crewmate-only tool is named in the conductor prompt --------------- #

#: The server modules whose tools only a crewmate is given.
_CREWMATE_SERVERS: tuple[str, ...] = (
    "mcp_mate_tool_list.py",
    "mcp_panel_tool_list.py",
    "mcp_crew_log.py",
    "mcp_work_tool_list.py",
)
#: The guide tools a crewmate calls directly; the rest are driven by the guide skill.
_GUIDE_TOOLS: tuple[str, ...] = ("search_docs", "find_ui")
#: The session tools a crewmate dispatches its worker through.
_SESSION_TOOLS: tuple[str, ...] = (
    "session_create",
    "session_send",
    "session_read_message",
    "session_stop",
)

#: Crewmate tools the conductor prompt deliberately does not name, with why.
_EXEMPT: dict[str, str] = {
    "panel_templates": "lists panel_publish templates, called only to pick a non-default one",
    "work_brief": "a worker's tool (mcp_work.WORKER_TOOLS), never the conductor's",
    "work_report": "a worker's tool (mcp_work.WORKER_TOOLS), never the conductor's",
    "work_ledger_rebuild": "repairs a damaged or missing ledger, not part of the ordinary loop",
    "accept_eval": "named by the act-by-status rule, rendered only with the ledger (see below)",
    "work_ask_record": "named by the act-by-status rule, rendered only with the ledger (see below)",
    "offer_dashboard_page": (
        "named by its per-turn note (dashboard/page_offer.py), which is the only time "
        "the crewmate may call it"
    ),
    "restyle_as_owner": (
        "named by conductor.writing_style_line, rendered only while the Bot's writing "
        "style is in use; every Bot's chat lists the tool, which answers "
        "writing_style_off until then"
    ),
}

#: How long the preview child may run before the test gives up on it.
_PREVIEW_TIMEOUT_SECONDS = 120


def _server_tools(source: str) -> set[str]:
    """Tool names a server module declares, read from its source."""
    text = (SRC / source).read_text(encoding="utf-8")
    names = set(re.findall(r'^\s+"name":\s*"([a-z_]+)",$', text, re.MULTILINE))
    listed = re.search(r"^TOOLS: tuple\[str, \.\.\.\] = \(([^)]*)\)", text, re.MULTILINE)
    if listed:
        names |= set(re.findall(r'"([a-z_]+)"', listed.group(1)))
    return names


def _crewmate_tools() -> set[str]:
    tools = set(_GUIDE_TOOLS) | set(_SESSION_TOOLS)
    for source in _CREWMATE_SERVERS:
        tools |= _server_tools(source)
    return tools - set(_EXEMPT)


@lru_cache(maxsize=None)
def _preview(fixture: str) -> dict[str, str]:
    """Every piece the preview assembles for *fixture*, by name.

    Through ``scripts/crewmate_prompt_preview.py`` in a child process: the preview
    patches module globals to fake a configured crewmate in a throwaway data home,
    and a child keeps those patches out of this test process.
    """
    # ``-X utf8`` makes the child write UTF-8 whatever the platform's code page, so
    # the decode below matches it on Windows too.
    proc = subprocess.run(
        [
            sys.executable,
            "-X",
            "utf8",
            str(ROOT / "scripts" / "crewmate_prompt_preview.py"),
            "--fixture",
            fixture,
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=_PREVIEW_TIMEOUT_SECONDS,
        check=True,
    )
    return dict(re.findall(r"^=== (\w+) ===\n(.*?)(?=^=== \w+ ===$|\Z)", proc.stdout, re.M | re.S))


def _conductor_prompt() -> str:
    """The conductor's member section and operating mode, assembled for a crewmate."""
    pieces = _preview("all-met")
    return pieces["conductor"] + pieces["operating_mode"]


def test_the_server_scan_finds_the_known_crewmate_tools() -> None:
    """A scan that read nothing would make the naming check pass vacuously."""
    tools = _crewmate_tools()
    for name in (
        "set_goal",
        "dashboard_save",
        "crew_log_read",
        "work_ledger_record",
        "search_docs",
    ):
        assert name in tools, name
    assert len(tools) >= 30, sorted(tools)


def test_every_exempt_tool_is_still_a_crewmate_tool() -> None:
    """An exemption for a tool no server declares hides nothing and should go."""
    declared = set(_GUIDE_TOOLS) | set(_SESSION_TOOLS)
    for source in _CREWMATE_SERVERS:
        declared |= _server_tools(source)
    stale = sorted(set(_EXEMPT) - declared)
    assert stale == [], f"exempt tools no server declares: {stale}"


def test_every_crewmate_only_tool_is_named_in_the_assembled_conductor_prompt() -> None:
    prompt = _conductor_prompt()
    missing = sorted(t for t in _crewmate_tools() if not re.search(rf"\b{t}\b", prompt))
    assert missing == [], f"the crewmate conductor prompt never names: {missing}"


# Bug-bash H4: a crewmate said "Yes, I'll install Rust", hit a safety rule, then
# offered the chip "Ask for a card to let you install it", which no card kind can
# honour. These pin the guidance that stops each step.

#: Internal words a reply written in the user's voice must not carry.
_CHIP_JARGON = ("card", "propose_change", "worker", "helper")


def _all_pieces() -> dict[str, str]:
    return {key: crewmate_prompts.text(key) for key in crewmate_prompts.keys()}


def test_the_conductor_prompt_hedges_a_gated_action_instead_of_promising_it() -> None:
    prompt = _conductor_prompt()
    assert "Promise only what you can do." in prompt
    assert "say you will try" in prompt
    # The no-loosening clause moved to ASK_CORE, which the Bot conductor gets at
    # agent rank (test_ask_core_guidance.py pins it in the rendered block).
    assert "Never offer to ask for a permission or a card" not in prompt


def test_a_blocked_command_is_handed_over_as_the_run_yourself_card() -> None:
    """The fence the chat draws as RunYourselfCard (website/src/components)."""
    prompt = _conductor_prompt()
    assert "```run-yourself" in prompt
    assert '```run-yourself summary="<what it installs or does, and from where>"' in prompt
    assert "facts only, no persuasion" in prompt
    assert "If a rule blocks a command and no allowed path reaches the goal" in " ".join(
        prompt.split()
    )
    card = (ROOT / "website" / "src" / "components" / "RunYourselfCard.tsx").read_text(
        encoding="utf-8"
    )
    assert "export const RUN_YOURSELF_LANG = 'run-yourself'" in card


def test_no_piece_makes_a_flat_promise_of_a_gated_action() -> None:
    flat = re.compile(r"\bI(?:'|’)?ll (?:install|run the install|set (?:it|that) up)\b", re.I)
    offenders = sorted(key for key, text in _all_pieces().items() if flat.search(text))
    assert offenders == []


def test_the_chip_guidance_offers_only_what_the_mate_can_do() -> None:
    prompt = _conductor_prompt()
    assert "offer only what you can then do" in prompt
    assert "never ask you for a card" in prompt
    for word in _CHIP_JARGON:
        assert word in prompt.split("no internal word:", 1)[1], word


def test_the_bot_speaks_as_one_bot_and_owns_its_workers_work() -> None:
    """To the user there is one Bot: its workers are part of it, so it never says it
    cannot do a task, and no message names its inner parts."""
    words = " ".join(_conductor_prompt().split())
    assert 'From the user\'s perspective, you are a single "bot"--that is all they know.' in words
    assert "any work performed by a worker is also work performed by you." in words
    assert '"I will handle this and report back to you"' in words
    # The promise covers work a worker can do; a blocked task is still said plainly.
    assert "This is about work a worker can do. When a rule blocks a task" in words
    tail = words.split("Nothing else you write to the user says", 1)[1]
    for word in ("worker", "session", "dispatch"):
        assert word in tail.split(".", 1)[0], word


#: A Bot's inner parts, which nothing it says to the user names.
_INNER_PART = re.compile(r"\b(workers?|helpers?|sessions?|dispatch)\b", re.I)
#: An instruction to say something to the user ("before you tell the user" is a
#: condition on the Bot's own step, not something it says).
_SAY_TO_USER = re.compile(
    r"(?<!before you )\b(?:(?:tell|inform|ask|let|explain to|say to) (?:the user|them)|show them how)\b",
    re.I,
)
#: Pieces whose inner-part words, after the instruction, describe what happens
#: rather than what the Bot says.
_SAYS_NO_INNER_PART_EXEMPT = {
    # "Tell the user what needs fixing; once it is fixed, a new worker session
    # starts the server again." The instruction ends at the semicolon.
    "dispatch.worker_unusable",
}


def _inner_parts_the_bot_is_told_to_say(pieces: dict[str, str]) -> list[str]:
    found = []
    for key, text in pieces.items():
        if key in _SAYS_NO_INNER_PART_EXEMPT:
            continue
        for sentence in re.split(r"(?<=\.)\s+", " ".join(text.split())):
            for ask in _SAY_TO_USER.finditer(sentence):
                hit = _INNER_PART.search(sentence[ask.end() :])
                if hit:
                    found.append(f"{key}: {hit.group(0)!r} in {sentence[:120]!r}")
    return found


def test_no_piece_tells_the_bot_to_name_its_inner_parts_to_the_user() -> None:
    """The one-Bot rule says nothing the Bot writes names a worker, helper, session
    or dispatch; a piece sent on the same turn that tells it to say one would give
    it two orders it cannot both follow."""
    assert _inner_parts_the_bot_is_told_to_say(_all_pieces()) == []


def test_the_inner_part_check_sees_a_piece_that_names_one() -> None:
    """Positive control: the old upgrade wording is reported."""
    old = {
        "upgrade_notice": "Tell the user this in everyday words: that work you take "
        "on now goes to your worker."
    }
    assert _inner_parts_the_bot_is_told_to_say(old) == [
        "upgrade_notice: 'worker' in 'Tell the user this in everyday words: that work you "
        "take on now goes to your worker.'"
    ]


def test_no_piece_carries_an_example_chip_with_jargon() -> None:
    """An example [OPTIONS:] line in a prompt is copied verbatim by the model."""
    offenders = []
    for key, text in _all_pieces().items():
        for labels in re.findall(r"\[OPTIONS?:([^\]]*)\]", text):
            for label in labels.split("|"):
                if any(re.search(rf"\b{w}s?\b", label, re.I) for w in _CHIP_JARGON):
                    offenders.append(f"{key}: {label.strip()}")
    assert offenders == []


def test_the_worker_hands_a_blocked_command_back_for_the_user() -> None:
    text = crewmate_prompts.text("worker.principles")
    assert "When a safety rule blocks a command" in text
    assert "do not look for a way around it" not in text
    assert "and no allowed path is left, say so in your report" in text
    assert "exact command in a code block" in text
    assert "what it installs or does, and from where" in text
    assert "no persuasion" in text


# -- ledger tracking and the gated patrol, only where the ledger is mounted ---- #

#: What the patrol text must name, and what a render without the ledger must not.
_PATROL_MARKS = (
    'watch="work-ledger"',
    "every 300 seconds",
    "7 days with no ledger activity",
    "ONE final report",
)
#: The ledger verbs the tracking sentence names only where they are mounted.
_LEDGER_TOOLS = ("work_ledger_record", "work_ledger_read", "work_ledger_rebuild")


def test_the_patrol_piece_names_the_gated_ledger_watch_band_and_renewal() -> None:
    from kiro_crew.context_assembly import member

    text = member.ledger_rules_block("conductor.patrol")
    for mark in _PATROL_MARKS:
        assert mark in text, mark
    assert "Never pass gate:false on a patrol." in text
    # Bind before seed: create, then session_create, then bind, then the seed.
    order = [
        text.index("action=create"),
        text.index("2. `session_create`"),
        text.index("action=bind"),
        text.index("4. `session_send`"),
    ]
    assert order == sorted(order)
    # Every dispatched task is an item, a single one too, and a dispatch follows a
    # goal because it never opens the ledger; the refused-arm fallback stays.
    assert "a single task too" in text
    assert "It never opens your ledger: while you have none," in text
    assert "needs no item" not in text
    assert "the [Worker report] turns stay your patrol" in text


def test_both_conductors_send_one_final_report_and_leave_the_stop_to_the_gateway() -> None:
    """Bot and conductor mode end a patrol the same way: the final report in the turn
    that closes the last item, the gateway's own stop after it, and no bound for the
    model to pick (rfc-permanent-patrol.md)."""
    from kiro_crew import agent
    from kiro_crew.context_assembly import member

    bot = " ".join(member.ledger_rules_block("conductor.patrol").split())
    root = " ".join(agent._CONDUCTOR_SYSTEM_PROMPT.split())
    for text in (bot, root):
        report = text.index("in the turn that closes the last item, send the user ONE final report")
        gateway = text.index("the gateway ends your patrol itself")
        assert report < gateway
        # Only a user's stop with items still open is a separate step.
        user_stop = text.index("When the user says stop while items are open")
        assert gateway < user_stop < text.index("stop the loop with `autonudge_stop`")
        assert "The final report is your last message to the user." in text
        assert "Pass no `interval_secs`, no `max_cycles` and no `max_runtime_secs`" in text
        assert "mode=renew" not in text
    assert "stop the loop with monitor_stop" not in bot


def test_the_ledger_tracking_sentence_tracks_every_dispatched_task() -> None:
    mounted = crewmate_prompts.text("conductor.tracking_ledger")
    assert "Every task you hand to a worker" in mounted
    assert "more than one item" not in mounted


def test_the_worker_reads_its_brief_and_reports_on_its_item() -> None:
    from kiro_crew.mate_worker import mate_worker_prompt

    assert "{brief_first}" in crewmate_prompts.text("worker.principles")
    assert "**Start by calling `work_brief`" in mate_worker_prompt()
    assert "Report at each real milestone with `work_report`" in mate_worker_prompt()


def test_the_tracking_sentence_without_the_ledger_names_no_ledger_tool() -> None:
    plain = crewmate_prompts.text("conductor.tracking")
    assert not any(tool in plain for tool in _LEDGER_TOOLS)
    mounted = crewmate_prompts.text("conductor.tracking_ledger")
    assert "work_ledger_record" in mounted and "work_ledger_read" in mounted


def _render(monkeypatch: pytest.MonkeyPatch, *, ledger: bool, off: str = "config") -> str:
    """``build_member_section`` plus ``operating_mode_block``, as the session start
    joins them, with the ledger answer forced either way."""
    from types import SimpleNamespace

    from kiro_crew import context as ctx
    from kiro_crew import member_mate_tools
    from kiro_crew.context_assembly import member

    binding = SimpleNamespace(
        description="", triggers="", kiro_agent="", workspace="", member_id=""
    )
    cfg = ctx.KiroCrewConfig()
    cfg.agents["Atlas"] = binding
    monkeypatch.setattr(ctx.KiroCrewConfig, "load", staticmethod(lambda *a, **k: cfg))
    reason = "" if ledger else off
    monkeypatch.setattr(member_mate_tools, "binding_ledger_off_reason", lambda _b: reason)
    section = member.build_member_section("Atlas", include_briefing=False)
    return section + member.operating_mode_block("Atlas", ledger=ledger)


def test_a_render_with_the_ledger_teaches_tracking_and_the_gated_patrol(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from kiro_crew.context_assembly import member

    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    text = _render(monkeypatch, ledger=True)
    for mark in _PATROL_MARKS:
        assert mark in text, mark
    assert crewmate_prompts.text("conductor.tracking_ledger") in text
    assert member.ledger_rules_block("conductor.patrol") in text
    assert _READ_THE_SKILL in text


#: The words that send the crewmate to the skill's operating procedure.
_READ_THE_SKILL = "before planning work with more than one item"


def test_the_skill_line_points_at_goal_conductor_for_the_whole_procedure() -> None:
    from kiro_crew.context_assembly import member

    text = member.ledger_rules_block("conductor.patrol")
    head = text[: text.index("Tracked work:")]
    assert "`goal-conductor` skill" in head and _READ_THE_SKILL in head
    assert "follow it for dispatch, patrol, verdicts and worker debate" in head


def test_a_render_without_the_ledger_never_sends_the_crewmate_to_the_skill(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    text = _render(monkeypatch, ledger=False)
    assert _READ_THE_SKILL not in text
    assert "goal-conductor" not in text


def test_a_render_without_the_ledger_is_the_text_every_crewmate_had(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from kiro_crew.context_assembly import member

    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    text = _render(monkeypatch, ledger=False)
    for mark in _PATROL_MARKS:
        assert mark not in text, mark
    assert "monitor_start" not in text
    assert crewmate_prompts.text("conductor.tracking") in text
    assert crewmate_prompts.text("conductor.tracking_ledger") not in text
    assert member.operating_mode_block("Atlas") == crewmate_prompts.fill(
        "conductor.operating_mode", agent_label="Atlas"
    )


@pytest.mark.parametrize("off", ["config", "unreadable"])
def test_a_render_without_the_ledger_says_why_tracking_is_off(
    off: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Owner decision in docs/decisions, cases N3 and N4: no ledger text, never silently."""
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    text = _render(monkeypatch, ledger=False, off=off)
    assert crewmate_prompts.text(f"conductor.tracking_off_{off}") in text
    other = "unreadable" if off == "config" else "config"
    assert crewmate_prompts.text(f"conductor.tracking_off_{other}") not in text
    assert crewmate_prompts.text("conductor.tracking_ledger") not in text


def test_a_render_with_the_ledger_names_no_off_reason(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    text = _render(monkeypatch, ledger=True)
    assert "Tracking is off" not in text


def test_the_off_reason_follows_the_chat_spec(monkeypatch: pytest.MonkeyPatch) -> None:
    from kiro_crew import member_mate_tools

    monkeypatch.setattr(member_mate_tools, "_chat_spec", lambda _b: _conductor_spec())
    assert member_mate_tools.binding_ledger_off_reason(object()) == ""
    monkeypatch.setattr(
        member_mate_tools,
        "_chat_spec",
        lambda _b: _conductor_spec(excludedTools=["@kirocrew-work"]),
    )
    assert member_mate_tools.binding_ledger_off_reason(object()) == "config"
    monkeypatch.setattr(member_mate_tools, "_chat_spec", lambda _b: None)
    assert member_mate_tools.binding_ledger_off_reason(object()) == "unreadable"
    assert member_mate_tools.binding_ledger_off_reason(None) == "unreadable"


@pytest.mark.parametrize("mounted, backend_can_dispatch", [(False, True), (None, False)])
def test_a_turn_without_the_dispatch_tools_is_not_told_to_track_its_hand_offs(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    mounted: bool | None,
    backend_can_dispatch: bool,
) -> None:
    """The ledger is mounted but the operating-mode block is withheld (this session
    lacks the ``session_*`` mount, or the backend cannot mount it): the tracking
    sentence is the plain one, not the one about tasks handed to workers."""
    from types import SimpleNamespace

    from kiro_crew import context as ctx
    from kiro_crew import member_mate_tools
    from kiro_crew.context_assembly import member

    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    cfg = ctx.KiroCrewConfig()
    cfg.agents["Atlas"] = SimpleNamespace(
        description="", triggers="", kiro_agent="", workspace="", member_id=""
    )
    monkeypatch.setattr(ctx.KiroCrewConfig, "load", staticmethod(lambda *a, **k: cfg))
    monkeypatch.setattr(member_mate_tools, "binding_ledger_off_reason", lambda _b: "")
    monkeypatch.setattr(ctx, "_member_backend_can_dispatch", lambda *_a: backend_can_dispatch)
    text = member.build_member_section("Atlas", include_briefing=False, dispatch_mounted=mounted)
    assert crewmate_prompts.text("conductor.tracking") in text
    assert crewmate_prompts.text("conductor.tracking_ledger") not in text
    held = member.build_member_section("Atlas", include_briefing=False, dispatch_mounted=True)
    assert crewmate_prompts.text("conductor.tracking_ledger") in held


# -- which spec counts as having the ledger ---------------------------------- #


def _conductor_spec(**over: object) -> dict:
    spec: dict = {
        "mcpServers": {"kirocrew-work": {"command": "kirocrew", "args": ["mcp-work"]}},
        "tools": ["fs_read", "@kirocrew-work"],
        "allowedTools": [
            "@kirocrew-work/work_ledger_read",
            "@kirocrew-work/work_ledger_record",
        ],
    }
    spec.update(over)
    return spec


def test_a_spec_that_mounts_and_grants_the_ledger_has_it() -> None:
    from kiro_crew.member_mate_tools import spec_has_ledger_tools

    assert spec_has_ledger_tools(_conductor_spec())
    # Owner decision in docs/decisions, case N1: a ceiling that withholds the verb leaves it
    # mounted and asking for approval, so the ledger is still taught.
    assert spec_has_ledger_tools(_conductor_spec(allowedTools=["@kirocrew-work/work_ledger_read"]))
    assert spec_has_ledger_tools(_conductor_spec(allowedTools=[]))
    assert spec_has_ledger_tools(_conductor_spec(tools="*"))
    assert spec_has_ledger_tools(_conductor_spec(allowedTools=["@kirocrew-work"]))
    assert spec_has_ledger_tools(_conductor_spec(tools=["@kirocrew-work/work_ledger_record"]))


@pytest.mark.parametrize(
    "over",
    [
        pytest.param({"mcpServers": {}}, id="not-mounted"),
        pytest.param({"tools": ["fs_read"]}, id="server-not-in-tools"),
        pytest.param({"tools": ["@kirocrew-work/work_ledger_read"]}, id="only-read-selected"),
        pytest.param(
            {"mcpServers": {"kirocrew-work": {"command": "k", "disabled": True}}},
            id="muted",
        ),
        pytest.param(
            {"excludedTools": ["@kirocrew-work/work_ledger_record"]},
            id="record-excluded",
        ),
        pytest.param(
            {
                "mcpServers": {
                    "kirocrew-work": {
                        "command": "k",
                        "args": ["mcp-work"],
                        "disabledTools": ["work_ledger_record"],
                    }
                }
            },
            id="record-switched-off-on-the-entry",
        ),
    ],
)
def test_a_spec_without_the_mounted_granted_ledger_has_none(over: dict) -> None:
    from kiro_crew.member_mate_tools import spec_has_ledger_tools

    assert not spec_has_ledger_tools(_conductor_spec(**over))


def test_a_binding_whose_chat_spec_cannot_be_read_has_no_ledger(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from kiro_crew import member_mate_tools

    def boom(_b: object) -> dict:
        raise OSError("unreadable")

    monkeypatch.setattr(member_mate_tools, "_chat_spec", boom)
    assert member_mate_tools.binding_has_ledger_tools(object()) is False
    assert member_mate_tools.binding_has_ledger_tools(None) is False
    assert member_mate_tools.member_has_ledger_tools("no-such-bot") is False


def test_the_ledger_preview_fixture_renders_the_patrol_cleanly() -> None:
    """The operating mode only: the conductor section varies by platform (briefing
    reads), so the golden beside the fixture is a reading aid, not compared here."""
    proc = subprocess.run(
        [
            sys.executable,
            "-X",
            "utf8",
            str(ROOT / "scripts" / "crewmate_prompt_preview.py"),
            "--fixture",
            "ledger",
            "--piece",
            "operating_mode",
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=_PREVIEW_TIMEOUT_SECONDS,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    for mark in (*_PATROL_MARKS, _READ_THE_SKILL):
        assert mark in proc.stdout, mark


def test_how_you_work_tells_the_bot_to_close_a_finished_one_off_worker() -> None:
    """A Bot opens one worker per task; without a close rule the finished
    workers pile up in its panel as WAITING. The rule keeps open only a worker
    that gets the next step of its own task (a standing scanner)."""
    words = " ".join(crewmate_prompts.text("conductor.how_you_work").split())
    assert "once a one-off worker's report is handled" in words.lower()
    assert "close it with session_close" in words
    assert "keep open only a worker that will get the next step of its own task" in words
    assert "never close a worker that waits on the user" in words.lower()
    # The report turn names the worker's key, so the Bot can close it directly.
    assert "{key}" in crewmate_prompts.text("worker_report.session")


def test_how_you_work_tells_the_bot_not_to_wait_in_its_own_thread() -> None:
    """Every tool call in the Bot's thread rereads that whole thread, so a
    sleep loop there costs far more than the same wait on a worker."""
    words = " ".join(crewmate_prompts.text("conductor.how_you_work").split())
    assert "Never wait here with `sleep` or the `wait` tool" in words
    assert "Hand the wait to a worker or a babysit loop" in words


def test_how_you_work_leaves_the_split_to_the_shared_rule() -> None:
    """The conductor's split rule (``split_items``) is the only word on how many
    workers a task gets; a Bot line that kept work on one worker when unsure
    pushed it toward fewer workers than that rule asks for."""
    words = " ".join(crewmate_prompts.text("conductor.how_you_work").split())
    assert "keep it on one" not in words
    assert "Keep one task on one worker" not in words
    # The rest of item 2 stays.
    assert "open one worker session per independent task with ONE session_create call" in words
    assert "Then end your turn so this thread stays free" in words


def test_the_bots_patrol_dispatches_tracked_work_with_work_dispatch() -> None:
    """A Bot dispatches a tracked item in one ``work_dispatch`` call, as the conductor
    does, naming the one agent its workers run on, and records the goal first because
    a dispatch never opens its ledger."""
    from kiro_crew.context_assembly import member

    text = " ".join(member.operating_mode_block("Cove", ledger=True).split())
    assert "`work_dispatch` runs the four steps below in one call" in text
    assert "It never opens your ledger: while you have none, record the goal first" in text
    assert "`agent: kirocrew-mate-worker` with `agent_kind: template`" in text
    assert "`kirocrew-mate-worker`" in text
    assert "a single task needs no goal" not in text
    how = " ".join(crewmate_prompts.text("conductor.how_you_work").split())
    assert "in a work ledger follows the dispatch steps of your tracking rules" in how


def test_outside_trust_the_bots_patrol_keeps_the_four_pre_approved_calls() -> None:
    """``work_dispatch`` is in no Bot grant, so outside Trust each call would wait for
    an approval; there the patrol keeps the four calls it replaces, which are
    pre-approved, and does not send the Bot to ``work_dispatch``."""
    from kiro_crew.context_assembly import member

    text = " ".join(member.operating_mode_block("Cove", ledger=True, one_call=False).split())
    assert "use these four calls, not `work_dispatch`" in text
    assert "`work_dispatch` runs the four steps below in one call" not in text
    order = [text.index(w) for w in ("action=create", "2. `session_create`", "action=bind")]
    assert order == sorted(order)


@pytest.mark.parametrize(
    ("mode", "one_call"),
    [("", True), ("trust", True), ("normal", False), ("trust_reads", False), ("bogus", True)],
)
def test_only_a_bot_in_trust_is_taught_one_call_dispatch(
    mode: str, one_call: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An unset or unknown mode opens the thread in trust, as the picker reads it;
    a policy that denies trust keeps four calls."""
    from types import SimpleNamespace

    from kiro_crew import approval_mode_policy
    from kiro_crew.context_assembly import member

    monkeypatch.setattr(approval_mode_policy, "clamp_session_mode", lambda m: m)
    record = SimpleNamespace(approval_mode=mode)
    assert member.dispatches_in_one_call(record) is one_call
    assert member.dispatches_in_one_call(None) is True
    monkeypatch.setattr(approval_mode_policy, "clamp_session_mode", lambda m: "trust_reads")
    assert member.dispatches_in_one_call(record) is False


@pytest.mark.parametrize("key", ["conductor.knowledge_item", "worker.knowledge"])
def test_the_bot_and_its_worker_keep_lasting_text_in_the_bots_knowledge(key: str) -> None:
    """A Bot redid research and lost its SOPs and retros to compaction because no
    prompt it read named its own knowledge library. Both the Bot and its worker
    are told what goes there, to search it before redoing work, and what stays
    in memory instead."""
    words = " ".join(crewmate_prompts.text(key).split())
    assert "knowledge_add_document" in words
    assert "local_knowledge_search" in words
    for kind in ("SOP or runbook", "long write-up", "research result", "retro"):
        assert kind in words, kind
    assert "Before you research or write something again" in words
    assert "learn_add" in words
    # The uri is the document's identity: a date alone made one day's retros
    # replace each other.
    assert "`retro/<date>-<topic>`" in words
    assert "`retro/<date>`" not in words
    assert "only to revise that same document" in words


def test_the_knowledge_tools_carry_the_bots_exception() -> None:
    """The search tool's description and the base prompt limit the search to an
    explicit docs signal; both must also say a bot searches before it redoes
    work, or the narrower text beside the call wins over the bot's prompt."""
    from kiro_crew.mcp_tools.catalog.knowledge import schemas

    search = next(s for s in schemas() if s["name"] == "local_knowledge_search")
    assert "Bots also search before redoing research." in search["description"]
    base = (ROOT / "src" / "kiro_crew" / "config" / "prompt.md").read_text(encoding="utf-8")
    assert "a bot or its worker also searches before it redoes research" in base
    # Only a bot with a member id has a library of its own, and only its session
    # instructions say so; the text every agent reads must not promise one.
    add = next(s for s in schemas() if s["name"] == "knowledge_add_document")
    assert "except for a bot with its own library" in add["description"]
    assert "a bot's SOPs and retros are fine" in add["description"]
    assert "your instructions give you a knowledge library of your own" in base
    for text in (add["description"], base):
        assert "bot also saves" not in text and "worker also saves" not in text


@pytest.mark.parametrize("fixture, told", [("all-met", True), ("no-member-id", False)])
def test_only_a_bot_with_a_member_id_is_told_of_a_library_of_its_own(
    fixture: str, told: bool
) -> None:
    """Without a member id a document goes to the Global library, which every bot
    reads, so "only you, your workers and the owner can read it" would be false."""
    pieces = _preview(fixture)
    desk, worker = pieces["conductor"], pieces["worker_identity"]
    assert "Cove" in desk and "Cove" in worker
    assert (crewmate_prompts.text("conductor.knowledge_item") in desk) is told
    assert (crewmate_prompts.text("worker.knowledge") in worker) is told
    # The worker's shared template serves both, so it names neither.
    assert "knowledge_add_document" not in pieces["worker"]
    if not told:
        assert "knowledge library" not in desk + worker


# A Bot whose user named a skill it could not find wrote its own version of that
# skill into the brief. The rule below sends it to the lookup that answers for the
# worker's skills, in the prompt of every Bot chat and in the goal-conductor skill.

#: The tool the rule names, and the argument it tells the conductor to pass.
_SKILL_LOOKUP = "worker_capabilities"

#: A part of the rule that is missing fails its pattern, matched in lower case.
#: This checks wording, not meaning.
_NAMED_SKILL_PARTS = (
    r"a skill you cannot load yourself",
    r"answer, with the same `?agent`? and `?backend`? you will",
    r"[(:] ?its name as the `?query`?[;,]",
    r"can load that skill, (name it in the brief|write the name in the seed) as the answer names it",
    r"[,.] pass on unchanged what the (user|person) said about how to use it",
    r"\bwrite none of (its|the skill's) content",
    r"\. never write a substitute\.",
)


def _named_skill_rule(text: str, *, markdown: bool = False) -> str:
    """The one paragraph of ``text`` that says what to do with a skill the user
    names, in lower case with its line breaks folded.

    A prompt piece is one paragraph a line. A ``markdown`` reference parts its
    paragraphs with a blank line and may wrap one over several lines.
    """
    paragraphs = re.split(r"\n[ \t]*\n", text) if markdown else text.splitlines()
    hits = [
        " ".join(paragraph.split()).lower()
        for paragraph in paragraphs
        if _SKILL_LOOKUP in paragraph and "skill" in paragraph.lower()
    ]
    assert len(hits) == 1, f"expected one paragraph that names {_SKILL_LOOKUP} for a skill: {hits}"
    return hits[0]


def _missing_parts(rule: str) -> list[str]:
    return [part for part in _NAMED_SKILL_PARTS if not re.search(part, rule)]


def _dispatch_reference() -> str:
    path = SRC / "builtin_skills" / "goal-conductor" / "references" / "dispatch.md"
    return path.read_text(encoding="utf-8")


@pytest.mark.parametrize("ledger", [True, False])
def test_a_bots_chat_checks_a_named_skill_with_a_tool_it_may_call(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, ledger: bool
) -> None:
    """With the ledger or without it, the built prompt carries the rule, and the
    lookup it names is one a Bot's chat calls with no approval and with the
    argument the rule tells it to pass."""
    from kiro_crew import agent
    from kiro_crew.mcp_worker_capabilities import worker_capabilities_tool

    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    rule = _named_skill_rule(_render(monkeypatch, ledger=ledger))
    assert _missing_parts(rule) == [], rule
    tool = worker_capabilities_tool()
    assert tool.name == _SKILL_LOOKUP
    assert "query" in tool.schema["properties"]
    assert f"@kirocrew-dashboard/{tool.name}" in agent._MEMBER_DASHBOARD_GRANTS


def test_the_goal_conductor_skill_gives_the_named_skill_rule_the_prompt_gives() -> None:
    """Both conductors read the skill, and only a Bot's chat has the prompt line,
    so the skill carries the prompt line word for word, and the root
    conductor may call the lookup it names too.

    Both also tell the conductor to ask with the agent and backend it will
    dispatch with, and the tool takes both. The lookup answers for what it is
    given: with no ``agent`` a caller that is not a Bot is answered about its own
    agent
    (``test_a_plain_conductor_reads_its_workers_session_spec_in_its_own_project``),
    and with no ``backend`` a Bot is answered for its own harness
    (``test_the_bots_own_backend_decides_unless_the_caller_names_one``)."""
    from kiro_crew import agent
    from kiro_crew.mcp_worker_capabilities import worker_capabilities_tool

    prompt_rule = _named_skill_rule(crewmate_prompts.text("conductor.operating_mode"))
    skill_rule = _named_skill_rule(_dispatch_reference(), markdown=True)
    assert _missing_parts(prompt_rule) == [], prompt_rule
    assert prompt_rule in skill_rule, skill_rule
    arguments = worker_capabilities_tool().schema["properties"]
    for argument in ("agent", "backend"):
        assert argument in arguments, argument
    assert f"@kirocrew-dashboard/{_SKILL_LOOKUP}" in agent._CONDUCTOR_DASHBOARD_GRANTS


def test_the_goal_conductor_core_sends_a_named_skill_seed_to_the_rule() -> None:
    """The root conductor has no prompt line for the rule, and it opens the
    dispatch reference only on the cases the core's Seed details paragraph
    lists, so that paragraph lists a seed for work with a skill the person named."""
    core = (SRC / "builtin_skills" / "goal-conductor" / "SKILL.md").read_text(encoding="utf-8")
    paragraphs = [
        " ".join(paragraph.split()).lower()
        for paragraph in re.split(r"\n[ \t]*\n", core)
        if paragraph.startswith("**Seed details.**")
    ]
    assert len(paragraphs) == 1, paragraphs
    assert "references/dispatch.md" in paragraphs[0]
    assert re.search(r"a skill (they|the person) named", paragraphs[0]), paragraphs[0]


def test_the_goal_conductor_core_sends_a_conductor_to_the_rule_before_it_answers() -> None:
    """The rule says to ask `worker_capabilities` before answering a person who
    names a skill, and a conductor that answers without writing a seed never
    reaches the seed-time pointer, so the core's Seed details paragraph also
    sends it to the reference before that answer, and the one-item short path
    sends that answer there too."""
    core = (SRC / "builtin_skills" / "goal-conductor" / "SKILL.md").read_text(encoding="utf-8")
    paragraph = next(p for p in re.split(r"\n[ \t]*\n", core) if p.startswith("**Seed details.**"))
    assert "before you answer a person who names a skill" in " ".join(paragraph.split())
    assert "or an answer or seed that Seed details names" in " ".join(core.split())
