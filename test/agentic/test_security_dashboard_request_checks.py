"""Story security-dashboard-request-checks, for an AI tester. It has no gate, so it only reports. README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic

from .presets import linux_and_mac


@agentic.story(
    priority="P1",
    sign_in="any",
    operator_steps=[
        """
        Prepare a test web page and serve it from a different local port than the dashboard (for
        example http://127.0.0.1:8099/test.html with Python's built-in web server). The page has
        three buttons that send, from the browser, a state-changing request to the dashboard, open
        the dashboard's terminal connection and load the dashboard in a frame. It contains no secret
        and sends nothing outside this machine.
        """,
        """
        For the app step, install a tiny test app whose page calls its own backend and shows the
        query parameters that the backend received.
        """,
        """
        Give the tester a small file cookie.txt that holds the tester's own dashboard cookie, copied
        from the browser's developer tools, for the curl steps. It is deleted afterwards.
        """,
    ],
    known_issues="#1534 #2077 #13945 #14251 #16477 #13191 #21779 #16794 #22991 #30592",
    also={"persona": "contributor"},
)
@linux_and_mac
@agentic.budget(minutes=40)
@agentic.variant(
    "desktop-app-frame-navigation",
    change="""
        Use the desktop app. Open the operator's test page inside the app (or an app page that tries
        to send its frame to another address) and press the button that tries to navigate the top
        window away from the dashboard origin. The navigation must be blocked. After a few minutes
        of use, read the desktop app's chromium.log: it must not contain the dashboard token in any
        `?token=` address.
    """,
    machines=["macos-arm64"],
    known_issues="#23868 #19551",
)
def test_security_dashboard_request_checks(tester):
    """The dashboard's API refuses foreign pages, wrong hosts, anonymous writes and malformed
    requests without falling over

    As someone who runs the dashboard next to other web pages and local tools, I want its API to
    refuse requests from other sites, from the wrong host name, without a token or in a broken
    shape, and to keep running afterwards, so that a web page I visit cannot drive my crew and a bad
    request cannot take it down.
    """
    tester.play("""
        Sign in to the dashboard. With `curl` and the copied cookie, request a harmless page (for
        example the status page) once with the normal host, and once with the header `Host:
        evil.example`.
    """)
    tester.play("""
        Open the operator's test page in the same browser. Press each of its three buttons and watch
        the browser's developer tools console and network tabs.
    """)
    tester.play("""
        With `curl` and no cookie or token, try to change a hook (a PUT to a hook name under
        /api/hooks). Then stop the gateway, start it with `kirocrew gateway --slack-only` and send a
        POST to /api/spawn with no token.
    """)
    tester.play("""
        With `curl`, send a request whose bearer token contains non-ASCII letters (for example
        `tökén`), and one whose proxy signature header holds non-ASCII text. Read the status codes.
    """)
    tester.play("""
        With `curl` and the cookie, send a POST whose body is valid JSON but whose content type is
        `text/plain`; one with a `timeout_secs` of `1e999`; and one with a gzip-compressed body that
        expands to about 200 MB. Then reload the dashboard.
    """)
    tester.play("""
        Make the dashboard reachable under a name that is not in its list of allowed origins (for
        example an SSH tunnel plus a hosts-file alias such as http://crew.test:5476) and open it
        once. Then read the gateway log.
    """)
    tester.play("""
        Open the test app. Open its page with `?token=` followed by the dashboard token in the
        address, and read what the app's backend shows that it received.
    """)

    tester.check("""
        The request with the normal host gets the page. The request with a wrong Host header is
        rejected, with the cookie valid.
    """)
    tester.check("""
        From the other local port the state-changing request is refused unless that port is on the
        allowed list; the terminal connection from the foreign page is rejected; and the page cannot
        read any dashboard response.
    """)
    tester.check("""
        Both anonymous writes get a 403 "forbidden" and change nothing, including in --slack-only
        mode.
    """)
    tester.check("""
        Non-ASCII tokens or signatures give a 401 or 403, never a 500, and no stack trace is shown.
    """)
    tester.check("""
        The `text/plain` body is refused with a 415, the huge `timeout_secs` with a 400, and the
        compressed body is refused or limited. After all three the dashboard still loads and chats
        still work.
    """)
    tester.check("""
        The page opens, and the gateway log has a WARNING line that names the unlisted origin, so
        the owner can notice it.
    """)
    tester.check("""
        The app's backend never receives a `token` parameter: the page works with the token removed
        from the address.
    """)

    tester.look_for("Any 500 response or traceback from a malformed request.")
    tester.look_for("Whether the gateway's memory or CPU rises sharply after the compressed body.")
    tester.look_for("Whether the test page can read the dashboard's reply in its console.")
