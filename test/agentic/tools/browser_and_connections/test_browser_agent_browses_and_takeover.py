"""Story browser-agent-browses-and-takeover, for an AI tester. It has no gate, so it only reports. ../../README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic

from ...presets import linux_mac_and_windows


@agentic.story(
    priority="P0",
    sign_in="builder_id",
    operator_steps=[
        """
        Serve a small local test site on this machine with a page that is very tall (about 20,000
        px), a page with a cross-origin iframe, a PDF opened in the browser, and a sign-in page with
        a username and a password field.
        """,
        """
        Provide a public address that redirects to a local or private address (for example to
        http://127.0.0.1:3000/).
        """,
        """
        Serve a small dev-server page the agent can change (a button and a heading) for the
        change-and-verify check.
        """,
        "The crew needs a working real model backend for this whole story.",
    ],
    known_issues="#1318 #1444 #3751 #26950 #3233 #680 #685 #1502 #19313 #23668",
)
@linux_mac_and_windows
@agentic.budget(minutes=50)
@agentic.variant(
    "own-chrome-allow",
    change="""
        In the desktop app, set the browser to your own Chrome (version 144 or later) and start the
        first browse. The card must say to click Allow in Chrome and wait with no timeout. After the
        user clicks Allow in Chrome, the page streams in the card. On this host a sign-in page that
        the agent could not pass is opened in the user's own Chrome.
    """,
    machines=["macos-arm64", "windows-11"],
)
def test_browser_agent_browses_and_takeover(tester):
    """My agent browses the web in a live card and I take over when it needs me

    As someone who asks my agent to look at web pages, I want to watch it work in a live card in the
    chat and take over with one click when it needs me, so that I can see what it does, sign in
    myself and trust that it never types my password.
    """
    tester.play("""
        Start a fresh chat. Send "Open https://example.com and tell me what the page says." Watch
        the chat while the agent works.
    """)
    tester.play("""
        In the same chat, ask the agent to scroll the page and to open a link. While it works, click
        inside the live card to take over, click something and type in a field. While you still hold
        the card, ask the agent to scroll again. Then press Esc.
    """)
    tester.play("""
        Start a fresh chat and ask the agent to open any page. Open the chat's tool list (or ask the
        agent to list the tools it used) and look at what it used to browse.
    """)
    tester.play("""
        Ask the agent to change the heading on the dev-server page and to check that the change
        shows. Watch the live card and the chat while it works.
    """)
    tester.play("Ask the agent to take a screenshot of the very tall page.")
    tester.play("""
        Ask the agent for a screenshot of a normal page and to show it in the chat. Open the
        browser-snapshots folder in the crew's data home and look at the file.
    """)
    tester.play("""
        Ask the agent for a screenshot of the page with the cross-origin iframe, and then for one of
        the PDF opened in the browser.
    """)
    tester.play("Ask the agent to open the public address that redirects to a local address.")
    tester.play("""
        Ask the agent to sign in on the test sign-in page with the user name test-user. Watch the
        chat. When the agent asks you to take over, click the live card, type the password yourself,
        and press Esc.
    """)
    tester.play("After the browsing turn finishes, play the turn back on its card.")

    tester.check("""
        A live card appears in the transcript under the turn's browser row and shows the page. One
        click on it takes over, so the user can click and type in the page.
    """)
    tester.check("""
        The user's clicks and typing go to the page. Esc hands the card back. While the user holds
        it, the agent's next action waits, and it runs after the hand-back.
    """)
    tester.check("""
        The agent has one browser tool with operations such as navigate, snapshot, click, type and
        screenshot. It does not use playwright-cli through a shell command.
    """)
    tester.check("""
        The agent's page shows in the chat's live card while it works, and its screenshots appear in
        the chat.
    """)
    tester.check("""
        The screenshot is scaled down and the session keeps working, with no error and no stuck
        turn.
    """)
    tester.check("""
        A PNG file is saved under browser-snapshots in the data home and can be shown inline in the
        chat. Old shots are pruned once they are older than a day or beyond the newest 200.
    """)
    tester.check("Both screenshots are refused with the reason unreadable_frame_on_page.")
    tester.check("The open is refused as redirect_refused and the tab is moved to about:blank.")
    tester.check("""
        The agent's type action into the password field is refused. It asks the user, with a sign-in
        sheet, to take over. Password boxes are masked in the card, nothing typed into them reaches
        the transcript, and the agent never types the password itself.
    """)
    tester.check("""
        The playback shows the frames and the agent's clicks and typing, and password fields stay
        masked.
    """)

    tester.look_for("""
        A password that shows up in the card, in the transcript, in a playback frame or in a saved
        screenshot.
    """)
    tester.look_for("A live card that shows a different chat's tab.")
    tester.look_for("A takeover that leaves the agent waiting after Esc was pressed.")
