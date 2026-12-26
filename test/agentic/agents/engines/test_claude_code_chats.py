"""Story providers-claude-code-chats, for an AI tester. It has no gate, so it only reports. ../../README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic


@agentic.story(
    priority="P1",
    sign_in="any",
    preconditions={"machine": "crew-installed"},
    operator_steps=[
        """
        Before the story install Claude Code and sign it in with its test account. Do not sign in to
        Kiro.
        """,
        """
        Make a small test project folder with a few text files in it and open Kiro Crew on that
        folder.
        """,
    ],
    known_issues="""
        #7710 #8257 #7717 #22985 #19751 #22814 #21395 #18285 #10131 #15370 #20651 #13805 #30093
    """,
    also={"persona": "returning-user"},
)
@agentic.machines("macos-arm64", "ubuntu-24.04-desktop", "windows-11")
@agentic.budget(minutes=50)
@agentic.variant(
    "no-steering-support",
    change="""
        Use a harness adapter that does not announce mid-turn steering: install claude-agent-acp
        older than 0.65.0 for Claude Code, and the matching older Codex adapter. Send a message
        while a turn is running. The message must be queued until the turn ends, and the chat must
        show an upgrade notice that names the adapter and the version needed. It must not be
        dropped.
    """,
    machines=["ubuntu-24.04-desktop"],
    known_issues="#25727 #23141",
)
def test_providers_claude_code_chats(tester):
    """Long and busy chats on Claude Code: compaction, steering, resume, background commands and
    tools

    As a Claude Code user who runs it through Kiro Crew, I want long chats, mid-turn corrections and
    resumed chats to behave as they do in Claude Code itself, so that Kiro Crew adds its tools
    without getting in the way.
    """
    tester.play("""
        In Settings → Agent Harness choose Claude Code. Open a new chat in the test project. Read
        the top bar of the dashboard, and open the model picker and read the model names it offers.
    """)
    tester.play("""
        Send "Say hello." Then keep sending large requests, such as "Read every file in this project
        and write a long summary of each", until the chat shows Claude compacting its own context.
        Send "What was my first message?" Then ask "Call your cron_list tool and show me the
        result."
    """)
    tester.play("""
        Send "Run a shell loop that prints one line, waits 5 s, and prints again, 6 times." While it
        runs, type "Actually only print 3 lines" and send it. Repeat once while a tool call is open,
        sending the correction in the middle of a wait.
    """)
    tester.play("""
        After a turn finishes quit Kiro Crew and start it again. Open the same chat and send "Say
        hello again." Open Usage and look at what the new turn cost.
    """)
    tester.play("""
        Send "Run `sleep 20 && echo finished` in the background and tell me when it is done." Wait
        without typing anything.
    """)
    tester.play("""
        Open a second chat in the same project, also on Claude Code. In each of the two chats send
        "List the Crew tools you can use."
    """)
    tester.play("""
        In the test project create a file `.claude/settings.local.json` that names a permission rule
        of its own, then open a new chat on that project and send "Say hello." Send a second
        message.
    """)
    tester.play("""
        Make a custom agent whose spec has `"tools": []`. In Claude Code's own user settings allow
        the Bash tool. Start a chat with that agent and send "Run `echo hi` in a shell."
    """)
    tester.play("Type /todos in a chat and press Enter.")

    tester.check("""
        The top bar has no credits segment for a Claude chat, since Claude Code does not bill in
        Kiro credits. The picker shows the model names the account can use, in Claude's own words
        (for example "Opus 5.5"), not internal ids.
    """)
    tester.check("""
        When Claude compacts, the turn keeps going and the context meter matches the context figure
        after compaction. The agent still knows the first message, and cron_list answers, so the
        Crew tools are available.
    """)
    tester.check("""
        The correction is injected into the running turn: the agent acknowledges it and changes
        course, and the turn is not cut short or restarted. This holds also while a tool call is
        open.
    """)
    tester.check("""
        The chat resumes with its history, and only the new turn is counted in Usage, not the whole
        old history again.
    """)
    tester.check("""
        The background command's result shows as its own separate turn when it finishes, and is not
        lost or glued onto the previous reply.
    """)
    tester.check("Both chats list the Crew tools.")
    tester.check("""
        The user sees one info notice, once, that some tools were withheld because the project has
        its own Claude settings, and not a new notice on every turn.
    """)
    tester.check("""
        No built-in tool runs in that session. The agent says it cannot run shell commands.
    """)
    tester.check("""
        /todos is handled by Claude Code itself and shows its to-do list; it is not sent to the
        model as plain text.
    """)

    tester.look_for("Whether the context meter ever disagrees with Claude's own figure.")
    tester.look_for("""
        Whether a background command's result can appear while another turn is streaming.
    """)
    tester.look_for("Whether the project notice for withheld tools says which tools.")
