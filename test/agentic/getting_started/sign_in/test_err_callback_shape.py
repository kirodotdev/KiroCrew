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
        machine, built from the public OAuth specs, and point Kiro Crew at it. No real account is
        used.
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
        Choose "Continue with Google" a second time before finishing, so two sign-in tabs are open,
        then finish in the FIRST tab, then in the second.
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
    change="The auth service takes 40 s to exchange the sign-in code.",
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
        When the sign-in page sends the browser back to the address Kiro Crew gave it, the dashboard
        says who is signed in within 30 s, with no code to copy.
    """)
    tester.check("""
        When the address the browser comes back to differs only by a slash or by letter case, the
        sign-in still finishes. If it cannot, the browser tab says in plain words that the sign-in
        could not finish and to go back to the dashboard, never a bare "404 Not Found".
    """)
    tester.check("""
        When the sign-in fails at the provider or the user cancels there, the dashboard says so
        within 10 s, names the reason when the provider gave one, and offers to try again. It does
        not keep waiting.
    """)
    tester.check("A second or older sign-in tab does not break the attempt in progress.")
    tester.check("The browser tab and the dashboard agree about what happened.")

    tester.look_for("""
        How long the dashboard waits before it says anything after the browser tab shows an error
        (today the loopback sign-in times out after 300 s).
    """)
    tester.look_for("""
        Whether the "Taking a while?" hint appears and whether its advice (switch to a code) fits
        the real cause.
    """)
    tester.look_for("""
        The exact text of the browser tab after the return (today "Login complete. You can close
        this window." or "Login failed. You can close this window and retry from the dashboard.").
    """)
