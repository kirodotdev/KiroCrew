"""Story install-desktop-macos, for an AI tester. It has no gate, so it only reports. ../../README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic


@agentic.story(
    priority="P0",
    sign_in="google",
    preconditions={"machine": "clean"},
    operator_steps=[
        "Complete the Google sign-in with the test account when the browser opens it.",
        """
        Click through any macOS security prompt the agent cannot reach (Gatekeeper, Keychain,
        notifications).
        """,
    ],
    also={"tier": "rc", "persona": "new-user"},
)
@agentic.machines("macos-arm64", "macos-x64")
@agentic.budget(minutes=25)
@agentic.variant("builder-id", change="Sign in with AWS Builder ID instead of Google.")
@agentic.variant(
    "run-from-dmg",
    change="Open the app straight from the mounted disk image without dragging it.",
)
@agentic.variant(
    "project-in-documents",
    change="""
        At first run, pick a project folder under ~/Documents. Then ask "List the files in my
        project folder." macOS must show its own permission prompt for Kiro Crew, or the app must
        say how to grant access; file actions must never just fail with "Operation not permitted".
    """,
    machines=["macos-arm64"],
    known_issues="#7252",
)
@agentic.variant(
    "homebrew-tools",
    change="""
        Before the story, install git with Homebrew and the AWS CLI with AWS's own installer, so
        they live in Homebrew's folder and /usr/local/bin and work in Terminal. Open the app from
        the Dock or Applications, never from Terminal. After the first reply, ask "Which versions of
        git and the AWS CLI do I have?" The agent's commands must find both tools, as Terminal does,
        and never answer that they are not installed.
    """,
)
@agentic.variant(
    "dock-name-and-folder-dialog",
    change="""
        Install from the DMG on both Apple Silicon and Intel. The app is signed and notarized, the
        name under its Dock icon reads "Kiro Crew", and the first run shows no macOS prompt asking
        for Desktop, Documents or Downloads access on its own. Then open the project picker (Select
        project): it opens macOS's own folder dialog.
    """,
    known_issues="#152 #586 #622 #19638",
    also={"tier": "manual"},
)
def test_install_desktop_macos(tester):
    """macOS desktop app from the DMG, first reply

    As a Mac user who does not live in a terminal, I want to download the app, drag it to
    Applications, open it and talk to my agent, so that I never have to type a command.
    """
    tester.play("From the README, download the Stable macOS .dmg.")
    tester.play("""
        Open the .dmg, drag Kiro Crew to Applications, eject the disk image, and open the app from
        Applications (not from the disk image).
    """)
    tester.play("""
        Accept or answer any macOS prompt the way a careful user would (allow if it is from Kiro
        Crew; note what it asked).
    """)
    tester.play("Wait for the first window. Go through the setup screens, choosing defaults.")
    tester.play("""
        When asked to sign in, choose "Continue with Google" and hand the browser step to the
        operator.
    """)
    tester.play('Back in the app, send "Say hello and tell me one thing you can do for me."')
    tester.play("""
        Quit the app completely and open it again. Check you are still signed in and your chat is
        there.
    """)

    tester.check("""
        The app opens without a "damaged" or "unidentified developer" block on a Stable build.
    """)
    tester.check("No step asks the user to open Terminal or run a command.")
    tester.check("""
        The first window appears within 20 s and shows progress while anything downloads.
    """)
    tester.check("""
        Sign-in opens the system browser, returns to the app by itself, and the app shows who is
        signed in.
    """)
    tester.check("The first reply arrives within 60 s, on the first try.")
    tester.check("After quit and reopen, the user is still signed in and sees the earlier chat.")

    tester.look_for("""
        Any prompt that asks for a password or Keychain access, and whether the app explained why
        first.
    """)
    tester.look_for("""
        What happens if the user opens the app from the mounted DMG instead (updates are disabled
        there; is that said?).
    """)
