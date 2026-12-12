"""The packaged session-control page is pinned to ``mcp_dashboard``'s real tool surface.

``scripts/docs_lint.py`` checks links and paths, not whether the page names every tool
``_tool_definitions`` advertises. The tool-name set is asserted in both directions, and the
argument defaults, channel containment and config switch against the code that decides them.
The prose is deliberately not pinned.
"""

import json
import re
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
DOC = REPO_ROOT / "src" / "kiro_crew" / "docs" / "session-control.md"
INDEX = REPO_ROOT / "src" / "kiro_crew" / "docs" / "index.md"


@pytest.fixture(scope="module")
def doc_text() -> str:
    return DOC.read_text(encoding="utf-8")


@pytest.fixture(scope="module")
def advertised_tools() -> list[dict]:
    from kiro_crew.mcp_dashboard import _tool_definitions

    return _tool_definitions()


def test_the_page_names_every_advertised_tool(doc_text: str, advertised_tools: list[dict]) -> None:
    """Every tool the server advertises is documented, and nothing else is claimed.

    Both directions from one source. A one-way check would let the page fall behind a
    new tool (nobody finds it) or keep a removed one (the agent calls a name the
    dispatcher answers ``unknown tool`` for), and those are the two ways this page
    fails its reader.
    """
    advertised = {str(t["name"]) for t in advertised_tools}
    documented = {name for name in advertised if f"`{name}`" in doc_text}
    assert advertised == documented, (
        "session-control.md does not match mcp_dashboard's advertised surface; "
        f"undocumented: {sorted(advertised - documented)}"
    )

    # The other direction needs the vocabulary of tool-shaped names the page could be
    # naming, which only the page itself carries — so scan its own backticked spans for
    # anything shaped like one of this server's tools and not advertised. Scoped to the
    # half of the page that names tools: the refusal table below it lists error CODES
    # (``session_control_disabled``), which share the prefix and are not tools.
    tool_half = doc_text.split("## What you cannot reach", 1)[0]
    claimed = {
        match.group(1)
        for match in re.finditer(
            r"`((?:session|chat_folder|chat_tag|chat_session)_[a-z_]+)`", tool_half
        )
    }
    assert claimed, "found no backticked tool names at all — the scan anchor moved"
    assert claimed <= advertised, (
        "session-control.md names tools this server does not advertise: "
        f"{sorted(claimed - advertised)}"
    )


def test_the_page_states_no_tool_count(doc_text: str) -> None:
    """The page and its index row name the tools, never how many there are.

    A count in the prose is one line every PR that adds a tool edits, and two such PRs
    merge into a page neither tested. The name sets above already pin the surface
    exactly (testing-conventions.md § Merge-safe ratchets and counts).
    """
    count = re.compile(r"\b\d+ (?:of its tools|`kirocrew-dashboard` MCP tools)")
    assert not count.search(doc_text), "session-control.md states a tool count again"
    assert not count.search(
        INDEX.read_text(encoding="utf-8")
    ), "index.md's Session Control row states a tool count again"


def _half(doc_text: str, label: str) -> set[str]:
    """The backticked names in one of the two bullets that split the server."""
    match = re.search(rf"^- \*\*{label}\*\* — (.*?)\. These ", doc_text, re.MULTILINE | re.DOTALL)
    assert match, f"session-control.md lost its '{label}' bullet"
    return set(re.findall(r"`([a-z_]+)`", match.group(1)))


def test_the_agent_inheritance_warning_quotes_the_live_schema(
    doc_text: str, advertised_tools: list[dict]
) -> None:
    """The page's headline warning is a QUOTE, so it must still be one.

    ``session_create``'s ``agent`` description is where the runtime tells a caller that
    omitting the argument clones the caller's own agent. The page reproduces it as a
    block quote precisely so the two cannot say different things; asserting the
    sentence is present in the schema keeps that honest when the schema is reworded.
    """
    create = next(t for t in advertised_tools if t["name"] == "session_create")
    schema_text = create["inputSchema"]["properties"]["agent"]["description"]
    assert "inherits the CALLER'S OWN agent" in schema_text
    assert "inherits the CALLER'S OWN agent" in doc_text, (
        "the page must keep quoting session_create's own wording for the " "agent-inheritance trap"
    )
    assert "kirocrew-worker" in schema_text and "kirocrew-worker" in doc_text


