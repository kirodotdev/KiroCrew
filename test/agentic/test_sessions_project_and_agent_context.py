"""Story sessions-project-and-agent-context, for an AI tester. It has no gate, so it only reports. README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic


@agentic.story(
    priority="P0",
    sign_in="builder_id",
    operator_steps=[
        "Connect a Slack or Telegram test channel and a scheduled job before the last step.",
        "Prepare two small git repos with different .kiro/steering/x.md files.",
    ],
    known_issues="#13760 #2185 #9084 #4026 #3543 #5212 #7402 #7407",
)
@agentic.machines("macos-arm64", "ubuntu-24.04-desktop", "windows-11")
@agentic.budget(minutes=45)
def test_sessions_project_and_agent_context(tester):
    """A chat works in the right project with the right rules and tools

    As a developer who points chats at different repositories, I want the chat to run in that
    folder, follow that project's steering and see my new tools, so that the agent behaves as if it
    were opened in that project.
    """
    tester.play("""
        Open a new chat tab with a project directory chosen (a small git repo). Send "Run pwd and
        tell me the folder."
    """)
    tester.play("""
        Create .kiro/steering/x.md in that project with the rule "End every reply with the word
        PINEAPPLE." Start a new session in that project and send "Say hello."
    """)
    tester.play("""
        In the same session, change the project directory to a second repo that has a different
        steering file ("End every reply with the word MANGO.") and send "Say hello again."
    """)
    tester.play("""
        On a Mac, open the project picker and choose your home folder (~) as the project directory.
    """)
    tester.play("""
        Switch the workspace on a tab that already has messages, from the project menu, while it is
        idle. Then start a long reply and try the switch again mid-reply.
    """)
    tester.play("""
        Start an incognito chat. Ask "Please learn that my favourite colour is teal", then restart
        the gateway and reopen the chat.
    """)
    tester.play("""
        Add an MCP server in Settings (for example a small local test server), then open the chat's
        ⋯ menu and choose Reload session. Ask "Which tools do you have now?"
    """)
    tester.play("""
        From Slack or Telegram, ask the agent "Switch your project to the second repo and run pwd."
        Then have a scheduled job try the same switch.
    """)

    tester.check("The agent answers with the project directory, not the home folder.")
    tester.check("""
        The first reply ends with PINEAPPLE, and the rule is applied once rather than repeated.
    """)
    tester.check("""
        The next turn after the change ends with MANGO, so the new project's steering applies and
        the old one no longer does.
    """)
    tester.check("""
        The picker answers with a 400 error at pick time that names both paths and says how to fix
        it.
    """)
    tester.check("""
        The switch on an idle tab with messages succeeds and the session resets. The switch
        mid-reply is refused with a clear reason.
    """)
    tester.check("""
        The agent's learn request is refused, the transcript is still there after the restart, and
        nothing appears in memory or lessons.
    """)
    tester.check("""
        The session relaunches and shows a notice, the new tools are listed, and the transcript is
        intact.
    """)
    tester.check("""
        From the channel the working directory changes. From the scheduled job the agent gets a
        clear refusal.
    """)

    tester.look_for("Rules that apply twice or not at all.")
    tester.look_for("Any reply that runs in the wrong folder.")
    tester.look_for("Whether the error text names the paths and says what to do.")
