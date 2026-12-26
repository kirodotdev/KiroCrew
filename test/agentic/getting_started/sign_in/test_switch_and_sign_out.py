"""Story login-switch-and-sign-out, for an AI tester. It has no gate, so it only reports. ../../README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic


@agentic.story(
    priority="P1",
    sign_in="builder_id",
    operator_steps=["Approve the second sign-in with a second test identity."],
    known_issues="#25964 #13766 #31280",
    also={"tier": "nightly"},
)
@agentic.machines("macos-arm64", "windows-11")
@agentic.budget(minutes=20)
@agentic.variant(
    "bonus-credits-and-profile-switch",
    change="""
        Start with an identity that has bonus credits. The credits pill must count the bonus
        credits, and the account window that it opens must show them and the email ("Show email").
        Then switch to another profile or Identity Center user. The pill must show the new
        profile's credits, must not flip back and forth, and must never show the previous user's
        number.
    """,
    machines=["macos-arm64"],
    known_issues="#779 #940 #1147 #26158",
    also={"tier": "manual"},
)
@agentic.variant(
    "same-profile-after-sign-out",
    change="""
        Sign out as account A and sign in as account B, where both have the same profile ARN. Read
        the model picker and the chat list afterwards. The model list must be account B's. The chats
        must still be there, and their next message must run as account B, with no restart.
    """,
    machines=["windows-11"],
    known_issues="#25608",
    also={"tier": "manual"},
)
def test_login_switch_and_sign_out(tester):
    """Switch to another account, then sign out

    As someone who signed in with the wrong account, I want to switch to the right one, and later
    sign out, so that my agents run as the account I mean.
    """
    tester.play("""
        With a chat open and idle, go to Settings → Kiro account and choose "Switch account". Sign
        in with the second test identity.
    """)
    tester.play("""
        Go back to the open chat and send "Say hello." Check the credit or usage display.
    """)
    tester.play("Sign in again to the same second account and check the open chat still works.")
    tester.play('Choose "Sign out". Send another message.')

    tester.check("""
        An idle chat keeps its messages through the switch and moves to the new account with its
        next message.
    """)
    tester.check("After the switch, chats and usage show the new account, not the old one.")
    tester.check("Signing in again to the same account does not close the user's idle chats.")
    tester.check("""
        After sign-out, the next message says sign-in is needed and offers the button; nothing runs
        as the old account.
    """)

    tester.look_for("Whether the dashboard says what happens to running chats before the switch.")
    tester.look_for("Whether the model list stays correct after re-sign-in.")