def test_the_documented_defaults_match_the_schemas(
    doc_text: str, advertised_tools: list[dict]
) -> None:
    """Tabulated defaults and caps come from the schemas, not from memory."""
    by_name = {str(t["name"]): t for t in advertised_tools}

    read = by_name["session_read_message"]["inputSchema"]["properties"]
    assert read["limit"]["default"] == 20
    assert "default 20, max 100" in read["limit"]["description"]
    assert "default 20, max 100" in doc_text

    send = by_name["session_send"]["inputSchema"]
    assert send["required"] == ["target", "message"]
    assert "Default false." in send["properties"]["steer"]["description"]
    assert "default `false`" in doc_text

    # ``session_create`` requires nothing, which is exactly why the page has to say so:
    # a reader who assumes ``agent`` is required cannot hit the trap above.
    assert by_name["session_create"]["inputSchema"]["required"] == []
    assert "No argument is formally required." in doc_text

    # Read-only tools take no arguments at all, so the page's "none" column is a claim
    # about the schema rather than a formatting choice.
    for argless in ("chat_folder_tree", "chat_tag_list"):
        assert by_name[argless]["inputSchema"].get("properties") == {}


def test_the_page_matches_the_session_control_group_and_the_channel_block(
    doc_text: str, advertised_tools: list[dict]
) -> None:
    """Which tools are session control, and which a channel agent may never call.

    ``SESSION_CONTROL_TOOLS`` is the identity-gated group and ``CHANNEL_AGENT_BLOCKED_TOOLS``
    is the containment list. The page splits the server into those two halves and tells
    a channel agent it has none of them, so both sets are read from their own modules.
    """
    from kiro_crew.channel import CHANNEL_AGENT_BLOCKED_TOOLS
    from kiro_crew.mcp_dashboard import SESSION_CONTROL_TOOLS

    # Each half of the page's split is the exact set its source decides, so a tool
    # that leaves the gated group is a wrong bullet here, with no total to keep.
    advertised = {str(t["name"]) for t in advertised_tools}
    assert _half(doc_text, "Session control") == set(SESSION_CONTROL_TOOLS)
    assert _half(doc_text, "Sidebar shape") == advertised - set(SESSION_CONTROL_TOOLS)
    for tool in SESSION_CONTROL_TOOLS:
        assert f"`{tool}`" in doc_text
        assert tool in CHANNEL_AGENT_BLOCKED_TOOLS, (
            f"{tool} left the channel containment list; the page tells a channel agent "
            "it is blocked from every session tool"
        )
    # The claim is phrased WITHOUT a number on purpose: a count in the prose is a
    # second place to update when a tool is added, and the page was already stale
    # once that way. The set equality above is what pins the membership.
    assert "blocked from every\nsession tool" in doc_text or (
        "blocked from every session tool" in doc_text
    )


def _session_control_source() -> str:
    """The facade and every owner module it composes, where the refusal codes live."""
    dashboard = Path(__file__).parent.parent / "src" / "kiro_crew" / "dashboard"
    paths = [dashboard / "session_control.py"]
    paths += sorted((dashboard / "session_control_parts").glob("*.py"))
    return "\n".join(path.read_text(encoding="utf-8") for path in paths)


def test_every_tabulated_refusal_code_is_one_the_source_raises(doc_text: str) -> None:
    """The refusal table is the codes a caller reads back, so each must exist.

    The codes are minted in ``session_control.py`` and ``session_control_parts``, which keep
    no enumeration of them, so each is asserted as a literal.
    """
    source = _session_control_source()
    section = doc_text.split("## What you cannot reach", 1)[1].split("### Switches", 1)[0]
    # ROWS only. The prose around the table backticks plenty of non-codes
    # (``list_sessions``, a slot key), so a section-wide scan would assert those
    # against a module that never raises them.
    rows = [ln for ln in section.splitlines() if ln.startswith("| `")]
    codes = sorted({tok for row in rows for tok in re.findall(r"`([a-z_]{6,})`", row)})
    # ``agent.session_control`` is a config key, not a refusal code, and reaches this
    # scan because the dotted prefix sits outside the backticks in the same cell.
    codes = [c for c in codes if c != "session_control"]
    assert len(codes) >= 12, f"the refusal table shrank to {codes}"
    for code in codes:
        assert f'code="{code}"' in source or f'"{code}"' in source, (
            f"the page tabulates refusal code {code!r}, which session_control.py "
            "no longer raises"
        )


