"""Story providers-agent-files-and-defaults, for an AI tester. It has no gate, so it only reports. ../../README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic

from ...presets import linux_and_mac


@agentic.story(
    priority="P1",
    sign_in="builder_id",
    preconditions={"kiro_cli": "signed-in"},
    operator_steps=[
        """
        Approve the Kiro sign-in with the test identity. Make two empty test repos, one per project
        folder.
        """,
    ],
    known_issues="#18732 #4349 #2438 #2167 #16323 #16410 #18342 #18469 #11152 #20816 #11413 #4953",
    also={"persona": "contributor"},
)
@linux_and_mac
@agentic.budget(minutes=40)
@agentic.variant(
    "coder-session-environments",
    change="""
        With the Coder CLI installed and signed in to a Coder test deployment, open Settings →
        Session Environments. It must show whether Coder is ready, list the workspaces, show an
        environment chip in the chat that uses one, and let the Files page and the terminal open on
        the remote workspace.
    """,
    machines=["ubuntu-24.04-desktop"],
    known_issues="#22238",
)
def test_providers_agent_files_and_defaults(tester):
    """Agent files in projects: which agents appear, which is the default, and what doctor says

    As someone who keeps agent files in my repos and my home folder, I want Kiro Crew to list the
    right agents per project, keep my chosen default and call out files that cannot work, so that
    the agent I start is the one I meant.
    """
    tester.play("""
        In the first test repo create `.kiro/agents/kirocrew.json` with a plain agent spec. Open a
        chat on that project and send "Say hello."
    """)
    tester.play("""
        Put a Kiro Crew chat slot on the first repo and a second slot on the second repo. In each
        repo create one agent file with a different name under `.kiro/agents`. Open the agent picker
        in each chat.
    """)
    tester.play("""
        In the chat's agent picker choose an installed agent and press "Set as default". Restart
        Kiro Crew. Open a new chat. Type `default` in the picker's search box.
    """)
    tester.play("""
        Open Settings → Custom agents, choose a default template and start a plain new chat.
    """)
    tester.play("""
        In `~/.kiro/agents` create `reviewer.md` and a `reviewer.json` with the same name. Open the
        agent picker, then run `kirocrew doctor` in a terminal.
    """)
    tester.play("""
        Make an agent whose spec has a `welcomeMessage`. Switch a chat to that agent, then switch
        away and back.
    """)
    tester.play("""
        Edit one agent's spec so an MCP server entry points at a program path that does not exist.
        Run `kirocrew doctor`.
    """)

    tester.check("""
        The repo's `kirocrew.json` is refused with a reason, and the Crew's own agent spec is not
        shadowed: the chat still behaves as the Crew spec says.
    """)
    tester.check("""
        Each chat lists its own project's local agent at once, without a restart, and does not list
        the other project's.
    """)
    tester.check("""
        The chosen agent stays the default after restart. The stock `default` bot is not listed in
        the picker or its search; it is found only on the Bots page.
    """)
    tester.check("A plain new chat uses the template chosen as default.")
    tester.check("""
        The agent is listed once, and doctor says the `.md` file is shadowed by the `.json` with the
        same name.
    """)
    tester.check("""
        The welcome hint is shown once, the first time, and not again on the second switch.
    """)
    tester.check("Doctor flags the dead path, naming the agent and the missing program.")

    tester.look_for("Whether a refused agent file is explained in the chat or only in doctor.")
    tester.look_for("Whether the agent picker needs a reload to show a file you have just added.")
