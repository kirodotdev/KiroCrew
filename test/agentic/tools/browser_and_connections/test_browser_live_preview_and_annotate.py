"""Story browser-live-preview-and-annotate, for an AI tester. It has no gate, so it only reports. ../../README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic


@agentic.story(
    priority="P1",
    sign_in="builder_id",
    operator_steps=[
        """
        Run a small dev server on http://localhost:3000 that shows a heading and two buttons, and
        also answers on [::1].
        """,
        """
        Run a second small server on another port that sends the header X-Frame-Options with the
        value DENY.
        """,
        """
        Use the desktop app for the annotate steps. For the https steps, reach the dashboard over an
        https address (a tunnel or the dashboard's own https).
        """,
        "For the last variant, have a second crew gateway running and added as a remote instance.",
    ],
    known_issues="""
        #9810 #546 #619 #718 #939 #1511 #13357 #10023 #2635 #2662 #2080 #2649 #11140 #10681 #26950
        #11990 #9112
    """,
)
@agentic.machines("macos-arm64", "ubuntu-24.04-desktop", "windows-11")
@agentic.budget(minutes=40)
@agentic.variant(
    "remote-instance-snip",
    change="""
        Open a remote instance's pane (a second gateway added as a remote instance) in the desktop
        app and take a snip of the pane. The capture must work and the snip must show the remote
        pane, not the local one.
    """,
)
def test_browser_live_preview_and_annotate(tester):
    """Preview my local app beside the chat and point at parts of it

    As a developer who runs an app on my own machine, I want to preview it next to the chat, point
    at elements with notes, and get a clear card whenever a page cannot be shown, so that I can show
    my agent exactly what I mean and never stare at a blank frame.
    """
    tester.play("""
        Open Live Preview and enter http://localhost:3000. Then ask the agent in chat to browse a
        public web page.
    """)
    tester.play("""
        Wait 30 seconds and look at the preview. Press Reload. Then enter http://[::1]:3000 and
        press Enter.
    """)
    tester.play("""
        Turn on annotate (pick mode). Click two elements in the preview, write a note on each, and
        click Add to chat.
    """)
    tester.play("""
        Turn on pick mode again and press Esc. Then start another pick and abandon it by clicking
        away.
    """)
    tester.play("""
        Expand the preview to full width. Then reopen the side rail and the sessions list.
    """)
    tester.play("""
        Enter the dashboard's own address in the preview. Then, with the dashboard on https, enter
        http://0.0.0.0:3000.
    """)
    tester.play("""
        The operator lists localhost:3000 in dashboard.browser_local_origins. On the https
        dashboard, preview http://localhost:3000. Then preview an unlisted port such as
        http://localhost:3999.
    """)
    tester.play("Preview http://foo.localhost:3000.")
    tester.play("Preview the listed page that sends X-Frame-Options DENY.")

    tester.check("""
        The preview frame shows the dev server and stays on it while the agent browses, because the
        agent's page is in the chat's live card. It stays healthy after 30 seconds, Reload gives a
        fresh page, and [::1] works too.
    """)
    tester.check("""
        The composer holds a draft like 1. [button "..."] (eN, selector) -- note, one line per
        element, with the annotated screenshot attached. Nothing is sent.
    """)
    tester.check("""
        Esc leaves pick mode and keeps the notes already written. An abandoned pick leaves no
        highlight on the page.
    """)
    tester.check("""
        The expand toggle works and the panel shrinks back when the rail and the sessions list are
        reopened.
    """)
    tester.check("""
        The dashboard's own address shows a card that says it cannot be previewed here, with Open in
        browser. http://0.0.0.0 on https shows a card that says it is not a local address, and not a
        mixed-content card.
    """)
    tester.check("""
        The listed page is framed. The unlisted port answers Open this in your Chrome, or ask Kiro.
    """)
    tester.check("""
        foo.localhost is refused. Only the listed 127.0.0.1, localhost and [::1] host and port
        entries preview, and the card names the list rule.
    """)
    tester.check("""
        A standing note above the frame says that some pages refuse to be embedded and may look
        blank, with Open in browser next to it.
    """)

    tester.look_for("A preview that silently changes to the agent's page while it browses.")
    tester.look_for("A blank frame with no card or note to explain it.")
    tester.look_for("A highlight that stays on the page after the pick was abandoned.")
