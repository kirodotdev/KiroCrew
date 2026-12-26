"""Story err-login-callback-unreachable, for an AI tester. It has no gate, so it only reports. ../../README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic


@agentic.story(
    priority="P1",
    sign_in="google",
    preconditions={"machine": "crew-installed"},
    operator_steps=["Complete the Google sign-in in the laptop browser."],
    also={"tier": "nightly", "persona": "new-user", "placement": "remote-ssh"},
)
@agentic.machines("remote-linux-ssh", "laptop-macos")
@agentic.budget(minutes=15)
@agentic.variant(
    "systemd-service-gateway",
    change="""
        The gateway runs as a systemd service (no SSH variables in its environment), reached through
        an SSH tunnel.
    """,
)
@agentic.variant(
    "foreground-in-ssh",
    change="The gateway runs in the foreground of the SSH session, so it can tell it is remote.",
)
@agentic.variant(
    "docker-port-mapped",
    change="""
        The gateway runs in Docker with the port mapped to the host, and the browser is on the host.
    """,
    machines=["ubuntu-24.04-min"],
    also={"placement": "local"},
)
@agentic.variant(
    "https-tunnel",
    change="The dashboard is reached through an HTTPS tunnel or reverse proxy instead of SSH.",
)
def test_err_login_callback_unreachable(tester):
    """Browser sign-in cannot get back to a remote or containerised crew

    As a user whose crew runs on another machine or in a container, I want a browser sign-in that
    cannot come back to the crew to switch to a code quickly, so that I am not left waiting minutes
    on a page that will never finish.
    """
    tester.play("""
        Reach the remote dashboard through an SSH tunnel from the laptop, set up the way the variant
        names.
    """)
    tester.play('Choose "Continue with Google" and hand the browser page to the operator.')
    tester.play("""
        Time how long until the dashboard either finishes or offers a code. Finish with the code if
        offered.
    """)

    tester.check("""
        When the crew cannot receive a browser callback, it offers a code from the start, or
        switches to one within 30 s.
    """)
    tester.check("The switch says why in plain words.")
    tester.check("Sign-in finishes on the first or second attempt.")

    tester.look_for("""
        Today after 30 s the dashboard says "The sign-in hasn't finished yet. If you closed the
        sign-in tab, start over. If the sign-in page can't reach this computer, use a code
        instead." It falls back by itself only after 300 s.
    """)
