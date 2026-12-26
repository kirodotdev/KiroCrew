"""Story err-kiro-cli-states, for an AI tester. It has no gate, so it only reports. ../../README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic


@agentic.story(
    priority="P1",
    sign_in="builder_id",
    preconditions={"machine": "clean", "kiro_cli": "too-old"},
    operator_steps=["Approve a sign-in with the test identity, if asked."],
    variants_only=True,
    also={"tier": "nightly"},
)
@agentic.machines("macos-arm64", "ubuntu-24.04-min", "windows-11")
@agentic.budget(minutes=15)
@agentic.variant("too-old", change="A Kiro CLI older than the minimum Kiro Crew supports.")
@agentic.variant(
    "stored-pick-binary-missing",
    change="""
        Kiro Crew was set to use Kiro CLI, then the binary was removed. Today the error reads
        "kiro-cli not found (…). Install it from …, or point KIROCREW_KIRO_BIN at the binary."
    """,
    preconditions={"kiro_cli": "absent"},
)
@agentic.variant(
    "signed-in-vault-empty",
    change="""
        Kiro CLI is signed in; Kiro Crew's own sign-in is empty. Agents run, so the card should not
        say signed out.
    """,
    preconditions={"kiro_cli": "signed-in"},
    known_issues="#27049",
)
@agentic.variant(
    "slow-to-answer",
    change="""
        A current Kiro CLI is installed and signed in, but it is slow to answer the first time it is
        asked (stand in for a busy laptop or a first-launch antivirus scan by putting a wrapper
        ahead of it on PATH that waits 20 s before running the real binary). The setup screen must
        say the check for Kiro CLI took too long and offer to check again, never that Kiro CLI is
        missing or that setup or sign-in is required, and the next check must pass once Kiro CLI
        answers.
    """,
    preconditions={"kiro_cli": "signed-in"},
    known_issues="#29796",
)
@agentic.variant(
    "updated-while-running",
    change="""
        Kiro CLI is signed in and Kiro Crew is set to use it. After the first reply, leave Kiro Crew
        running and update Kiro CLI the way its own update command does (the old binary is replaced
        or moved while the gateway still runs), then send "Say hello." in the same chat and in a new
        one. Both must answer, or the chat must say Kiro CLI was just updated and offer to reconnect
        in one click, never "not found" or a reinstall.
    """,
    machines=["windows-11", "macos-arm64"],
    preconditions={"kiro_cli": "signed-in"},
    known_issues="#16343",
)
@agentic.variant(
    "binary-missing-searched-dirs",
    change="""
        Rename Kiro CLI so it is no longer on PATH (move the binary away), then start a session on
        the Kiro CLI harness. The error must list the folders that were searched and name the
        environment variable that points at the binary.
    """,
    machines=["ubuntu-24.04-min"],
    preconditions={"kiro_cli": "absent"},
    known_issues="#7284",
    also={"tier": "manual"},
)
def test_err_kiro_cli_states(tester):
    """Kiro CLI is old, missing, or signed in differently

    As someone who already has some version of Kiro CLI on my machine, I want Kiro Crew to work out
    what it can use and tell me plainly when my Kiro CLI is the problem, so that I do not get
    blocked by a tool I may not even need.
    """
    tester.play("Set up Kiro CLI the way the variant names before the story starts.")
    tester.play("""
        Install Kiro Crew with the README's one-line install (the desktop app on Windows) and open
        the dashboard.
    """)
    tester.play('Follow what the setup screen says until you can send "Say hello."')

    tester.check("""
        When Kiro Crew can run without Kiro CLI, an old or missing Kiro CLI does not block the user.
    """)
    tester.check("""
        When it does need a newer Kiro CLI, the screen says which version is needed and how to
        update, with a button where the dashboard can do it.
    """)
    tester.check("""
        The setup screen, the sign-in card and the actual behaviour agree on which sign-in agents
        use.
    """)

    tester.look_for("""
        The "Set up Kiro" screen's commands, and whether they work on this OS.
    """)
