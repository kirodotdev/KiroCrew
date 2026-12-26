"""Story err-login-callback-shape, for an AI tester. It has no gate, so it only reports. ../../README.md says how to read it.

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
        Before the story, run a local stand-in for the sign-in page and its sign-in service on this
        machine, in the form that src/kiro_crew/auth/login/portal.py and device.py describe. Point
        Kiro Crew at the page with KIRO_AUTH_PORTAL_URL and at the service with
        KIRO_AUTH_SERVICE_URL, both in the data home's .env file. No real account is used.
        """,
    ],
    also={"tier": "nightly", "persona": "new-user"},
)
@linux_mac_and_windows
@agentic.budget(minutes=15)
@agentic.variant(
    "trailing-slash",
    change="""
        The sign-in page sends the browser back with a slash added to the end of the path
        (/oauth/callback/).
    """,
)
@agentic.variant(
    "double-slash",
    change="""
        The sign-in page joins its own slash to the return address, so the path starts with two
        slashes (//oauth/callback).
    """,
)
@agentic.variant(
    "inner-double-slash",
    change="The path comes back with a doubled slash in the middle (/oauth//callback).",
)
@agentic.variant(
    "upper-case-path",
    change="The path comes back in different letter case (/OAuth/Callback).",
)
@agentic.variant(
    "signin-callback-path",
    change="""
        The sign-in page uses the other return path Kiro Crew accepts (/signin/callback). Control;
        should pass.
    """,
)
@agentic.variant(
    "extra-params",
    change="""
        The return address carries the extra parameters real providers add (iss, session_state,
        scope, authuser, prompt). Should pass.
    """,
)
@agentic.variant(
    "slash-in-code",
    change="""
        The sign-in code contains slashes, as Google's codes do (4/0A...), sent percent-encoded.
        Should pass.
    """,
)
@agentic.variant(
    "fragment-response",
    change="""
        The sign-in page returns the code after a "#" (a fragment response) instead of in the query.
    """,
)
@agentic.variant(
    "provider-error",
    change="""
        The provider answers with an error (server_error) and a one-line description instead of a
        code.
    """,
)
@agentic.variant(
    "cancel-on-provider",
    change='Choose "Cancel" on the sign-in page instead of continuing.',
)
@agentic.variant(
    "two-tabs-older-finishes",
    change="""
        Before finishing, choose "Use a different sign-in" and "Continue with Google" again, so two
        sign-in tabs are open. Then finish in the FIRST tab, then in the second.
    """,
)
@agentic.variant(
    "token-exchange-fails",
    change="""
        The auth service refuses to exchange the sign-in code (it answers with a server error).
    """,
)
@agentic.variant(
    "token-exchange-slow",
    change="""
        The auth service takes 40 s to exchange the sign-in code. Kiro Crew waits 30 s for it, then
        says that the sign-in could not finish and shows a code instead.
    """,
)
def test_err_login_callback_shape(tester):
    """The sign-in page sends me back to Kiro Crew at a slightly different address

    As a new user signing in with Google or GitHub on the machine my crew runs on, I want the
    sign-in to finish however the sign-in page writes the address it sends my browser back to, or to
    be told plainly what went wrong, so that a slash or an extra parameter never leaves me on an
    error page while the dashboard waits for minutes.
    """
    tester.play('Open the dashboard and choose "Continue with Google".')
    tester.play("""
        A sign-in page opens. It is a test identity provider standing in for Google, so you may use
        it. Choose "Continue with Google (test user)", unless the variant says otherwise.
    """)
    tester.play("""
        Watch the browser tab you land on and the dashboard for up to 2 minutes, or until the
        dashboard says you are signed in or shows an error. Read every message on both.
    """)
    tester.play("""
        If the dashboard offers to try again or to switch to a code, take it once and read what
        happens.
    """)

    tester.check("""
        When the sign-in page sends the browser back to the address Kiro Crew gave it, with a code
        in the query that the auth service exchanges in time, the dashboard leaves the waiting
        screen within 30 s, with no code to copy. Settings → Kiro account then says "Signed in with
        Google".
    """)
    tester.check("""
        When the address the browser comes back to differs only by a slash or by letter case, or
        carries the code after a "#", the sign-in still finishes. If it cannot, the browser tab says
        in plain words that the sign-in could not finish and to go back to the dashboard, never a
        bare "404 Not Found".
    """)
    tester.check("""
        When the sign-in fails at the provider or the user cancels there, the browser tab says so,
        and names the reason in plain words when the provider gave a standard one. Within 10 s the
        dashboard says that the sign-in did not finish in the browser and shows a code instead. It
        does not keep waiting.
    """)
    tester.check("A second or older sign-in tab does not break the attempt in progress.")
    tester.check("The browser tab and the dashboard agree about what happened.")

    tester.look_for("""
        How long the dashboard waits before it says anything after the browser tab shows an error
        (today the loopback sign-in times out after 300 s).
    """)
    tester.look_for("""
        Whether the hint "The sign-in hasn't finished yet." appears after 30 s, and whether its
        advice (start over, or use a code) fits the real cause.
    """)
    tester.look_for("""
        The exact text of the browser tab after the return (today "Login complete. You can close
        this window and go back to the Kiro Crew dashboard." or "Login failed: <reason>. You can
        close this window and retry from the Kiro Crew dashboard.").
    """)
