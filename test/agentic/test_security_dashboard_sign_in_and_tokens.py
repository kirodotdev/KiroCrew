"""Story security-dashboard-sign-in-and-tokens, for an AI tester. It has no gate, so it only reports. README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic

from .presets import linux_and_mac


@agentic.story(
    priority="P0",
    sign_in="any",
    operator_steps=[
        """
        For the CLI-token step, run a small listener on the gateway's port after the gateway is
        stopped, that only records what it receives. Read what it recorded only after the tester's
        command.
        """,
        """
        For the signing-key step, copy token_signing.key out of the crew's data home, then cut the
        real file to 10 bytes. Restore the copy afterwards.
        """,
        """
        A second computer on the same network as the tester's machine, with a browser and a
        terminal, is needed for the first step.
        """,
    ],
    known_issues="#20993 #23283 #2388 #676 #14457",
)
@linux_and_mac
@agentic.budget(minutes=45)
@agentic.variant(
    "twenty-hour-refresh",
    change="""
        Leave a signed-in dashboard tab open for more than 20 hours (a laptop that stays awake). Use
        the page: it must have renewed its session by itself without a sign-in page. Before the day
        passes, copy the refresh cookie in the developer tools. After the renewal, paste the old
        copy back and reload: the old one must be refused and the page must ask for a sign-in, not
        accept it.
    """,
    known_issues="#338",
)
@agentic.variant(
    "phone-stays-signed-in-two-hours",
    change="""
        Scan the phone-access QR code from the dashboard with the phone and send one message. Lock
        the phone for two hours. While it is locked restart the crew on the computer and apply an
        update if one is waiting. Open the phone again: it must still be signed in and reconnect, or
        say in plain words that the crew restarted, without asking for a new QR code.
    """,
    machines=["macos-arm64", "phone"],
    known_issues="#5763 #6660",
    also={"placement": "phone"},
)
@agentic.variant(
    "tailscale-allowed-logins-damaged",
    change="""
        With the dashboard shared on a tailnet, set the tailnet allowed logins setting to a value of
        the wrong type (for example the text "all" instead of a list) and restart. A second device
        on the same tailnet must be refused and not let in, and the log or Settings must say that
        the setting could not be read.
    """,
    machines=["ubuntu-24.04-server"],
    known_issues="#7433",
)
def test_security_dashboard_sign_in_and_tokens(tester):
    """Only I can open my dashboard, and signing out, tokens and a damaged key behave the way they
    say

    As the only person who should reach my crew's dashboard, I want the page closed to other
    machines, sign-out to really end a session, long-open pages to stay signed in safely and a
    damaged signing key to stop the gateway with a clear fix, so that nobody else can ride on my
    session.
    """
    tester.play("""
        Start Kiro Crew and open the sign-in link it printed. Check the dashboard opens. Note the
        address and port in the address bar.
    """)
    tester.play("""
        On a second computer on the same network, find the first computer's network address and try
        to open that address with the gateway's port in a browser, then try `curl` against it. Try
        the same port with the host name too.
    """)
    tester.play("""
        Sign in on two different browsers (open a fresh sign-in link in the second one). In the
        first browser open the browser's developer tools and copy the value of the dashboard cookie.
        Log out from the dashboard's account menu. Paste the copied cookie back with the developer
        tools and reload. In a terminal run `kirocrew logout` as well and read what it says.
    """)
    tester.play("""
        Sign in again on both browsers. In the first, choose "Sign out everywhere". Reload the
        second browser, wait one minute and reload it again.
    """)
    tester.play("""
        Stop the gateway. Have the operator start the recording listener on the gateway's port. In a
        terminal run `kirocrew token` and read what it says. Ask the operator what the listener
        recorded.
    """)
    tester.play("""
        Stop the gateway, have the operator cut token_signing.key to 10 bytes, and start Kiro Crew
        again. Read the terminal. Run `kirocrew doctor`. Have the operator restore the key.
    """)

    tester.check("""
        The dashboard answers only on this computer. The second computer cannot connect on the
        network address or the host name, by browser or curl, and the connection is refused or times
        out; there is no sign-in page for anyone else.
    """)
    tester.check("""
        The copied cookie is rejected after log out and the page shows the sign-in page, not the
        dashboard. `kirocrew logout` finishes without an error and says the session ended.
    """)
    tester.check("""
        After "Sign out everywhere" the second browser is signed out too, and a minute later it does
        not quietly sign itself back in.
    """)
    tester.check("""
        `kirocrew token` does not send its secret to something that only looks like the gateway: the
        listener recorded no token or secret, and the command says the gateway could not be verified
        or is not running.
    """)
    tester.check("""
        A damaged signing key stops the gateway with a CRITICAL message that names the file and says
        how to recover, and `kirocrew doctor` reports the same problem. No dashboard starts with a
        weak key.
    """)

    tester.look_for("""
        Whether the CLI's refusal tells the user what to do, or only prints an error.
    """)
    tester.look_for("""
        Any chance to reach the dashboard from the second computer, even for the sign-in page.
    """)
    tester.look_for("Whether a sign-out leaves a working cookie behind on the other browser.")
