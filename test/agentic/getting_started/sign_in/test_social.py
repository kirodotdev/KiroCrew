"""Story login-social, for an AI tester. ../../README.md says how to read it."""

from kiroagentic import agentic


@agentic.story(
    priority="P0",
    sign_in="google",
    preconditions={"machine": "crew-installed"},
    operator_steps=[
        "Finish the sign-in in the browser with the test account. Such pages block automated ones.",
    ],
    known_issues="#19662",
)
@agentic.variant("github", change='Choose "Continue with GitHub".', sign_in="github")
@agentic.variant(
    "remote-gateway",
    change="""
        Kiro Crew is on a server without a display. Stop its service if one runs. Start it with
        `kirocrew gateway` in an SSH session, and open its dashboard on the laptop through an SSH
        tunnel. The dashboard must show a code to approve at once, and must not wait for the browser
        to come back.
    """,
    machines=["remote-linux-ssh"],
)
def test_login_social(tester):
    """Sign in with Google or GitHub

    As someone who signs in to everything with Google or GitHub, I want to sign Kiro Crew in the
    same way, so that I do not need another account.
    """
    tester.play("Open the dashboard and find where to sign in to Kiro.")
    tester.play('Choose "Continue with Google" and hand the browser page to the operator.')
    tester.play('When the sign-in is done, go back to the dashboard and send "Say hello."')
    tester.play("Open the account window from the credits in the top bar.")

    tester.check("""
        When the browser is on the same machine as Kiro Crew, the dashboard goes on by itself after
        the sign-in, with no code to copy, and the browser tab says that the login is complete.
    """)
    tester.check("The message gets a reply.")
    tester.check("""
        The account window names the account or how it signed in, and does not say "Account details
        unavailable".
    """)

    tester.look_for("What happens when the operator picks another way to sign in on that page.")
