"""Story err-session-lapse, for an AI tester. It has no gate, so it only reports. ../../README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic


@agentic.story(
    priority="P0",
    sign_in="builder_id",
    operator_steps=[
        """
        Help to bring the sign-in into the state the variant names: leave the machine off until the
        access token has run out, or end the test identity's sessions at its provider, so that the
        next refresh is refused.
        """,
        "Approve the re-sign-in with the same test identity.",
    ],
    known_issues="#30605 #17061 #29756 #22122 #20829",
    also={"tier": "rc", "persona": "new-user"},
)
@agentic.machines("macos-arm64", "windows-11", "remote-linux-ssh")
@agentic.budget(minutes=20)
@agentic.variant(
    "access-token-expired",
    change="""
        The access token has expired but the refresh token is still good. The user should notice
        nothing.
    """,
)
@agentic.variant(
    "refresh-refused",
    change="""
        The refresh token is refused by the issuer. Today the banner reads "Sign-in expired.", or
        "Kiro refused to renew your sign-in" while the access token still works.
    """,
)
@agentic.variant(
    "transient-network-on-refresh",
    change="""
        The network drops for 30 s during a refresh. The user should see a network problem, not "Not
        signed in".
    """,
)
@agentic.variant(
    "overnight-on-remote",
    change="""
        The remote crew's sign-in lapses overnight with scheduled jobs running. Check what the user
        sees in the morning and whether failed jobs say why.
    """,
    machines=["remote-linux-ssh", "laptop-macos"],
    also={"placement": "remote-ssh"},
)
def test_err_session_lapse(tester):
    """My sign-in lapses after the first day

    As a user whose sign-in has expired or been refused, I want the dashboard to tell me before or
    when it matters and let me sign in again right there, so that I never have to open a terminal or
    lose the message I was sending.
    """
    tester.play("Put the sign-in into the state the variant names.")
    tester.play('Open the dashboard. Note any banner. Send "Say hello."')
    tester.play("""
        If the dashboard asks for a new sign-in, do what it says, without using a terminal.
    """)
    tester.play("""
        Check whether the message you sent goes through, or what you must do to resend it.
    """)

    tester.check("""
        When the refresh works, the message is answered as usual: no banner, no error, and nothing
        asks for a sign-in.
    """)
    tester.check("""
        When the sign-in has lapsed (the refresh was refused, or there is nothing to refresh with),
        a banner says so before the user sends a message, when Kiro Crew can know.
    """)
    tester.check("""
        When the sign-in has lapsed, the chat error says that a sign-in is needed and has a "Sign
        in" button that opens the sign-in choices right there. After a network problem, the error
        says that, and asks for no sign-in.
    """)
    tester.check("Signing in again needs no terminal command on any OS.")
    tester.check("""
        When the sign-in had lapsed: after signing in again, the failed message can be resent with
        one click, or is resent by itself; the user does not have to start a new chat.
    """)

    tester.look_for("""
        The words of the chat error. Today it says "Sign in to Kiro to keep chatting" beside the
        "Sign in" button, and does not say whether the sign-in expired or was refused.
    """)
    tester.look_for("""
        Whether every text that sends the user to the sign-in names the place where it is: Settings
        → Kiro account.
    """)
