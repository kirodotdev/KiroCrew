"""Story err-login-abandon, for an AI tester. It has no gate, so it only reports. ../../README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic


@agentic.story(
    priority="P1",
    sign_in="builder_id",
    preconditions={"machine": "crew-installed"},
    operator_steps=["Cancel, close or wait out the sign-in as the variant says."],
    known_issues="#29844",
    also={"tier": "nightly", "persona": "new-user"},
)
@agentic.machines("macos-arm64", "windows-11", "ubuntu-24.04-min")
@agentic.budget(minutes=15)
@agentic.variant(
    "cancel-in-browser",
    change="Cancel on the provider's sign-in page.",
    sign_in="google",
)
@agentic.variant("code-expired", change="Wait until the device code expires without approving it.")
@agentic.variant(
    "gateway-restart",
    change="""
        Restart the gateway after starting the sign-in and before approving. Today this says "We
        lost the connection to Kiro Crew, which may have restarted. Start over to sign in again.",
        or "No pending login with that id." when the restart was very quick.
    """,
)
@agentic.variant(
    "popup-blocked",
    change="The browser blocks the new tab the dashboard opens.",
    sign_in="google",
)
@agentic.variant(
    "tab-closed",
    change="Close the sign-in tab without doing anything.",
    sign_in="google",
)
@agentic.variant(
    "chat-tab-stale",
    change="""
        Start a sign-in from a chat's sign-in prompt, then let that chat's session end before
        approving. If the sign-in goes on all the same, approve it: it must finish, and then the
        checks on an interruption do not apply.
    """,
    known_issues="#30350",
)
def test_err_login_abandon(tester):
    """A sign-in I started does not finish

    As a new user whose sign-in got interrupted, I want the dashboard to notice and let me start
    again in one click, so that a cancelled or stale attempt never leaves me stuck.
    """
    tester.play("Start a sign-in from the dashboard.")
    tester.play("Interrupt it the way the variant names.")
    tester.play("""
        Go back to the dashboard and read what it shows. Start again and finish the sign-in with the
        operator.
    """)

    tester.check("""
        Within 30 s of the interruption (or of the code expiring), the dashboard says what happened
        in plain words.
    """)
    tester.check("""
        A "Start over" or "Try again" button is one click and starts a fresh attempt. After a
        cancelled browser sign-in, a new code that the dashboard shows by itself counts as that.
    """)
    tester.check("""
        The second attempt succeeds and nothing from the first one lingers (no old link still
        clickable).
    """)

    tester.look_for("""
        Today device-flow failures say "Sign-in failed" / "Something went wrong while waiting for
        approval" with no detail.
    """)
    tester.look_for("""
        Today a cancelled browser sign-in may restart by itself on a code; check the user
        understands why.
    """)
