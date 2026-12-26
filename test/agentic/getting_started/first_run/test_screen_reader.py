"""Story firstrun-screen-reader, for an AI tester. It has no gate, so it only reports. ../../README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic


@agentic.story(
    priority="P1",
    sign_in="builder_id",
    preconditions={"machine": "crew-installed"},
    operator_steps=[
        """
        Listen to the screen reader for the whole run (on macOS the VoiceOver caption panel shows
        the same text) and confirm or correct what the agent records it announced.
        """,
        """
        Complete the AWS Builder ID sign-in in the browser with the test identity when the agent
        hands it over.
        """,
        "Answer any OS prompt the screen reader cannot reach, and tell the agent what it said.",
    ],
    known_issues="#31839 #32064",
    also={"tier": "rc", "persona": "new-user"},
)
@agentic.machines("windows-11", "macos-arm64")
@agentic.budget(minutes=40)
@agentic.variant(
    "focus-ring-contrast",
    change="""
        Press Tab through the whole chat page and the whole Settings page, and look at where the
        focus ring is drawn. Then pick a menu item with the mouse and look again. A visible focus
        ring, with a contrast of at least 3 to 1, marks each control as Tab reaches it, and no focus
        ring is drawn on a menu item picked with the mouse.
    """,
    known_issues="#4481 #17705 #24532",
    also={"tier": "manual"},
)
def test_firstrun_screen_reader(tester):
    """First run with a screen reader, from opening the app to the first reply

    As someone who uses a screen reader every day, I want to open Kiro Crew for the first time, sign
    in and talk to my agent with Narrator or VoiceOver alone, so that I can set it up without asking
    a sighted person for help.
    """
    tester.play("""
        The Stable desktop app is installed and has never been opened. Turn on the screen reader the
        OS ships, Narrator on Windows (Ctrl+Windows+Enter) or VoiceOver on macOS (Cmd+F5). From here
        on use only the keyboard and what the screen reader says; do not use the mouse.
    """)
    tester.play("""
        Open Kiro Crew by typing its name in the Start menu (Windows) or Spotlight (macOS) and
        pressing Enter.
    """)
    tester.play("""
        Wait for the first window. Record what the screen reader says while it loads and when it is
        ready to use.
    """)
    tester.play("""
        Go through every setup and first-run screen with Tab, Shift+Tab, the arrow keys, Enter,
        Space and Escape, plus the screen reader's own reading keys. On each screen, have it read
        the whole screen once before you act, then choose the defaults.
    """)
    tester.play("""
        When asked to sign in, choose AWS Builder ID and hand the browser step to the operator. Then
        switch back to Kiro Crew (Alt+Tab, or Cmd+Tab on macOS) and find out from the screen reader
        alone whether you are signed in.
    """)
    tester.play("""
        Open Bots in the left rail with the keyboard. When your first mate greets you, answer its
        questions.
    """)
    tester.play("""
        In the chat, send "Say hello and tell me one thing you can do for me." Do not move focus
        while the reply is written. Then read the reply from start to end with the reading keys, and
        move back and forth between your message and the reply.
    """)
    tester.play("Open Settings, then return to the same chat, with the keyboard alone.")

    tester.check("""
        Every control the user reaches is announced with a name that matches its visible label and
        its role (button, link, checkbox, text field, tab), and a switch or checkbox also says
        whether it is on. Nothing is announced only as "button", "group", "image" or a file name.
    """)
    tester.check("""
        Tab order follows the visual order of each screen, reaches every control on it, and never
        lands on something hidden or off screen.
    """)
    tester.check("""
        When a setup screen or dialog opens, focus moves into it and its title is announced. Escape
        closes a dialog and puts focus back where the user was.
    """)
    tester.check("""
        Status changes are announced without the user moving focus - the app loading and then ready,
        waiting for sign-in, signed in, a reply being written, the reply finished, and any error.
    """)
    tester.check("""
        A reply is announced once, as it is written or when it finishes, and is not read again when
        the user scrolls or moves through the chat.
    """)
    tester.check("""
        Each message in the chat can be reached with the screen reader's heading or landmark
        navigation and says who wrote it.
    """)
    tester.check("""
        Every error, warning or next step the user hits is announced when it appears and makes sense
        heard on its own, without the screen (rubric M1 and M2 apply to what is spoken).
    """)
    tester.check("""
        The user gets from opening the app to a useful reply with no sighted help inside Kiro Crew's
        own windows, in under 15 minutes.
    """)

    tester.look_for("""
        Announcements that repeat, pile up or cut each other off while the reply streams.
    """)
    tester.look_for("Decorative icons, emoji or animations that the screen reader reads aloud.")
    tester.look_for("""
        Where focus lands after the sign-in browser closes and the user switches back to the app.
    """)
    tester.look_for("""
        Whether the window's own controls (the tray or menu-bar icon, the app menu) are reachable
        and named.
    """)
    tester.look_for("""
        Any spot where the agent had to read the screen or use the mouse to get on, and why.
    """)
