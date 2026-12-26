"""Story desktop-links-and-shortcuts, for an AI tester. It has no gate, so it only reports. ../../README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic


@agentic.story(
    priority="P1",
    sign_in="builder_id",
    operator_steps=["Answer any OS prompt about opening another app or allowing a hotkey."],
    known_issues="""
        #2801 #7180 #9007 #9120 #12946 #15106 #15179 #16748 #17013 #17428 #18916 #19600 #21878
        #22616 #23197 #23868 #23999 #26950 #30451
    """,
)
@agentic.machines("macos-arm64", "windows-11", "ubuntu-24.04-desktop")
@agentic.budget(minutes=30)
@agentic.variant(
    "open-in-terminal-remote",
    change="""
        The chat belongs to a remote crew shown in the app. "Open in terminal" is refused for its
        files with a message that the file is on another machine.
    """,
    machines=["laptop-macos", "remote-linux-ssh"],
    known_issues="#19600",
    also={"placement": "desktop-client"},
)
def test_desktop_links_and_shortcuts(tester):
    """Links, right-click, hotkeys and open-in buttons in the desktop app

    As someone who works in the desktop app with other apps around it, I want its links, right-click
    menus, hotkeys, export and open-in buttons to do what they say, so that moving things between
    Kiro Crew and the rest of my computer takes one click and never exposes my sign-in.
    """
    tester.play("""
        Note the slot number of an existing chat (shown in its URL as sid). In a terminal run
        `kirocrew open` with that number. Then paste a `kirocrew://chat?sid=` link with the same
        number into a notes app and click it.
    """)
    tester.play("""
        Press Cmd+Shift+K (Ctrl+Shift+K on Windows and Linux) on a fresh install. Then turn on the
        summon hotkey in Settings, hide the app window, and press it again.
    """)
    tester.play("""
        Ask "Show me a picture of a cat." Open the image in the image viewer and use Copy link, then
        Copy, pasting each into another app.
    """)
    tester.play("Open Overview → Portability and press Download Export.")
    tester.play("""
        Right-click a plain-text URL you selected in a reply, then an image, then a link in the
        chat.
    """)
    tester.play("""
        Open the app's built-in terminal, run `echo https://example.com` and click the URL. Pop a
        chat out into its own window and click an outside link there.
    """)
    tester.play("""
        On a chat file use "Open in terminal" with a terminal app on the allowed list in Settings,
        then again after clearing that list.
    """)
    tester.play('Ask the agent to write notes.txt, then use "Open in editor" on the file.')
    tester.play("""
        Ask "Make a small web page that says hello and show it in the preview." Click inside the
        page in the side panel's Preview tab, close the Preview tab, and type.
    """)
    tester.play("Click a link in a reply that points to another website.")
    tester.play("""
        Open the desktop app's live log while the dashboard is open, and search it for the
        dashboard's sign-in token (the long value in the dashboard link).
    """)

    tester.check("Both the command and the link open that same chat.")
    tester.check("""
        The summon hotkey is off by default and the key does nothing until it is turned on; then it
        shows and focuses the hidden window.
    """)
    tester.check("Copy link and Copy fill the clipboard with the link and the image.")
    tester.check("A .zip export is saved to the Downloads folder.")
    tester.check("""
        Right-click offers "Open Link" for the selected URL, Copy Image for the image and Copy link
        for the chat link.
    """)
    tester.check("Both URLs open in the default browser, not inside the app.")
    tester.check("""
        "Open in terminal" opens the allowed app; with the list empty it is refused with a message
        saying why.
    """)
    tester.check("The OS default app for .txt opens the file.")
    tester.check("""
        After closing the Preview tab the keys go to the dashboard, not the closed page.
    """)
    tester.check("""
        The outside website opens in the default browser; the app window itself never navigates away
        from the dashboard.
    """)
    tester.check("The dashboard token never appears in the live log.")

    tester.look_for("Whether a right-click menu offers anything that does nothing.")
