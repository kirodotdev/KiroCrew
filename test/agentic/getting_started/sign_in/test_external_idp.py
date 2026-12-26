"""Story login-external-idp, for an AI tester. It has no gate, so it only reports. ../../README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic


@agentic.story(
    priority="P1",
    sign_in="external_idp",
    preconditions={"machine": "crew-installed"},
    operator_steps=[
        """
        Complete the company identity provider's sign-in with a test user, if a sign-in page is
        reached.
        """,
    ],
    known_issues="#24639 #24455",
    also={"persona": "new-user"},
)
@agentic.machines("windows-11", "macos-arm64")
@agentic.budget(minutes=15)
def test_login_external_idp(tester):
    """Sign in through my company's own identity provider (Entra ID, Okta)

    As an employee whose company signs in to Kiro through its own identity provider (Microsoft Entra
    ID, Okta) rather than AWS Identity Center, I want a sign-in option that fits, so that I do not
    have to pretend my company account is a personal one.
    """
    tester.play("""
        Open the dashboard and look at every sign-in option. Pick the one a user from an Entra ID or
        Okta company would pick.
    """)
    tester.play("Follow it to the end, handing any identity-provider page to the operator.")
    tester.play("""
        If no option fits, record what the user would try (the personal option, the company SSO
        option) and what happens.
    """)

    tester.check("There is an option whose label covers non-AWS company identity providers.")
    tester.check("Choosing it leads to the company's sign-in page and back, signed in.")
    tester.check("""
        If this sign-in type is not supported yet, the dashboard says so where the user looks for
        it, and points to what to use instead.
    """)

    tester.look_for("""
        Which option fits. Today it is "Work account — sign in with my work email". Its form takes a
        work email domain or a Kiro start URL, and the browser must be on the same computer. Record
        exactly what the user is offered.
    """)
