"""Story firstrun-import-existing-agents, for an AI tester. It has no gate, so it only reports. ../../README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic


@agentic.story(priority="P1", sign_in="builder_id", also={"tier": "nightly"})
@agentic.machines("macos-arm64", "ubuntu-24.04-min")
@agentic.budget(minutes=20)
@agentic.variant(
    "nothing-to-import",
    change="No other agents on the machine. The screen should say so briefly or not appear.",
)
@agentic.variant(
    "replay-from-settings",
    change="""
        Skip the import at first run, then run it later from Settings → General (Import from another
        agent).
    """,
)
def test_firstrun_import_existing_agents(tester):
    """First run imports what I set up in other agents

    As someone who already uses other coding agents, I want Kiro Crew's first run to find my
    existing setup and bring over what makes sense, so that I do not start from zero.
    """
    tester.play("""
        Before the story, seed the home directory with a small, synthetic setup for other agents
        (~/.claude, ~/.codex, ~/.gemini) with one MCP server, one instruction file and one skill
        each. Use no real credentials.
    """)
    tester.play("""
        Open the dashboard for the first time and go through the import screen. Read what it found
        and what it proposes.
    """)
    tester.play("Import everything it offers, then finish the rest of the first-run screens.")
    tester.play("""
        Check in the dashboard that the imported items are there (MCP servers in Customize → MCP
        Servers, instructions as lessons in Settings → Memory, skills in Customize → Skills). The
        MCP servers arrive switched off: turn them on there and start a new chat.
    """)
    tester.play('Ask the agent "Which MCP servers do you have?"')

    tester.check("""
        The import screen lists what it found, by source, in plain words, and says what it will and
        will not copy.
    """)
    tester.check("""
        Nothing is imported without the user's choice, and secrets in the seeded config are not
        shown in full.
    """)
    tester.check("If saving the import fails, the user can still leave the screen and continue.")
    tester.check("""
        Imported items show up where the screen said, and the agent can use an imported MCP server
        once the user has turned it on.
    """)

    tester.look_for("Items found but not offered, and whether the screen says why.")
