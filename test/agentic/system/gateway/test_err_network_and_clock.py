"""Story err-network-and-clock, for an AI tester. It has no gate, so it only reports. ../../README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic


@agentic.story(
    priority="P1",
    sign_in="builder_id",
    preconditions={"machine": "clean", "network": "proxy-only"},
    operator_steps=["Approve the sign-in with the test identity, if the story gets that far."],
    variants_only=True,
    also={"persona": "new-user"},
)
@agentic.machines("ubuntu-24.04-min", "macos-arm64", "windows-11")
@agentic.budget(minutes=30)
@agentic.variant(
    "offline-after-install",
    change="The wheel installs, then the network drops before the KAS engine download.",
    preconditions={"network": "offline-after-download"},
)
@agentic.variant(
    "proxy-only",
    change="Direct egress is blocked; only an HTTP proxy in HTTPS_PROXY can reach the internet.",
)
@agentic.variant(
    "tls-intercepting-proxy",
    change="The proxy re-signs TLS with a company CA that the system trusts but Python may not.",
)
@agentic.variant(
    "auth-endpoint-blocked",
    change="Everything is reachable except the sign-in service.",
)
@agentic.variant(
    "clock-skew",
    change="The machine clock is 10 minutes fast.",
    preconditions={"network": "open"},
)
@agentic.variant(
    "windows-system-proxy",
    change="""
        Direct egress is blocked and the only way out is a proxy set in Windows Settings → Network &
        internet → Proxy, with no HTTPS_PROXY variable, as a company laptop often has. Install with
        the Windows installer. Every download, the sign-in and the first reply should use that
        proxy, or the message should say the proxy was not used and how to set it for Kiro Crew.
    """,
    machines=["windows-11"],
)
@agentic.variant(
    "windows-pac-proxy",
    change="""
        A company laptop whose proxy comes from an automatic proxy configuration script. Windows
        Settings → Network & internet → Proxy has "Use setup script" on, pointing at a PAC file on
        the test network that sends internet traffic through the proxy and everything else direct;
        there is no manual proxy and no HTTPS_PROXY variable, and direct egress is blocked. Download
        the Stable .exe from the README in Edge, install it, and go on to the sign-in screen and
        through sign-in with the company option. The app's downloads, the sign-in and the first
        reply must go through the proxy the script picks, or the app must say before sign-in that it
        could not use the system's proxy script and how to give Kiro Crew a proxy.
    """,
    machines=["windows-11"],
    known_issues="#6498",
)
@agentic.variant(
    "macos-desktop-company-ca",
    change="""
        A company Mac whose only way out is a TLS-intercepting proxy set in System Settings →
        Network → Proxies, and whose company certificate is trusted in the macOS Keychain (Safari
        and the system trust it). There is no HTTPS_PROXY and no SSL_CERT_FILE in any shell. Install
        the desktop app from the DMG, open it from the Dock, sign in, send "Say hello.", then add
        one remote MCP server from the Popular list and install the agent's browser from Settings →
        Browser. Every download, the sign-in, the first reply, the MCP server and the browser
        install must trust the Keychain's company certificate, or the message must say a company
        certificate was not trusted and how to give it to Kiro Crew.
    """,
    machines=["macos-arm64"],
    known_issues="#5602 #30450 #17724",
)
def test_err_network_and_clock(tester):
    """Install and sign in on a restricted network or a wrong clock

    As a new user behind a corporate proxy, on a flaky connection, or on a machine whose clock is
    off, I want Kiro Crew to tell me what the network or clock problem is, so that I can fix it or
    ask IT the right question.
    """
    tester.play("Set up the network or clock condition the variant names before the story starts.")
    tester.play("""
        Install with the README's one-line install (the desktop app on Windows), open the dashboard,
        sign in, and send "Say hello."
    """)
    tester.play("At each failure, read the message and do what it says.")

    tester.check("""
        Every network failure names what could not be reached (the download server, the sign-in
        service, the model service) in plain words.
    """)
    tester.check("A proxy set in HTTPS_PROXY is used for every step, including sign-in.")
    tester.check("""
        A TLS-intercepting proxy produces a certificate message that says how to trust the company
        certificate, not a generic connection error.
    """)
    tester.check("Nothing hangs: each failure shows within 60 s, or progress is shown.")
    tester.check("A clock far enough off to break sign-in is named as the cause.")

    tester.look_for("""
        Today the dashboard says "Kiro auth service is unreachable." under the title "Could not
        start the sign-in. Check your connection and try again."
    """)
    tester.look_for("""
        Today a failed engine download says "Kiro Crew could not install its KAS engine: …" with a
        Retry button; check Retry works once the network is back.
    """)
