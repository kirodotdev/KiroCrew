"""Story browser-computer-use-on-my-desktop, for an AI tester. It has no gate, so it only reports. ../../README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic


@agentic.story(
    priority="P1",
    sign_in="builder_id",
    operator_steps=[
        """
        On the Mac, start from an install of the desktop app that has not been given the
        accessibility permission.
        """,
        "Note the modified time of /Applications before the story (ls -ld /Applications).",
        """
        Have a long text document ready to open in TextEdit, and a Mac with the app placed under a
        parent folder that an admin can write to for the last variant.
        """,
        """
        For the policy variant, provide a local computer_use.json that turns the feature on and a
        managed policy that locks it.
        """,
    ],
    known_issues="#829 #831 #644 #17330 #3498 #1377 #23703 #4530 #4675 #24719 #20367 #12562 #20132",
)
@agentic.machines("macos-arm64", "windows-11", "ubuntu-24.04-desktop")
@agentic.budget(minutes=40)
@agentic.variant(
    "admin-writable-applications-parent",
    change="""
        Put the app bundle under a parent folder that an admin user can write to, and run the
        computer-use install check. The app must refuse with an honest explanation of what is wrong.
        It must not tell the user to move the app under /Applications.
    """,
    machines=["macos-arm64"],
)
@agentic.variant(
    "windows-notepad-and-paint",
    change="""
        On Windows, ask the agent to open Notepad, type a sentence and click in it. Then ask it to
        open Paint and draw a curve. Each action asks for approval and the click, the typing and the
        curve all work.
    """,
    machines=["windows-11"],
)
@agentic.variant(
    "linux-driver-not-available",
    change="""
        On Linux, open Settings → Computer Use. It must show only the reason, that the Linux driver
        is not implemented and the feature works on macOS only, with no status badge and no switch.
        Start a chat and ask the agent for its computer tools. They must be absent, as they are on
        any unsupported system or when the feature's keystone setting is off.
    """,
    machines=["ubuntu-24.04-desktop"],
)
@agentic.variant(
    "locked-by-policy",
    change="""
        On a host with a managed enterprise policy that locks the feature, turn Computer Use on in
        the local computer_use.json. The setting must be ignored, the status must read
        locked_by_policy, and the computer-use tools must stay absent.
    """,
    machines=["macos-arm64"],
)
def test_browser_computer_use_on_my_desktop(tester):
    """Let my agent click and type in desktop apps, with my approval

    As someone who lets my agent use the apps on my own computer, I want every action to ask for my
    approval, the operating system permissions to be explained, and the feature to be clearly off
    when I turn it off or when my organisation locks it, so that I stay in control of what runs on
    my machine.
    """
    tester.play("""
        Open Settings → Computer Use and turn it on. When macOS asks for the accessibility
        permission, deny it. Then click Open System Settings.
    """)
    tester.play("""
        Grant the permission in System Settings and return to the app. Ask the agent to open
        TextEdit, type a short sentence and click the Bold menu. Read each approval request and
        approve it.
    """)
    tester.play("Ask the agent to scroll down in the long TextEdit document.")
    tester.play("""
        Check the modified time of /Applications and look for a leftover probe file in the app's
        folders.
    """)
    tester.play("""
        Turn Computer Use off. Start a new chat and ask the agent which computer tools it has.
    """)

    tester.check("""
        The macOS Privacy pane opens from the packaged app when Open System Settings is clicked.
    """)
    tester.check("""
        Each action asks for approval, and after the approval the click and the typing work.
    """)
    tester.check("""
        The document scrolls, or the agent reports that the scroll failed. It never reports a
        success that did not happen.
    """)
    tester.check("""
        The modified time of /Applications is unchanged and no probe file is left behind.
    """)
    tester.check("""
        No computer-use tools are present. The prompt carries only a short note that Computer Use is
        off in this session.
    """)

    tester.look_for("An approval that is skipped for an action that moves the mouse or types.")
    tester.look_for("A permission prompt that the app does not explain.")
    tester.look_for("A change to /Applications made by the install check.")
