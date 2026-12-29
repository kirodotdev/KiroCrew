"""Story firstrun-import-existing-agents, for an AI tester. ../../README.md says how to read it."""

from kiroagentic import agentic


@agentic.story(
    priority="P1",
    preconditions={"machine": "crew-installed"},
    operator_steps=[
        "Put Node.js 22 on the machine, which the MCP server of the first step needs.",
        "Approve the sign-in with the test identity.",
    ],
)
@agentic.machines("ubuntu-24.04-desktop", "macos-arm64")
@agentic.variant(
    "nothing-to-import",
    change="""
        Leave out the first step, so that no other agent is set up on the machine. Open the
        dashboard, sign in to Kiro and finish the first-run screens with the defaults. The import
        screen may show while it looks for other agents, but the next screen must then come with
        nothing pressed. After the last first-run screen the story ends: leave out the other steps
        and all checks below.
    """,
)
@agentic.variant(
    "from-settings",
    change="""
        Skip the import at the first start. Run it later from Settings → General, "Import from
        another agent".
    """,
)
def test_firstrun_import_existing_agents(tester):
    """The first start imports what I set up in another agent

    As someone who already uses another coding agent, I want Kiro Crew's first run to find my setup
    and bring over what makes sense, so that I do not start from zero.
    """
    tester.play("""
        Make a small setup for Claude Code with no real credentials: in ~/.claude.json the reference
        filesystem server, limited to the home folder, in ~/.claude/CLAUDE.md one instruction, and
        in ~/.claude/skills one skill.
    """)
    tester.play("""
        Open the dashboard for the first time and sign in to Kiro. Read what the import screen found
        and what it wants to copy.
    """)
    tester.play("Import everything it offers, then finish the other first-run screens.")
    tester.play("""
        Look for the items: the server in Customize → MCP Servers, the instruction as a lesson in
        Settings → Memory, the skill in Customize → Skills. The server arrives switched off: turn it
        on there and press Apply.
    """)
    tester.play('In a new chat send "Which MCP servers do you have?"')

    tester.check("The import screen names the agent it found, and lists what it will copy.")
    tester.check("Nothing is imported before the user says so.")
    tester.check("Each imported item is where the step before looked for it.")
    tester.check("Once the server is on, the agent names it.")

    tester.look_for("What the screen found but did not offer, and whether it says why.")
