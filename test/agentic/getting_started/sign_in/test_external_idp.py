"""Story login-external-idp, for an AI tester. ../../README.md says how to read it."""

from kiroagentic import agentic


@agentic.story(
    priority="P1",
    sign_in="external_idp",
    preconditions={"machine": "crew-installed"},
    operator_steps=["Finish the sign-in on the company's own page with the test user."],
    known_issues="#24639 #24455",
)
def test_login_external_idp(tester):
    """Sign in through my company's own identity provider (Entra ID, Okta)

    As an employee whose company signs in to Kiro through its own identity provider and not through
    AWS Identity Center, I want a sign-in option that fits, so that I do not have to pretend that my
    company account is a personal one.
    """
    tester.play("""
        Open the dashboard on the machine that runs Kiro Crew and read every sign-in option. Choose
        the one that fits this user.
    """)
    tester.play("Enter the user's work email address and hand the company's page to the operator.")
    tester.play('Go back to the dashboard and send "Say hello."')

    tester.check("One option is for people who sign in with a work account or a work email.")
    tester.check("It leads to the company's sign-in page and back, and the user is signed in.")
    tester.check("The message gets a reply.")

    tester.look_for("The exact words of the option, and whether this user would have found it.")
