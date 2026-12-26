"""Story mcp-across-harnesses-and-agents, for an AI tester. It has no gate, so it only reports. ../../README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic

from ...presets import linux_and_mac


@agentic.story(
    priority="P1",
    sign_in="builder_id",
    known_issues="""
        #389 #825 #3464 #9987 #10150 #10243 #10335 #11259 #11803 #16127 #16131 #16892 #18702 #23622
        #26148
    """,
)
@linux_and_mac
@agentic.budget(minutes=50)
@agentic.variant(
    "desktop-mochi-tools",
    change="""
        In the desktop app, with the Kiro CLI signed in, ask the agent to run a Mochi tool. It must
        work with no identity_unattested error.
    """,
    machines=["macos-arm64"],
    sign_in="kiro_cli",
    preconditions={"kiro_cli": "signed-in"},
    known_issues="#19801",
)
@agentic.variant(
    "same-tool-names-aliases",
    change="""
        Mount the Linear and Vercel MCP servers (test accounts), which both offer list_projects. By
        default no aliases exist. Set connections.tool_aliases to true in config.json and rebuild:
        both tools must be reachable, as linear_list_projects and vercel_list_projects.
    """,
    known_issues="#3260",
)
def test_mcp_across_harnesses_and_agents(tester):
    """My MCP servers follow me across harnesses, custom agents and live changes

    As someone who switches between Kiro, Claude, Codex and other harnesses and writes my own
    agents, I want each session to mount exactly the MCP servers it should, and to pick up changes
    without losing the conversation, so that my tools are the same wherever I chat.
    """
    tester.play("""
        Before the story install the Kiro CLI 2.10 or newer, Claude Code, Codex and opencode, signed
        in with test accounts.
    """)
    tester.play("""
        In a Kiro CLI chat, add an MCP server mid-conversation and send the next message.
    """)
    tester.play("""
        On a KAS session, disable an MCP server in the chat's MCP list, send a message, then enable
        it again.
    """)
    tester.play("""
        Start a Codex session and an opencode session and ask each "Which Kiro Crew tools can you
        call?".
    """)
    tester.play("Start a Claude session with an agent spec that grants one MCP server.")
    tester.play("Disable Issue Radar and start a new session.")
    tester.play("""
        Add @kirocrew-core/spawn_run to a custom agent's tools and ask it to spawn a subagent.
    """)
    tester.play("""
        In a project with a .kiro/agents agent that has its own servers, chat with it, try to
        disable one and to add a new one.
    """)
    tester.play("""
        In Developer → Config turn on MCP Tool Search and reload; then chat with an agent whose MCP
        tools are deferred.
    """)
    tester.play("Open the chat MCP dropdown on an install upgraded from the previous release.")

    tester.check("""
        The Kiro CLI conversation is kept and the new server is available on the next turn.
    """)
    tester.check("""
        The KAS chat continues without a reset; the tools disappear while disabled and return.
    """)
    tester.check("""
        Codex and opencode list Crew tools such as spawn_run, cron_add and send_message.
    """)
    tester.check("The Claude session mounts only the spec-granted server.")
    tester.check("Issue Radar's tools are not listed when it is disabled.")
    tester.check("spawn_run mounts natively, with its task box and Stop.")
    tester.check("The project agent gets its own servers; it can disable one but not add one.")
    tester.check("""
        MCP Tool Search stays on after reload and tools are deferred; the agent loads a deferred
        tool through tool search before calling it, and Crew tools defer too.
    """)
    tester.check("""
        After the upgrade tool_search is granted, and the dropdown shows loaded or deferred per
        tool.
    """)

    tester.look_for("""
        Differences between harnesses in which servers are mounted for the same agent.
    """)
