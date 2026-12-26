"""Story login-builder-id, for an AI tester. It has no gate, so it only reports. ../../README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic


@agentic.story(
    priority="P0",
    sign_in="builder_id",
    preconditions={"machine": "crew-installed"},
    operator_steps=["Approve the device code on the Builder ID page with the test identity."],
    known_issues="#20829",
    also={"tier": "rc", "persona": "new-user"},
)
@agentic.machines("macos-arm64", "ubuntu-24.04-desktop", "windows-11")
@agentic.budget(minutes=15)
@agentic.variant(
    "cli",
    change="""
        Sign in with `kirocrew kas login` in a terminal instead of the dashboard, then open the
        dashboard. The terminal must print the link and the code, and say within 10 s of the
        approval that you are signed in: check that in place of the sign-in offer and the code
        screen of the dashboard. On Windows with the desktop app call the `kirocrew.cmd` that the
        Windows install guide names.
    """,
)
@agentic.variant(
    "remote",
    change="""
        The gateway is on a headless box behind an SSH tunnel; approve from the laptop browser.
    """,
    machines=["remote-linux-ssh", "laptop-macos"],
    also={"placement": "remote-ssh"},
)
def test_login_builder_id(tester):
    """Sign in with AWS Builder ID

    As an individual with a free AWS Builder ID, I want to sign Kiro Crew in with it from the
    dashboard, so that my agents can run.
    """
    tester.play("""
        Open the dashboard. If it does not ask you to sign in, find where to (Settings → Kiro
        account).
    """)
    tester.play('Choose "Continue with AWS Builder ID".')
    tester.play("""
        Open the link the dashboard shows, check the code there matches the one on the dashboard,
        and hand approval to the operator.
    """)
    tester.play('Come back to the dashboard without reloading it. Send "Say hello."')
    tester.play("Restart the gateway (or the app) and check you are still signed in.")

    tester.check("""
        The dashboard offers sign-in before the first chat, not only after a failed one.
    """)
    tester.check("""
        The code and the link are shown together, with a copy button, and the link opens in a new
        tab.
    """)
    tester.check("""
        The dashboard notices approval by itself within 10 s. Settings → Kiro account then says who
        is signed in ("Show email" makes the email readable).
    """)
    tester.check("The first chat after sign-in works without starting a new chat or resending.")
    tester.check("Sign-in survives a restart.")

    tester.look_for("""
        The code screen ("Finish in your browser", "Check the page shows this code"): is it clear
        that the page already has the code filled in?
    """)
    tester.look_for("Whether the account panel shows the email and account type.")
