"""Story chat-composer-keys, for an AI tester. It has no gate, so it only reports. README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic

from .presets import linux


@agentic.story(
    priority="P1",
    sign_in="idc",
    operator_steps=[
        """
        Before the story, leave a small text file named notes.txt on the tester's machine for the
        attach step, and a text file of 60 lines ("line 1" to "line 60") that the tester can copy
        from.
        """,
        """
        Open a project folder named keys-demo for the chat, so that `! pwd` has a known directory to
        print.
        """,
        "For the macOS variant, run the story's variant on the Mac host with a built-in keyboard.",
    ],
    known_issues="""
        #14773 #20079 #25918 #22587 #11824 #19139 #14754 #18208 #14761 #14008 #14016 #16004 #9005
        #14749 #17598 #15911 #10782 #12094 #4119 #4160 #2734 #11023
    """,
)
@linux
@agentic.budget(minutes=45)
@agentic.variant(
    "mac-line-edges",
    change="""
        On macOS, type two lines in the composer ("first line", a soft line break with Shift+Enter,
        "second line"). Press Home, End and Shift+Home on each line, then press Option+3. Home and
        End must go to the edge of the visual line the caret is on, Shift+Home must select to that
        same edge, and Option+3 must type the character the Mac keyboard layout gives for it, not
        trigger a shortcut.
    """,
    machines=["macos-arm64"],
    known_issues="#14749 #17598",
)
def test_chat_composer_keys(tester):
    """Typing in the chat composer: keyboard shortcuts, history, lists, undo and kept drafts

    As someone who lives on the keyboard, I want the chat composer to undo, recall my earlier
    messages, continue my lists and keep my draft however I move around, so that I never lose text I
    typed and never have to reach for the mouse.
    """
    tester.play("""
        Open the dashboard and click New chat. As soon as the new chat opens, without waiting for
        anything to finish loading, type "draft typed too early" in the composer. Wait 5 seconds and
        read the composer.
    """)
    tester.play("""
        Click in the composer, type "abc", select all and delete it, then press Ctrl+Z (Cmd+Z on
        macOS). Next click + and attach notes.txt, click the x on its file chip to remove it, click
        in the composer and press Ctrl+Z again.
    """)
    tester.play("""
        Send "first test message", wait for the reply, then send "second test message" and wait for
        the reply. With the composer empty press Up twice, then Down three times. Next type a draft
        of 12 lines ("line 1" to "line 12"), put the caret on the last line and hold Up for 2
        seconds. Last, clear the composer, open the side chat panel, type "side test" and press
        Ctrl+Shift+Enter (Cmd+Shift+Enter on macOS).
    """)
    tester.play("""
        Close the side chat panel, click in the empty main composer and press Ctrl+Up (Cmd+Up on
        macOS).
    """)
    tester.play("""
        Press Escape to leave the edit, then send "third", "fourth" and "fifth" so the chat holds at
        least five of your prompts. Press Alt+Up repeatedly until you reach the first prompt, then
        Alt+Down repeatedly back to the last one.
    """)
    tester.play("""
        In the composer type "- a" and press Enter, then press Backspace once on the empty "- ".
        Type "1. a" and press Enter. On that new numbered line press Tab, then Shift+Tab. On a new
        plain line type "plain" and press Tab.
    """)
    tester.play("""
        Clear the composer, type "- a" and press Shift+Enter. Read the second line and do not send.
    """)
    tester.play("""
        Clear the composer, type "! pwd" (with a space after the exclamation mark) and press Enter.
        Then type "!pwd" (no space) and press Enter.
    """)
    tester.play("""
        Type "draft that must survive" in the composer. Open the memory mode control and switch it
        to a different mode. Then open the + menu, choose the option that collapses the composer,
        and open the composer again with the same menu.
    """)
    tester.play("""
        Press Ctrl+F (Cmd+F on macOS) in the chat and search for a word that appears in at least two
        replies. Read how the matches are marked and scroll through two of them. Then press Escape
        and type "after find" without clicking anything.
    """)
    tester.play("""
        Open Settings and turn Spell Check off. Turn on the setting that pastes long text as plain
        text. Back in the chat type the misspelled words "teh recieve", then paste the 60-line text
        file.
    """)
    tester.play("""
        In Settings set the interface language to German. In the chat, click in the transcript (not
        the composer) and use the German-labelled shortcut for focusing the composer. Then open a
        split view with two chats and use the split view shortcut while the right pane is the one
        you last clicked.
    """)

    tester.check("""
        The text typed right after New chat is still in the composer 5 seconds later, and it is not
        wiped when the chat finishes loading.
    """)
    tester.check("""
        Ctrl+Z brings back "abc" after it was cleared, and after the file chip was removed Ctrl+Z
        brings the chip back with the text that was there.
    """)
    tester.check("""
        Up shows "second test message" and then "first test message" with the caret at the end, and
        Down past the newest message brings back the empty composer. Holding Up in the 12-line draft
        moves the caret and does not replace the draft. Ctrl+Shift+Enter in the side panel sends
        nothing.
    """)
    tester.check("Ctrl+Up on an empty composer opens an edit of the last message you sent.")
    tester.check("""
        Alt+Up jumps to the previous prompt and Alt+Down to the next one, each time scrolling that
        prompt into view.
    """)
    tester.check("""
        After Enter on "- a" the next line starts with "- ", and after "1. a" it starts with "2. ".
        One Backspace on an empty "- " removes the marker. Tab indents and Shift+Tab outdents a list
        line, and Tab on a plain line moves focus out of the composer.
    """)
    tester.check('Shift+Enter after "- a" starts the next line with "- " and sends nothing.')
    tester.check("""
        "! pwd" prints the project folder (keys-demo) in the CLI panel and starts no agent turn, and
        "!pwd" without the space is sent to the agent as an ordinary chat message.
    """)
    tester.check("""
        The draft "draft that must survive" is still in the composer after the memory mode switch
        and again after the composer is collapsed and opened.
    """)
    tester.check("""
        Find highlights every match without breaking the layout of the messages (no duplicated or
        missing text, formatting intact).
    """)
    tester.check('After Escape closes the find bar, "after find" appears in the composer.')
    tester.check("""
        No red squiggles appear under "teh recieve", and the 60-line paste appears inline as text
        with no paste chip.
    """)
    tester.check("""
        The focus shortcut puts the caret in the composer of the active pane, and the split view
        shortcut acts on the pane you last clicked, not on the other one.
    """)

    tester.look_for("Caret position after each history recall, list continuation and undo.")
    tester.look_for("Any key that does nothing in one language but works in another.")
    tester.look_for("Text that vanishes from the composer without you sending or deleting it.")
