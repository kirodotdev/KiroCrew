"""Story desktop-app-updates, for an AI tester. It has no gate, so it only reports. ../../README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic


@agentic.story(
    priority="P0",
    sign_in="builder_id",
    operator_steps=[
        """
        Install the previous stable desktop app before the story, so a newer stable exists for it to
        find.
        """,
        """
        Answer any OS prompt the agent cannot reach (a password dialog, SmartScreen, a macOS
        permission) and say what it asked.
        """,
    ],
    known_issues="""
        #224 #241 #754 #1578 #2988 #3380 #3955 #4806 #5674 #5718 #5864 #6011 #6507 #6810 #19913
    """,
    also={"persona": "returning-user"},
)
@agentic.machines("macos-arm64", "windows-11", "ubuntu-24.04-desktop")
@agentic.budget(minutes=60)
@agentic.variant(
    "skip-version",
    change="""
        At the popup choose "Skip version" instead, with "Install app updates automatically" on.
        Quit and reopen the app twice. The skipped version is never offered again, never installed
        on quit, and the app never restarts into it; a newer version than the skipped one is still
        offered.
    """,
    known_issues="#25027",
)
@agentic.variant(
    "macos-double-cmd-q",
    change="""
        On macOS, start the update and, while it is still being prepared, press Cmd+Q twice. The app
        waits for the update to be ready instead of quitting halfway, then reopens on the new
        version.
    """,
    machines=["macos-arm64"],
    known_issues="#25873",
)
@agentic.variant(
    "newer-release-while-staged",
    change="""
        Let an update download and wait as "ready", then keep the app open until a newer release is
        published (for example an RC and its follow-up a day apart). Quit the app. The older, staged
        update is not installed, a notification says a newer one exists, and the app goes on to get
        the newest version.
    """,
    known_issues="#4059 #21979",
)
@agentic.variant(
    "install-fails-then-reload",
    change="""
        Make the install fail the way a real machine can: leave less free disk space than the update
        needs (fill the disk with a large file), then choose to install. When the failure shows,
        reload the window (View → Reload). The failure card is still there after the reload, it says
        why in plain words, the overlay never stays stuck, and the install can be retried after
        freeing space.
    """,
    known_issues="#2988 #3380 #3955",
)
@agentic.variant(
    "desktop-pip-self-update",
    change="""
        In the app's own terminal or by asking the agent, try to update Kiro Crew with pip (`pip
        install -U kirocrew`) as a terminal user might. The app's bundled install refuses this with
        an "externally managed" message that says to use the app's own update instead; nothing is
        changed.
    """,
    known_issues="#8799",
)
@agentic.variant(
    "package-managed-check",
    change="""
        The app came from the .deb, so the system package manager owns it. Press Check for updates
        in Settings → About. The check works and shows a notice that the package manager manages
        this install, with a command the user can copy to update it.
    """,
    machines=["ubuntu-24.04-desktop"],
    known_issues="#5752 #20093",
)
@agentic.variant(
    "macos-update-prunes-files",
    change="""
        Start from a desktop app two or more releases behind, so the update removes files the old
        version had. After the in-place update the app comes back by itself, with no blank window
        and no need to quit and reopen it by hand.
    """,
    machines=["macos-arm64"],
    known_issues="#8833",
)
@agentic.variant(
    "windows-shutdown-pending-update",
    change="""
        On Windows, let an update download and wait as ready, then shut Windows down from the Start
        menu without quitting the app. A notification in the Windows notification centre says to
        quit from the tray icon to install; after the next start the update is still offered.
    """,
    machines=["windows-11"],
    known_issues="#20074",
)
@agentic.variant(
    "macos-large-update",
    change="""
        On macOS take an update whose download is larger than 1 GiB (note the size About shows). It
        downloads and installs without a crash and the app reopens on the new version.
    """,
    machines=["macos-arm64", "macos-x64"],
    known_issues="#21735",
)
@agentic.variant(
    "previous-gateway-left-running",
    change="""
        Before updating, leave a gateway from the previous version running outside the app (start
        `kirocrew gateway` in Terminal from the old version's command, or leave one behind after a
        crash). Update the app. A warning names the previous build's left-over gateway and says how
        to stop it; the new app never silently uses it.
    """,
    machines=["macos-arm64"],
    known_issues="#28936 #29587",
)
@agentic.variant(
    "windows-overlay-and-shortcut",
    change="""
        On Windows take the app's own automatic update. The installing overlay shows, the app
        relaunches on the new version, and the Start Menu shortcut still opens it.
    """,
    machines=["windows-11"],
    known_issues="#6012 #6487 #6648",
)
@agentic.variant(
    "about-restart-and-lane",
    change="""
        In Settings → About press Restart gateway, then change the update lane and back. Both work;
        the button that asks for a second click to confirm stays readable in light and dark themes.
    """,
    known_issues="#2473 #2675",
)
@agentic.variant(
    "nightly-and-stable-side-by-side",
    change="""
        Install the nightly desktop app next to the stable one. Both open and run; the nightly has
        its own logo in the Dock, Start Menu or app menu, and both use the same data home and
        settings (a setting changed in one shows in the other after a restart).
    """,
    known_issues="#193 #215 #8854",
)
@agentic.variant(
    "windows-uninstall-one-channel",
    change="""
        With stable and nightly both installed, uninstall the stable app from Windows Settings →
        Apps. The stable app's update cache is removed, the data folder ~/.kiro/crew is kept, and
        the nightly app's shortcuts and gateway still work.
    """,
    machines=["windows-11"],
    known_issues="#4300 #4896",
)
@agentic.variant(
    "reinstall-keeps-chat-prefs",
    change="""
        Change chat preferences first: sound, UI mode, reading width and the order of the side menu.
        Then uninstall and reinstall the desktop app; also open the dashboard in a browser at a
        second address (127.0.0.1 instead of localhost). The preferences come back each time.
    """,
    known_issues="#8946 #9897",
)
def test_desktop_app_updates(tester):
    """The desktop app finds, offers and installs its own update

    As someone who uses the desktop app every day, I want it to tell me about a new version once,
    let me put it off or skip it, and install it cleanly when I say so, so that updating never
    surprises me, never loses my chats and never leaves me on a half-updated app.
    """
    tester.play("""
        Open the previous stable desktop app, check you are signed in, and send "Say hello." in a
        chat. Leave the app open and in front for at least 30 s after it starts, and watch the
        screen, the Settings item in the side menu and the OS notification area.
    """)
    tester.play("""
        Open Settings → About and read the Updates part: the version, the update channel, the
        platform, and when it last checked and will next check.
    """)
    tester.play("""
        In Settings → About, open the update channel switcher. Read what it says about each channel
        and which channels it offers, then leave the channel as it was.
    """)
    tester.play("""
        When the update popup appears, choose "Remind me tomorrow". Quit the app, open it again, and
        wait 2 minutes. Then click the update pill in the top bar.
    """)
    tester.play("""
        In Settings → About choose to install the update (Restart & Update, or the platform's name
        for it). Click the button a second time at once, as an impatient user would. Watch the
        window until the app is back.
    """)
    tester.play("""
        When the app is back, check the version in Settings → About, open your chat, send "Say hello
        again.", then quit the app and open it from the Start Menu, Dock or app menu shortcut.
    """)

    tester.check("""
        Within about 30 s of starting, the app finds the newer version in the background and shows
        one native notification and a dot on Settings and on About; it does not interrupt the chat.
    """)
    tester.check("""
        About shows the last and next check time, the real channel and platform, and a stable build
        shows a plain version like v0.x.y, never an RC tag.
    """)
    tester.check("""
        The channel switcher can be clicked, explains Stable and Insider in plain words, offers no
        nightly or dev channel, and a stable install is never moved to Insider unless the user picks
        it.
    """)
    tester.check("""
        The update downloads in the background and its popup shows once per version: after "Remind
        me tomorrow" it does not come back on the next start that day, and nothing installs or
        restarts on its own. The top-bar pill opens Settings → About.
    """)
    tester.check("""
        Installing shows an "installing" overlay, the button cannot start a second install, the
        app's own gateway is stopped before any file is replaced, and the app reopens on the new
        version by itself.
    """)
    tester.check("""
        After the update the chat, sign-in and settings are all there, the first reply arrives
        within 60 s, and the OS shortcut opens the new version.
    """)

    tester.look_for("Seconds from pressing install to the first reply on the new version.")
    tester.look_for("Whether the notification and the dot go away once the update is installed.")
    tester.look_for("Whether a running reply is mentioned before the app restarts.")
