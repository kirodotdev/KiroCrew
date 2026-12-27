"""Story install-upgrade-from-previous-stable, for an AI tester. ../../README.md says how to read it."""

from kiroagentic import agentic


@agentic.story(priority="P0", variants_only=True)
@agentic.variant(
    "one-line-install",
    change="""
        The previous stable comes from the one-line install (`--version <previous>`). If it prints a
        NOTE that agents cannot run yet, use the command that the NOTE names. Update with `kirocrew
        update` in a terminal, then run `kirocrew restart`.
    """,
    machines=["ubuntu-24.04-desktop", "macos-arm64"],
)
@agentic.variant(
    "desktop-app",
    change="""
        The previous stable is the desktop app. Update in Settings → About: download the update,
        choose to install it when the app quits, then restart the app from there. The buttons are
        those of the previous version.
    """,
    machines=["macos-arm64", "windows-11"],
)
def test_install_upgrade_from_previous_stable(tester):
    """I come back after a release and update from the previous stable

    As someone who installed the previous stable release and used it, I want to update to the new
    stable the way Kiro Crew offers and find everything where I left it, so that an update never
    costs me my setup, my sign-in or my history.
    """
    tester.play("""
        Install the previous stable release the way the variant names, start it and sign in. Send
        "Remember that my favourite colour is teal." in one chat and "Say hello." in a second one,
        add a daily job, and change the theme.
    """)
    tester.play("""
        Open Settings → About, press "Check for updates" if no update shows yet, and read what it
        says about the new version.
    """)
    tester.play("Update the way the variant names, and read every message.")
    tester.play("""
        When Kiro Crew is back, open both chats, look at the job and the theme, and ask in a new
        chat "What is my favourite colour?"
    """)

    tester.check("Settings → About offers the new version by its number.")
    tester.check("""
        The update needs no new setup, and in the desktop app no terminal. Nothing restarts before
        the user restarts it.
    """)
    tester.check("After the restart Settings → About shows the new version.")
    tester.check("The sign-in, both chats, the job and the theme are as before.")
    tester.check("The answer is teal, and it arrives within 60 s.")
    tester.check("No message after the update shows a traceback.")

    tester.look_for("The time from the start of the update to the answer.")
