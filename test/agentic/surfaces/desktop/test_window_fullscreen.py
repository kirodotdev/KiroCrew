"""Story desktop-window-fullscreen, for an AI tester. It has no gate, so it only reports. ../../README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic


@agentic.story(
    priority="P1",
    sign_in="builder_id",
    operator_steps=[
        "Allow the macOS screen recording and microphone prompts when the app asks for them.",
        """
        Use a trackpad and a mouse with Back and Forward buttons (for example a Logitech mouse)
        where the step asks for one.
        """,
    ],
    known_issues="""
        #1292 #2758 #3612 #4933 #4936 #5270 #5548 #12126 #15939 #18218 #21930 #22564 #23013 #25439
        #25751 #25755 #26452
    """,
)
@agentic.machines("macos-arm64", "windows-11")
@agentic.budget(minutes=30)
@agentic.variant(
    "swipe-in-remote-pane",
    change="""
        The app also shows a remote crew in a pane. Repeat the two-finger swipes inside the remote
        pane; they open and close its side panel and move its Bots panel the same way.
    """,
    machines=["laptop-macos", "remote-linux-ssh"],
    known_issues="#25439 #25751 #25755 #26452",
    also={"placement": "desktop-client"},
)
def test_desktop_window_fullscreen(tester):
    """I use the desktop window like any other app, full screen included

    As someone who keeps the desktop app open all day, I want its window, full screen, menus, mouse
    buttons and gestures to behave like any other app on my computer, so that I never lose the
    window, click through dead space or end up with a ghost window.
    """
    tester.play("""
        Open the desktop app and a chat. In the View menu turn on Keep on Top, put another app's
        window over it, then turn it off. Then use View → Toggle Focus Mode twice.
    """)
    tester.play("Press Cmd+Shift+N (Ctrl+Shift+N on Windows) to open a new window.")
    tester.play("""
        Make the window full screen (the green button on macOS). Click the crew switcher at the top
        of the header. If the Mac has a notch, look at the top edge of the screen.
    """)
    tester.play("""
        While full screen, close the window with its close button. Click the Dock icon at once. Then
        ask the agent "Which version of git do I have?" (git installed with Homebrew).
    """)
    tester.play("""
        Enter and leave full screen three times, then quit the app while it is full screen. Open it
        again. Take a screen snip and use the microphone button in the composer.
    """)
    tester.play("""
        Start typing a message in a chat and do not send it. Press the mouse's Back button (or swipe
        back). Then quit, open the app again and press Back right after it opens.
    """)
    tester.play("""
        On the chat page swipe left and right with two fingers on the trackpad. Do the same on the
        Bots page.
    """)
    tester.play("""
        In Settings turn on the option that makes the close button quit the app, then close the
        window.
    """)

    tester.check("""
        Keep on Top keeps the window above other windows and its check mark in the View menu always
        matches; Focus Mode turns on and off.
    """)
    tester.check("A second, working window opens.")
    tester.check("""
        In full screen the crew switcher at the top can be clicked, and a notched screen shows no
        empty menu-bar band above the app.
    """)
    tester.check("""
        Closing in full screen hides the app to the tray or Dock without leaving an empty black
        Space; clicking the Dock right after shows the window and it stays shown; the agent finds
        the Homebrew git.
    """)
    tester.check("""
        No ghost or empty windows remain after full screen and quit; the app reopens as a normal
        window; screen snip and microphone work after the permission is granted.
    """)
    tester.check("""
        Back goes to the previous page and asks before throwing away the unsent draft; Back right
        after start never shows the splash screen.
    """)
    tester.check("""
        The swipe opens and closes the side panel on the chat page and moves the Bots panel on the
        Bots page.
    """)
    tester.check("With that option on, the close button quits the app.")

    tester.look_for("Any click that does nothing near the top edge of the window in full screen.")
    tester.look_for("""
        Whether a hidden window is easy to bring back from the tray, Dock and Cmd+Tab.
    """)
