"""Story login-social, for an AI tester. It has no gate, so it only reports. ../../README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic


@agentic.story(
    priority="P0",
    sign_in="google",
    preconditions={"machine": "crew-installed"},
    operator_steps=[
        """
        Complete the Google or GitHub sign-in in the browser with the test account. Social sign-in
        pages block automated browsers, so this is always the operator.
        """,
    ],
    known_issues="#19662",
    also={"tier": "rc", "persona": "new-user"},
)
@agentic.machines("macos-arm64", "ubuntu-24.04-desktop", "windows-11")
@agentic.budget(minutes=15)
@agentic.variant("github-local", change='Choose "Continue with GitHub".', sign_in="github")
@agentic.variant(
    "google-remote",
    change="Gateway on a headless box behind an SSH tunnel. Expect a device code flow.",
    machines=["remote-linux-ssh", "laptop-macos"],
    also={"placement": "remote-ssh"},
)
@agentic.variant(
    "github-remote",
    change="Gateway on a headless box, Windows laptop browser.",
    machines=["remote-linux-ssh", "laptop-windows"],
    sign_in="github",
    also={"placement": "remote-ssh"},
)
@agentic.variant(
    "portal-picks-other",
    change="""
        On the sign-in page, the operator picks a sign-in method other than the one chosen in the
        dashboard.
    """,
)
def test_login_social(tester):
    """Sign in with Google or GitHub

    As someone who signs in to everything with Google or GitHub, I want to sign Kiro Crew in the
    same way, so that I do not need another account.
    """
    tester.play("Open the dashboard and find where to sign in.")
    tester.play('Choose "Continue with Google". Hand the browser page to the operator.')
    tester.play("""
        When the browser says you can close it, go back to the dashboard. Check who it says is
        signed in. Send "Say hello."
    """)
    tester.play("Open the account panel and read the account details.")

    tester.check("""
        On the same machine, sign-in goes through the browser and returns to the dashboard by
        itself, with no code to copy.
    """)
    tester.check("The browser tab says clearly that sign-in finished and the user can close it.")
    tester.check("""
        The account panel shows the signed-in account, not "Account details unavailable".
    """)
    tester.check("""
        On a remote gateway, the user gets a code to approve instead, without waiting first for a
        callback that cannot arrive.
    """)

    tester.look_for("""
        Whether the sign-in page offers other choices (Builder ID, organisation) and what happens if
        the operator picks one there.
    """)
    tester.look_for("""
        If the dashboard falls back to a code, today's copy is "The sign-in couldn't come back to
        this computer directly, so here's a code instead."
    """)
