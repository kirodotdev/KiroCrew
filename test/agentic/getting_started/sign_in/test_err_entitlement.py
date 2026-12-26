"""Story err-login-entitlement, for an AI tester. It has no gate, so it only reports. ../../README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic


@agentic.story(
    priority="P1",
    sign_in="idc",
    preconditions={"machine": "crew-installed"},
    operator_steps=["Approve the sign-in with a test identity that has no Kiro subscription."],
    also={"persona": "new-user"},
)
@agentic.machines("macos-arm64")
@agentic.budget(minutes=10)
@agentic.variant(
    "idc-no-profile",
    change="Identity Center test user with no Kiro profile assigned.",
)
@agentic.variant(
    "builder-id-no-access",
    change="""
        A Builder ID that has never used Kiro. If its chats run, Kiro gave it the free plan: report
        that and leave out the checks, because the account then has access.
    """,
    sign_in="builder_id",
)
@agentic.variant(
    "social-no-access",
    change="""
        A GitHub test account that has never used Kiro. If its chats run, Kiro gave it the free
        plan: report that and leave out the checks, because the account then has access.
    """,
    sign_in="github",
)
def test_err_login_entitlement(tester):
    """I sign in with an account that has no Kiro access

    As a new user whose account is not set up for Kiro yet, I want to be told at sign-in that this
    account has no Kiro access and what to do, so that I do not find out only when my first chat
    fails.
    """
    tester.play("Sign in from the dashboard with the account the variant names.")
    tester.play('Read what the dashboard says after approval. Send "Say hello."')

    tester.check("""
        The dashboard says, at sign-in, that the account has no Kiro access, and who can give it
        (the company's Kiro admin, or where an individual subscribes).
    """)
    tester.check("""
        It does not say "Sign-in failed" with no detail, and it does not store an identity that
        cannot run agents.
    """)
    tester.check("""
        If the user sends a message anyway, the reply says that Kiro Crew needs a sign-in when none
        was stored, or else that the account has no Kiro access.
    """)

    tester.look_for("""
        Today an Identity Center user with no Kiro profile reads "This account has no Kiro profile,
        so it can't run chats. Sign in with an account that has a Kiro subscription.", in the
        dashboard and from `kirocrew kas login`. Is it clear who can give the access?
    """)
