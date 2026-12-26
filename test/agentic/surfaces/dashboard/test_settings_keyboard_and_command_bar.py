"""Story settings-keyboard-and-command-bar, for an AI tester. It has no gate, so it only reports. ../../README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic


@agentic.story(
    priority="P0",
    sign_in="builder_id",
    operator_steps=[
        """
        Install a Japanese or Chinese input method on the test machine and switch it on when the IME
        step starts.
        """,
    ],
    known_issues="""
        #5338 #5393 #5482 #5505 #5409 #1521 #415 #14363 #12748 #16326 #22798 #22777 #24972 #15339
        #15785 #6832 #8496 #9550 #812 #783 #11738 #1065 #4490 #5685 #21832
    """,
)
@agentic.machines("ubuntu-24.04-desktop", "windows-11", "macos-arm64")
@agentic.budget(minutes=45)
@agentic.variant(
    "macos-keys",
    change="""
        On a Mac, open the Shortcuts list and search for "copy". Then record Ctrl and K as a
        shortcut. Read the rows that use Alt and an arrow key. Finally press Ctrl and F in the chat
        composer. The search should filter the list, the recorded key should be saved as Control and
        not Command, the Alt and arrow rows should say "(outside text fields)", and Ctrl and F
        should move the cursor forward one character without opening find.
    """,
    machines=["macos-arm64"],
)
@agentic.variant(
    "windows-ime",
    change="""
        Repeat the IME step with the Microsoft Japanese IME and then with Chinese Pinyin. Enter on a
        candidate must never send the message in the composer, and Alt and comma must still type a
        comma.
    """,
    machines=["windows-11"],
)
@agentic.variant(
    "shortcuts-off-with-ime",
    change="""
        Turn shortcuts off and repeat the IME step. Typing and candidate choice must work the same,
        and no shortcut must fire.
    """,
)
def test_settings_keyboard_and_command_bar(tester):
    """Drive the dashboard from the keyboard, the command bar and an IME

    As someone who types in Japanese or Chinese and prefers the keyboard to the mouse, I want
    shortcuts, the command bar and text entry to behave the same everywhere, so that a key press
    never sends, picks or closes something I did not mean.
    """
    tester.play("""
        Press Cmd/Ctrl and K. Press Escape. Open the Shortcuts list, from Settings or the command
        bar, and turn "Enable shortcuts" off. Press Cmd/Ctrl and K again, then press Shift twice
        quickly. Turn shortcuts back on.
    """)
    tester.play("""
        Open the command bar with Cmd/Ctrl and K, type `dev fle`, use the arrow keys to move to the
        Dev Fleet row, press Cmd/Ctrl and C, then press Escape.
    """)
    tester.play("""
        Open the command bar and type at once, before the list has finished loading, then press
        Enter. Open it again and type while the mouse rests over the list.
    """)
    tester.play("""
        Delete a folder from the session list. Open the command bar and look under Folders. Then
        open a session from the command bar and start typing straight away.
    """)
    tester.play("""
        Open any dialog, such as a delete confirmation. While it is open, press Cmd/Ctrl and K, and
        Cmd/Ctrl and B.
    """)
    tester.play("""
        Turn the IME on. In the chat composer, type a word and press Enter to pick a candidate, then
        type another and press Escape. Repeat in the filter box of a picker and in a field of a
        dialog form. In the command bar, type with the IME and press Tab.
    """)
    tester.play("""
        Use the Back and Forward buttons in the header and Cmd/Ctrl with Left and Right arrows,
        first with focus outside any text field and then with the caret inside the composer.
    """)
    tester.play("""
        Press Cmd/Ctrl and [ then ], then Cmd and comma on Mac or Alt and comma on Windows with a
        CJK IME active, then Ctrl and G. Type a comma in the composer with the IME on.
    """)
    tester.play("""
        Press Cmd/Ctrl and B and Cmd/Ctrl and the backslash key. Open the Shortcuts list, rebind one
        of them, then update or restart Kiro Crew and reload.
    """)

    tester.check("""
        Cmd/Ctrl and K opens Search Everywhere. With shortcuts turned off nothing opens, and double
        Shift does not open it by default.
    """)
    tester.check("""
        Dev Fleet is the top row for `dev fle`. The copy shortcut copies the link and shows
        "Copied", and Escape closes the bar and returns focus to where it was.
    """)
    tester.check("""
        Keys typed while the list loads are kept and Enter runs the top row. A mouse resting over
        the list does not steal the selection while you type.
    """)
    tester.check("""
        The deleted folder is gone from the Folders list. Text typed after opening a session from
        the bar goes into the composer.
    """)
    tester.check("With a dialog open, no global shortcut does anything.")
    tester.check("""
        Enter on an IME candidate confirms the text and does not send the message, pick a row or
        close the dialog. Escape cancels only the composition, and Tab in the bar does not jump
        focus.
    """)
    tester.check("""
        Outside a text field the buttons and the arrow shortcuts go back and forward. Inside a text
        field the same arrow keys move the caret and the page does not navigate.
    """)
    tester.check("""
        The shortcuts go to the previous and next page, open Settings and open the monitor. The
        comma typed with the IME appears in the composer.
    """)
    tester.check("""
        Cmd/Ctrl and B toggles the session list and the backslash shortcut toggles the side panel. A
        rebound key still works after the update.
    """)

    tester.look_for("Any message sent or row picked by an Enter that was meant for the IME.")
    tester.look_for("Shortcuts that fire behind a dialog.")
    tester.look_for("""
        A shortcut that the Shortcuts list shows differently from what the key really does.
    """)
