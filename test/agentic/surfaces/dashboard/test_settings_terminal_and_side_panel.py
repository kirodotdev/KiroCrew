"""Story settings-terminal-and-side-panel, for an AI tester. It has no gate, so it only reports. ../../README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic

from ...presets import linux_mac_and_windows


@agentic.story(
    priority="P1",
    sign_in="builder_id",
    operator_steps=[
        "Prepare a project X that is a git repository, and a second project that is not one.",
        "Install a Japanese or Chinese input method for the IME step.",
    ],
    known_issues="""
        #17587 #2790 #2859 #4724 #3886 #10708 #9795 #7203 #10536 #12726 #14509 #11791 #2639 #4415
        #16773 #3634 #20677 #10201 #25778 #17722 #3403
    """,
)
@linux_mac_and_windows
@agentic.budget(minutes=40)
@agentic.variant(
    "windows-cmd-launch",
    change=r"""
        Start Kiro Crew from a Command Prompt window, then open the dashboard terminal. It should
        open in the user's home folder and not in C:\.
    """,
    machines=["windows-11"],
)
@agentic.variant(
    "linux-path-chip",
    change="""
        In the desktop app on Linux, open the menu on a path chip in a chat. It should offer Show in
        file manager, and only on a machine that has a desktop launcher. Pick it and the file
        manager should open at that folder.
    """,
    machines=["ubuntu-24.04-desktop"],
    also={"placement": "desktop-client"},
)
def test_settings_terminal_and_side_panel(tester):
    """Work with the built-in terminal and the side panel

    As someone who runs commands next to my chat, I want the terminal and the side panel to open
    where I put them, start in the right folder and keep my commands, so that I do not need a
    separate terminal window.
    """
    tester.play("Press Ctrl and the backtick key, then Ctrl and Shift and the backtick key.")
    tester.play("""
        Dock the terminal on the right. In the terminal settings enter a custom shell, then an
        invalid shell name. Open a session in project X and start a new terminal. In a chat, press
        Run in terminal on a code block, and do the same from an app page.
    """)
    tester.play("""
        In the terminal, type `ls` and press Enter while the completion popup is open. Switch on the
        IME and press Tab. Select some output and press Ctrl and Shift and C. Rename a tab, then
        type exit. Close a tab whose process has already ended.
    """)
    tester.play("Open the side panel, dock it at the bottom, then dock it on the right.")
    tester.play("Start a new chat in the git project X, on the laptop and then on a phone.")
    tester.play("""
        Open the terminal at the bottom in one browser tab, then switch to a second browser tab on
        the same dashboard. Dock the terminal at the bottom.
    """)
    tester.play("""
        Open Settings → Shortcuts and bind the shortcut for toggling the side-panel terminal, which
        is unbound by default. Press it.
    """)

    tester.check("""
        Ctrl and the backtick toggles the terminal, and the second chord opens a new terminal.
    """)
    tester.check("""
        The invalid shell shows a fallback notice and a working shell opens. The terminal starts in
        project X. The Run in terminal command is not lost, and it is still there after you navigate
        away and back.
    """)
    tester.check("""
        The command runs and no completion text is inserted, selected text is copied, the new tab
        name stays, the tab closes after exit, and closing the ended tab shows no error toast.
    """)
    tester.check("""
        At the bottom the side panel spans the full width and can be resized. After the flip to the
        right it uses the full height, and the dock icon matches where it is.
    """)
    tester.check("""
        The side panel stays closed in a new chat in a git project, on the laptop and on the phone.
    """)
    tester.check("""
        The second browser tab shows the terminal closed and the terminal capsule is hidden.
    """)
    tester.check("The side-panel terminal opens and closes with the new shortcut.")

    tester.look_for("A command typed in Run in terminal that never reaches the shell.")
    tester.look_for("A terminal that opens in the wrong folder.")
    tester.look_for("A panel that keeps its old size after docking elsewhere.")
