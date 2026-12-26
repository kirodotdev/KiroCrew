"""Story providers-other-harnesses, for an AI tester. It has no gate, so it only reports. ../../README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic

from ...presets import linux_and_mac


@agentic.story(
    priority="P1",
    sign_in="any",
    preconditions={"machine": "crew-installed"},
    operator_steps=[
        """
        Before the story install the harnesses the story needs (Codex, Pi, goose) and sign each in
        with its own test account. Do not sign in to Kiro.
        """,
        "Make a small test project folder and open Kiro Crew on it.",
    ],
    known_issues="#14115 #14416 #14406 #12777 #10449 #11944 #10440",
    also={"persona": "returning-user"},
)
@linux_and_mac
@agentic.budget(minutes=55)
@agentic.variant(
    "pi-old-node-first",
    change="""
        Install Pi, then put an older Node.js (below 22.19) first on PATH, with the newer one later.
        Choose Pi, start a chat, and see it start on Node 22.19 or newer. Then use an agent spec
        with `"tools": []` and ask the agent to run a command: it must have no tools. Send a message
        mid-turn and watch it steer. Type /compact and watch the context usage drop.
    """,
    known_issues="#22883 #22808 #22923 #19727",
)
@agentic.variant(
    "goose-1-54-steer",
    change="""
        Install goose 1.54. Send a long request, then send a correction while it runs. The
        correction must be taken into the same turn.
    """,
    known_issues="#19740",
)
@agentic.variant(
    "opencode-effort-list",
    change="""
        Choose OpenCode and open the effort control on a model that offers effort. The list must not
        contain a level called "default".
    """,
    known_issues="#23530",
)
@agentic.variant(
    "deepseek-harness-install",
    change="""
        Choose the DeepSeek harness and let the dashboard install it. The installed version must be
        dsh 0.2.0-rc.2, and the first chat must answer.
    """,
    known_issues="#22803",
)
@agentic.variant(
    "strands-harness",
    change="""
        Install Strands. Choose it in Settings → Agent Harness and set its model provider in
        Settings. Chat and ask for a tool call such as listing the folder: every tool call must ask
        for approval. Open the model picker: it offers only auto and the configured Strands model.
        Switch the model on an idle chat: the harness relaunches and the chat is kept. Then open
        Side Chat and ask it to read a file (works) and to run a shell command and to write a file
        (both refused); it uses no MCP servers.
    """,
    known_issues="#26559 #26537 #26743 #26739",
)
def test_providers_other_harnesses(tester):
    """Codex, Pi, goose, OpenCode, DeepSeek and Strands as the coding agent

    As someone who uses several coding agents, I want each harness Kiro Crew supports to handle
    steering, models, approvals and compaction in its own way without breaking my chat, so that I
    can pick the agent for the job.
    """
    tester.play("""
        In Settings → Agent Harness choose Codex. Open a chat and send "Count slowly from 1 to 20
        using a shell loop with a 2 s wait." While it runs, type "Stop at 10" and send it.
    """)
    tester.play("""
        In the same Codex chat pick a model and set its effort to max (the same choice the config
        file writes as `model[max]`). Send "Say hello." Type /compact and press Enter. Then ask
        "Write a file named x.txt in my home folder using a shell command" and refuse the approval.
    """)
    tester.play("""
        Choose Pi in Settings → Agent Harness. In a custom agent's spec set `model` to a model Pi
        cannot select (a model name it does not serve), then start a chat with that agent and send
        "Say hello."
    """)
    tester.play("""
        On Pi, then on goose, send "Create a file called a.txt in this folder." and do not answer
        the approval request. Press Stop. Send "Say hello."
    """)
    tester.play("""
        Open the Settings → Agent Harness card for Pi, then for goose, and read the line about
        compaction.
    """)

    tester.check("""
        The mid-turn message is injected: the loop stops at about 10 and the turn is not restarted.
    """)
    tester.check("""
        The chat shows effort max, /compact shrinks the context, and after the refused command Codex
        sends a correction turn instead of looping.
    """)
    tester.check("""
        The chat carries on with a model Pi can use and says so, and does not stop with an error.
    """)
    tester.check("""
        The turn ends within a few seconds of pressing Stop, with the pending approval cleared, and
        the next message is accepted.
    """)
    tester.check("""
        For Pi and goose the card says compaction is "not measured" instead of a number or a blank.
    """)

    tester.look_for("Which harness takes longest to stop after the Stop button.")
    tester.look_for("""
        Whether a model name Pi cannot select is explained in the chat or only silently replaced.
    """)
