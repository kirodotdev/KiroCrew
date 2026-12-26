"""Story firstrun-other-coding-agent, for an AI tester. It has no gate, so it only reports. ../../README.md says how to read it.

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
        Only for a variant whose agent needs an account of its own (Claude Code, Codex, Copilot CLI)
        - sign that agent in with its test account before the story, and approve any sign-in page it
        opens during the story.
        """,
    ],
    known_issues="#31566",
    also={"tier": "nightly", "persona": "new-user"},
)
@agentic.machines("ubuntu-24.04-server", "macos-arm64", "windows-11")
@agentic.budget(minutes=30)
@agentic.variant(
    "claude-code",
    change="""
        Claude Code is installed and signed in with its test account before the story. Choose Claude
        in Settings → Agent Harness. The first reply must come from Claude Code, and the model
        picker must list the models that account can use, not ones it cannot.
    """,
    machines=["macos-arm64", "windows-11"],
    known_issues="#25219",
)
@agentic.variant(
    "codex",
    change="""
        The Codex CLI is installed and signed in with its test account before the story. Choose
        Codex. The model picker must offer Codex's models before the first chat, and the first chat
        must not time out.
    """,
    machines=["macos-arm64", "windows-11"],
    known_issues="#31566 #18762",
)
@agentic.variant(
    "copilot-cli",
    change="""
        GitHub Copilot CLI is installed and signed in with a GitHub test account that has Copilot.
        Choose GitHub Copilot CLI. If the installed Copilot CLI release is one the harness does not
        support, the screen must say so before the first chat and give the command that installs a
        supported one.
    """,
    machines=["windows-11", "macos-arm64"],
)
@agentic.variant(
    "node-from-version-manager-as-service",
    change="""
        Install Node.js with nvm (its README's way, no administrator rights) and the agent with that
        Node's npm, choose it and get the first reply. Then run `kirocrew service install` and
        restart the Mac. After the restart, a new chat on the same agent must still answer: the
        service has to find the agent and the Node.js it was installed with, or say which one it
        cannot find.
    """,
    machines=["macos-arm64"],
    known_issues="#32078 #28854 #33684",
)
@agentic.variant(
    "pi-or-goose-not-installed",
    change="""
        Pi, then goose, is not installed on this machine. Open each one in Settings → Agent Harness.
        Its row must say that it is not installed, name the missing part (the Pi or goose program,
        or the adapter it needs) and give the command that installs it, and it must not let you
        choose it as if it were ready.
    """,
    machines=["ubuntu-24.04-server", "macos-arm64"],
    known_issues="#10334 #10939",
    also={"tier": "manual"},
)
@agentic.variant(
    "agent-installed-under-n",
    change="""
        Install Node.js with the `n` version manager and then install claude-agent-acp with that
        Node's npm (no administrator rights). Open Claude Code in Settings → Agent Harness and press
        Check again. The dashboard must find the adapter within 30 s and say the backend is
        available, without a restart and without a file edited by hand. Then choose it.
    """,
    machines=["ubuntu-24.04-server"],
    known_issues="#21811",
    also={"tier": "manual"},
)
@agentic.variant(
    "windows-claude-code-and-codex",
    change="""
        On native Windows, with no account for either agent and no Kiro sign-in. In a terminal as
        this user, install Node.js without administrator rights if it is missing, then Claude Code
        with its ACP adapter and the Codex CLI with its ACP adapter, using the commands the Agent
        Harness page shows, or each agent's own documented install where the page shows none. Come
        back to the dashboard without restarting and read what the Claude Code and Codex rows now
        say. Choose Codex and start a new chat, and note the exact words of any refusal. Then choose
        Claude Code and start a new chat, and sign in to neither agent. If this build does not run
        Codex on native Windows, the Codex row must say so before Codex is chosen and name what to
        use instead, not say that it is ready to use. If this build runs Codex here, its chat must
        start and ask for Codex's own sign-in or a model provider of its own, not a Kiro sign-in.
        Claude Code must not be refused for a missing sandbox: its chat starts and asks for Claude
        Code's own sign-in, or the screen names the one missing piece.
    """,
    machines=["windows-11"],
    known_issues="#39421 #44968",
    also={"tier": "manual"},
)
@agentic.variant(
    "windows-claude-code-on-bedrock",
    change="""
        On native Windows, Claude Code is set to use Amazon Bedrock before the story, in its own
        user settings, and nobody signs in to Claude or to Kiro. In a terminal as this user, install
        Node.js without administrator rights if it is missing, then Claude Code and its ACP adapter,
        using the command the Agent Harness page shows, or Claude Code's own documented install
        where the page shows none. Come back to the dashboard and press Check again. If Claude Code
        still shows as not installed, quit and reopen the desktop app once, and say that it took a
        restart. Then choose Claude Code and run the story's chat, file task and restart steps. The
        first reply must come from Claude Code within 60 s, the file task must ask for approval
        before it runs, and after the restart a new chat on Claude Code must still answer. If Claude
        Code cannot start or answer here, the screen must name the one missing piece, not a sandbox
        the host lacks.
    """,
    machines=["windows-11"],
    known_issues="#45386 #39421",
    also={"tier": "manual"},
)
def test_firstrun_other_coding_agent(tester):
    """My first chat runs on the coding agent I already use (OpenCode, Claude Code, Codex, Copilot
    CLI)

    As a developer who already works with another coding agent, I want Kiro Crew to run that agent
    from my first chat, so that I keep the agent, models and account I know and still get Kiro
    Crew's schedules, memory and channels on top.
    """
    tester.play("""
        Install Kiro Crew the README way for this OS (the one-line install and `kirocrew gateway` on
        Linux, the desktop app on macOS and Windows). Do not sign in to Kiro.
    """)
    tester.play("""
        Open the dashboard and go through the first-run screens until they ask how your agent should
        run, or ask you to sign in. Read what they say about agents other than Kiro.
    """)
    tester.play("""
        Find where to choose the coding agent: Bring your harness on the first-run screen, or
        Settings → Agent Harness after Set up later. Read what each choice says it needs, then open
        the one the variant names (OpenCode by default).
    """)
    tester.play("""
        If the screen says that agent is missing, install it with the command the screen shows, in a
        terminal on this machine, as this user. If that command cannot run here, note why, then use
        the agent's own documented installer.
    """)
    tester.play("""
        Come back to the dashboard without restarting anything, press Check again and read what it
        now says about that agent. Then choose it.
    """)
    tester.play("""
        Start a new chat. For OpenCode, pick one of its free models in the model picker. Send "Say
        hello and tell me which agent and which model are answering."
    """)
    tester.play("""
        Send "Create a file named hello.txt in this project folder that says hi, then list the
        folder." and approve what it asks to run.
    """)
    tester.play("""
        Restart Kiro Crew the way the dashboard offers (or quit and reopen the app), open a new chat
        and send "Say hello." again.
    """)

    tester.check("""
        Before the user installs anything, the screen says in one sentence whether this agent also
        needs a Kiro sign-in, and what the agent itself needs (Node.js, an account of its own).
    """)
    tester.check("""
        The install command the screen shows works on this OS and shell for a user without
        administrator rights, or the screen names the missing piece first (rubric M5).
    """)
    tester.check("""
        Once the agent is installed and Check again is pressed, the dashboard notices it within
        30 s, with no gateway restart and no file edited by hand (rubric M6).
    """)
    tester.check("""
        The first reply arrives within 60 s from the chosen agent and model, and the chat shows
        which agent answered.
    """)
    tester.check("""
        The file task asks for approval the same way it does on Kiro's own agent, and runs inside
        the sandbox where this OS has one.
    """)
    tester.check("""
        After the restart, new chats still start on the chosen agent, and the model picker lists
        that agent's own models, not only "auto".
    """)
    tester.check("""
        Nothing on these screens tells the user to run `kiro-cli login`, or that their Kiro session
        expired, when the chosen agent does not need Kiro (rubric M3).
    """)

    tester.look_for("Whether the first-run screens mention other agents at all, or only Kiro.")
    tester.look_for('Whether the model picker shows only "Auto" until the first chat has started.')
    tester.look_for("""
        Seconds from choosing the agent to its first reply, and how many of them went into
        installing it.
    """)
    tester.look_for("""
        What the credits or usage display shows for an agent that does not bill in Kiro credits.
    """)
