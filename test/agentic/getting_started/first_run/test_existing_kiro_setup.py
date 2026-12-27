"""Story firstrun-existing-kiro-setup, for an AI tester. ../../README.md says how to read it."""

from kiroagentic import agentic


@agentic.story(
    priority="P1",
    operator_steps=[
        "Put Node.js 22 on the machine, which the MCP server of the first step needs.",
        "Approve the sign-in with the test identity.",
    ],
    known_issues="#26141 #22169",
)
@agentic.variant(
    "slow-mcp-server",
    change="""
        Add a second MCP server whose command waits 45 s before it answers. The first reply must not
        wait for it.
    """,
    known_issues="#26141",
)
@agentic.variant(
    "broken-mcp-server",
    change="""
        Add a second MCP server whose command does not exist on this machine. The first chat must
        still answer, and the MCP page must say that the command was not found.
    """,
    known_issues="#26379",
)
def test_firstrun_existing_kiro_setup(tester):
    """My first chat uses the MCP server, the steering and the agent I already have

    As someone who already uses Kiro in the terminal or the IDE, I want Kiro Crew's first chat to
    pick my setup up as it is, so that I do not rebuild it and one slow or broken server of mine
    does not break my first chat.
    """
    tester.play("""
        Make a small Kiro setup with no real credentials. In ~/.kiro/settings/mcp.json: the
        reference filesystem server under the name "files", limited to the home folder. In
        ~/.kiro/steering: one file that says "Always end your answer with the word Ahoy." In
        ~/.kiro/agents: one JSON agent "helper" with `"includeMcpJson": true`.
    """)
    tester.play("""
        Install Kiro Crew the README's way for this system, open the dashboard, sign in and go
        through the first-run screens with the defaults.
    """)
    tester.play('Send "Say hello." and wait for the reply.')
    tester.play("""
        Send "Use the MCP server named files to list my home folder." and allow what it asks to run.
    """)
    tester.play("""
        Open Customize → MCP Servers, press "Probe MCP servers" and read what it says about each
        server.
    """)
    tester.play('In a new chat type `/agent helper`, then send "Say hello."')

    tester.check("The first reply ends with Ahoy, although nobody copied the steering file.")
    tester.check("""
        The agent lists the home folder with a tool of the server "files", although nobody added the
        server to Kiro Crew.
    """)
    tester.check("""
        The page about MCP servers shows "files" as Online, and never shows a server that works as
        failed.
    """)
    tester.check("The agent helper answers.")

    tester.look_for("What Kiro Crew adds or changes in ~/.kiro, outside its own folder there.")
