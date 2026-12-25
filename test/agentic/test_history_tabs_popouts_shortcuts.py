"""Story history-tabs-popouts-shortcuts, for an AI tester. It has no gate, so it only reports. README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic

from .presets import linux_mac_and_windows


@agentic.story(
    priority="P1",
    sign_in="builder_id",
    known_issues="""
        #8504 #11870 #6737 #9975 #21959 #21971 #18545 #10627 #16999 #25049 #21063 #25680 #23410
        #14834 #15112 #30177 #28600 #29527
    """,
)
@linux_mac_and_windows
@agentic.budget(minutes=45)
@agentic.variant(
    "windows-middle-click",
    change="""
        On Windows middle-click chat tabs and the New button. Middle-click on a tab must close it,
        and middle-click on New must open a background tab.
    """,
    machines=["windows-11"],
)
def test_history_tabs_popouts_shortcuts(tester):
    """Open, reorder, pop out and reopen chat tabs with mouse and keyboard

    As a daily user with many chats open, I want tabs, popouts and shortcuts to open, close and
    bring back chats exactly where I expect, so that I never lose my place.
    """
    tester.play("""
        Open a link of the form /?sid=<a real session key> with the browser network throttled to a
        slow connection. Then open /sessions.
    """)
    tester.play("""
        Start a new chat and, before sending anything, switch the model from the model picker.
    """)
    tester.play("Turn on Split View. While it is on, click New, and then fork a chat.")
    tester.play("""
        Cmd/Ctrl+Shift+click the New button. Then Cmd/Ctrl+click it, and then middle-click it.
    """)
    tester.play("Right-click a chat tab. Then right-click a side-panel tab and a terminal tab.")
    tester.play("""
        Drag a chat tab to a new position. On Windows middle-click a tab. Roll the mouse wheel over
        the tab strip when many tabs are open.
    """)
    tester.play("Pop a chat out to its own window. In the main window close that same chat.")
    tester.play("""
        Open the same crew in two browser tabs with the same chat open. Close the chat tab in both.
        Then close the active chat and press the browser Back button.
    """)
    tester.play("Close two chats one after the other, then press Cmd/Ctrl+Shift+T twice.")
    tester.play("""
        Press mod+O (Cmd+O or Ctrl+O) in a chat. Press it again after the chat is popped out.
    """)
    tester.play("""
        In the desktop app close a chat with its X and with Cmd/Ctrl+W. Delete a folder, delete a
        chat in history and, only in a crew made for this story, use Delete all.
    """)

    tester.check("""
        The linked chat opens and is never reported missing on the slow connection. /sessions lists
        the chats and opens none by itself.
    """)
    tester.check('The model switches and no "A turn is running" error (409) appears.')
    tester.check("Split View ends and the new chat or the fork shows full width.")
    tester.check("""
        Cmd/Ctrl+Shift+click opens the new chat in an active tab. Cmd/Ctrl+click and middle-click
        open it in a background tab and stay on the current chat.
    """)
    tester.check("""
        A chat tab has no custom menu. A side-panel tab and a terminal tab offer Close, Close
        others, Close to the right and Close all.
    """)
    tester.check("""
        The dragged tab reorders. Middle-click closes the tab. The wheel scrolls the strip sideways.
    """)
    tester.check("The popout shows a notice with Close window and Start a new chat here.")
    tester.check("""
        The second close gives no error. After closing the active chat, Back does not land on the
        closed chat.
    """)
    tester.check("Both chats reopen, newest first, with their transcripts intact.")
    tester.check("""
        The chat pops out on the first press. The second press focuses the existing popout window.
    """)
    tester.check("""
        Each action asks for confirmation inside the app with no native dialog box, and the window
        still accepts typing afterwards.
    """)

    tester.look_for("A tab that opens blank for a second and then fills in.")
    tester.look_for("""
        Shortcuts that work in the browser but are claimed by the OS in the desktop app.
    """)