def test_the_three_target_forms_match_the_resolver(doc_text: str) -> None:
    """``target`` resolves by key, transcript stem and title -- and refuses a tie.

    The page's advice to pass the key holds only while the resolver checks every form and
    refuses a cross-form tie rather than taking the first hit.
    """
    source = _session_control_source()
    assert 'code="ambiguous_target"' in source
    assert "address it by its session key instead" in source
    assert (
        "transcript_stem(slot_history_key(candidate)) == target" in source
    ), "the transcript-stem form the page documents is gone from the resolver"
    for form in ("`chat-7`", "`dashboard_chat-7`"):
        assert form in doc_text, f"the page no longer shows the {form} target form"


def test_the_queue_row_matches_what_each_verb_does_to_the_queue(
    doc_text: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Stop and close treat the queue differently, and in neither case simply.

    Stop: a soft stop keeps the queue; the force branch of ``stop_slot_turn`` clears it.
    Close: ``queued_prompts`` is saved and handed back when the tab is rehydrated. A History
    resume does not read it back, so the rehydrate path is what is checked.
    """
    from chat_test_helpers import _make_state

    from kiro_crew.dashboard.chat_persistence import _rehydrate_slot_from_history

    # The handlers facade and every ``chat_api`` owner it composes, read as one text.
    dashboard = Path(__file__).parent.parent / "src" / "kiro_crew" / "dashboard"
    handlers = "\n".join(
        path.read_text(encoding="utf-8")
        for path in (dashboard / "chat_handlers.py", *sorted((dashboard / "chat_api").glob("*.py")))
    )

    assert (
        "slot._queue.clear()" in handlers
    ), "the escalated stop no longer clears the queue; the row says it does"
    # The soft-stop branch is pinned by SHAPE: exactly one ``_queue.clear()`` exists in
    # these files and it sits in the hard-kill branch, so "the first stop preserves the
    # queue" IS the absence of a second one. A comment string would go stale in both
    # directions -- outliving the behaviour, or reworded while the behaviour holds.
    assert (
        handlers.count("_queue.clear()") == 1
    ), "a second _queue.clear() appeared; only the escalated stop may clear the queue"
    hard_kill = handlers.split("Stop (force): hard-killing session", 1)
    assert len(hard_kill) == 2, "the hard-kill branch marker moved"
    assert (
        "_queue.clear()" in hard_kill[0].rsplit("if force", 1)[-1]
    ), "the single _queue.clear() is no longer inside the force branch"
    # A tab rehydrated from disk hands its queued prompts back, sanitized: a
    # hand-added ``kind`` is not carried, and an entry the writer never emits is
    # dropped.
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    state = _make_state(tmp_path)
    queued = [{"id": "q-1", "content": "still waiting", "kind": "steer"}, {"content": 7}]
    line = {"_type": "metadata", "created_at": "2026-01-01T00:00:00", "queued_prompts": queued}
    (tmp_path / "dashboard_reopened.jsonl").write_text(json.dumps(line) + "\n", encoding="utf-8")
    slot = _rehydrate_slot_from_history(state, "reopened")
    assert slot is not None and [(q["id"], q["content"], q["kind"]) for q in slot._queue] == [
        ("q-1", "still waiting", "")
    ], "a rehydrated conversation no longer restores its queued prompts; the row says it does"

    row = next(
        (ln for ln in doc_text.splitlines() if ln.startswith("| Queued messages |")),
        "",
    )
    assert row, "the stop-vs-close table lost its Queued messages row"
    stop_cell, close_cell = row.split("|")[2], row.split("|")[3]
    # Neither cell may read as unconditional -- that is the exact shape that was wrong.
    assert "escalated" in stop_cell, f"stop cell does not name the escalation: {stop_cell!r}"
    assert "reopened" in close_cell, f"close cell does not name the restore: {close_cell!r}"
    assert "Gone with the tab" not in row


def test_the_documented_switch_defaults_match_config(doc_text: str) -> None:
    """The agent switches the doc's table states, each read off ``AgentConfig``."""
    from kiro_crew.config.sections import AgentConfig

    agent_cfg = AgentConfig()
    switches = ("session_control", "member_dispatch", "crew_panel")
    for name in switches:
        assert getattr(agent_cfg, name) is True, name
        assert f"`agent.{name}`" in doc_text, name
    switch_table = doc_text.split("### Switches and ceilings", 1)[1]
    # Counted from the tuple above rather than written as a literal, so adding a
    # fourth switch to the section fails on the missing ROW rather than on a
    # number nobody updated.
    assert switch_table.count("| `true` |") == len(
        switches
    ), "the switches table must state every default as true, matching AgentConfig"


def test_the_documented_limits_match_their_constants(doc_text: str) -> None:
    """Rate-limit window, budgets, and the capacity ceilings behind them."""
    from kiro_crew.dashboard.chat_folders import MAX_CHAT_FOLDERS
    from kiro_crew.dashboard.create_rate_limit import (
        MAX_FOLDER_CREATES_PER_WINDOW,
        MAX_SESSION_CREATES_PER_WINDOW,
        MAX_TAG_COLUMN_CREATES_PER_WINDOW,
        MAX_TAG_CREATES_PER_WINDOW,
        WINDOW_SECS,
    )
    from kiro_crew.dashboard.state import MAX_LIVE_SLOTS, MAX_SLOTS_PER_CREATOR
    from kiro_crew.dashboard.stop_retry import WINDOW_SECS as STOP_WINDOW_SECS

    assert f"over a {int(WINDOW_SECS)}-second window" in doc_text
    assert f"**{MAX_SESSION_CREATES_PER_WINDOW}** session" in doc_text
    assert f"**{MAX_FOLDER_CREATES_PER_WINDOW}** folder" in doc_text
    assert f"**{MAX_TAG_CREATES_PER_WINDOW}** tag" in doc_text
    assert f"**{MAX_TAG_COLUMN_CREATES_PER_WINDOW}** board-column" in doc_text
    from kiro_crew.config.sections_defaults import FABRIC_MAX_PER_CREATOR, UNSHARED_MAX_PER_CREATOR

    assert (
        f"{MAX_LIVE_SLOTS} live sessions, {MAX_SLOTS_PER_CREATOR} per creator, "
        f"{MAX_CHAT_FOLDERS} folders" in doc_text
    )
    # With the runtime fabric on, the per-creator count follows the placement.
    prose = " ".join(doc_text.split())
    assert f"Anywhere else the per-creator cap is {UNSHARED_MAX_PER_CREATOR}." in prose
    assert f"per-creator cap is then {FABRIC_MAX_PER_CREATOR} unless the owner set one" in prose
    assert f"{FABRIC_MAX_PER_CREATOR} per creator" not in prose, "256 is not a shipped default"
    assert (
        f"({int(STOP_WINDOW_SECS)} seconds)" in doc_text
    ), "the stop-retry window the page quotes must be stop_retry.WINDOW_SECS"
    # The broadcast cap is quoted TWICE -- once in prose, once in the refusal
    # table -- and both are pinned, because this page shipped `32` after the
    # constant rose to 50: an agent reading it named a subset it never needed.
    from kiro_crew.validation import MAX_BROADCAST_TARGETS

    assert (
        f"at most **{MAX_BROADCAST_TARGETS}** sessions are reachable" in doc_text
    ), "the prose cap must be validation.MAX_BROADCAST_TARGETS"
    assert (
        f"A broadcast reaches at most {MAX_BROADCAST_TARGETS} sessions" in doc_text
    ), "the refusal table's cap must be validation.MAX_BROADCAST_TARGETS"
