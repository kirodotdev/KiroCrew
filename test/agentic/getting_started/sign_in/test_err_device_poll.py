"""Story err-login-device-poll, for an AI tester. It has no gate, so it only reports. ../../README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic

from ...presets import linux_mac_and_windows


@agentic.story(
    priority="P1",
    sign_in="google",
    preconditions={"machine": "crew-installed"},
    operator_steps=[
        """
        Before the story, run a local stand-in for the sign-in service's code flow on this machine,
        built from RFC 8628, and point Kiro Crew at it. No real account is used.
        """,
        "Start Kiro Crew so that it cannot receive a browser callback, as on a remote box.",
    ],
    also={"tier": "nightly", "persona": "new-user"},
)
@linux_mac_and_windows
@agentic.budget(minutes=15)
@agentic.variant("refused", change='Choose "Deny" on the code page instead of approving.')
@agentic.variant(
    "code-expires",
    change="The code is valid for 1 minute. Wait 90 s before opening the link, then approve.",
)
@agentic.variant(
    "service-hiccup",
    change="""
        The sign-in service answers the first three status checks with a server error, then works.
    """,
)
def test_err_login_device_poll(tester):
    """I approve (or refuse) a sign-in code, and the dashboard follows

    As a user whose crew signs in with a code (a remote box, a container), I want the dashboard to
    notice within seconds when I approve, refuse or miss the code, so that I am never left watching
    a spinner for a sign-in that already ended.
    """
    tester.play('Open the dashboard and choose "Continue with Google".')
    tester.play("""
        The dashboard shows a code and a link. Open the link. It is a test identity provider
        standing in for Google, so you may use it. Choose "Approve (test user)", unless the variant
        says otherwise.
    """)
    tester.play("""
        Go back to the dashboard and watch it for up to 2 minutes, or until it says you are signed
        in or shows an error. Read every message.
    """)
    tester.play("If it offers to start again, take it once and read what happens.")

    tester.check("After approval, the dashboard says who is signed in within 15 s.")
    tester.check("""
        After a refusal, the dashboard says the sign-in was refused within 15 s and offers to start
        again. It does not keep waiting until the code expires.
    """)
    tester.check("""
        When the code expires before approval, the dashboard says so in plain words and offers a new
        code in one click.
    """)
    tester.check("""
        A short outage of the sign-in service while waiting shows no error, and the sign-in finishes
        once the code is approved.
    """)

    tester.look_for("""
        Whether the code and link are shown together, and whether the link already carries the code.
    """)
    tester.look_for('What the dashboard shows between approval and "signed in".')
