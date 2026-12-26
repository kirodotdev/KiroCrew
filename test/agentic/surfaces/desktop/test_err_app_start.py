"""Story err-desktop-app-start, for an AI tester. It has no gate, so it only reports. ../../README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic


@agentic.story(
    priority="P1",
    sign_in="builder_id",
    preconditions={"machine": "crew-installed"},
    operator_steps=[
        """
        Answer any OS prompt the agent cannot reach (Gatekeeper, SmartScreen, a password dialog) and
        tell the agent what it said.
        """,
    ],
    variants_only=True,
    also={"tier": "nightly", "persona": "new-user"},
)
@agentic.machines("macos-arm64", "windows-11", "ubuntu-24.04-desktop")
@agentic.budget(minutes=20)
@agentic.variant(
    "port-taken-by-other-app",
    change="""
        Another program (not Kiro Crew) is listening on port 5476 when the app is opened for the
        first time, for example a local web server the user left running. The window must say
        another program holds the port, not that a Kiro Crew is wedged, and offer to run the app's
        own crew on a free port.
    """,
)
@agentic.variant(
    "ssh-tunnel-on-port",
    change="""
        A port forward from this computer's port 5476 to Kiro Crew on another machine is open when
        the app is opened for the first time (the forward the remote guide prints, `ssh -NL
        5476:localhost:5476 <box>`, left running from earlier work). The app must not close the
        tunnel, and must either run its own crew on another port or say plainly that the crew on
        5476 is on another machine and ask before using it.
    """,
)
@agentic.variant(
    "quit-during-first-launch",
    change="""
        Quit the app while its first launch is still preparing, before the setup screens appear (if
        it does not quit, end it from the OS task list the way an impatient user would), then open
        it again at once. The second launch must finish preparing or say what it is waiting for, and
        must never start a half-prepared crew that fails later.
    """,
)
@agentic.variant(
    "after-app-crash",
    change="""
        The app was opened once and reached its setup screens, then it crashed: every one of its
        processes was killed at once, with no chance to clean up, so its lock and its last gateway's
        files are left behind (done before the story, as a stand-in for a crash, a forced shutdown
        or a power cut). Open the app again the normal way. It must open within 30 s, start or adopt
        exactly one crew of its own, and never quit silently, say another Kiro Crew holds the port,
        or ask for a Retry that does nothing.
    """,
    known_issues="#15228 #21677 #34605",
)
@agentic.variant(
    "no-gateway-then-start-fails",
    change="""
        Open the app when no gateway is running: its bundled gateway starts and the dashboard shows.
        Quit, then make the start fail (another program on port 5476, as in port-taken-by-other-app,
        and decline the move to another port). The failure dialog offers Retry, Add or Edit Remote
        Crew, and Start Local Gateway, and Add or Edit Remote Crew opens the remote-crew form.
    """,
    known_issues="#244 #13344 #13366",
    also={"tier": "manual"},
)
@agentic.variant(
    "quick-quit-and-reopen",
    change="""
        After the first good start, quit the app and open it again within a second, five times in a
        row. Each start brings up a fresh gateway and the dashboard, never hangs, and never adopts a
        gateway that is still shutting down.
    """,
    known_issues="#2276 #2917",
    also={"tier": "manual"},
)
@agentic.variant(
    "renderer-killed-then-crash-loop",
    change="""
        With the dashboard open, end the app's renderer process from the OS task list (on macOS
        Activity Monitor's "Kiro Crew Helper (Renderer)"). The dashboard reloads by itself. End it
        again each time it comes back until the app stops retrying: a native dialog then gives the
        reason, the log file path, and Try again and Quit buttons.
    """,
    known_issues="#4849 #19778",
    also={"tier": "manual"},
)
@agentic.variant(
    "crash-report-notice",
    change="""
        End the app's main process from the OS task list while it is running, then open it again. It
        shows a notice that it crashed and how to send or view the crash report.
    """,
    known_issues="#8501",
    also={"tier": "manual"},
)
@agentic.variant(
    "broken-gpu-software-rendering",
    change="""
        Use the app over Remote Desktop, started once with --disable-gpu, and once on a Windows
        virtual desktop whose graphics driver is broken. The window draws normally; where the GPU
        fails, the app relaunches itself with software rendering instead of showing a blank window.
    """,
    machines=["windows-11"],
    known_issues="#6985 #11750",
    also={"tier": "manual"},
)
@agentic.variant(
    "reconnect-splash-full-screen",
    change="""
        Make the window full screen, then restart the gateway from Settings → About so the reconnect
        splash or the token page shows. That page can be closed, and full screen can be left, from
        the keyboard and the window buttons.
    """,
    known_issues="#11859",
    also={"tier": "manual"},
)
@agentic.variant(
    "pale-accent-splash",
    change="""
        Set a very pale accent colour in Settings, restart the gateway so the splash shows, and
        resize the window while it shows. The splash text stays readable and its background images
        scale with the window.
    """,
    known_issues="#348 #846",
    also={"tier": "manual"},
)
def test_err_desktop_app_start(tester):
    """The desktop app opens, but its crew does not start

    As someone who has just installed the desktop app and opened it for the first time, I want a
    window whose crew cannot start to tell me why in plain words and offer the fix as a button, so
    that I get past the first launch without a terminal, a reinstall or a restart of my computer.
    """
    tester.play("""
        The Stable desktop app is installed and has never been opened. Set up the condition the
        variant names before the story starts.
    """)
    tester.play("""
        Open Kiro Crew from the app menu (Applications on macOS, the Start menu on Windows, the
        desktop's app list on Linux), the way a new user would.
    """)
    tester.play("""
        Wait up to 2 minutes for the first window. Read every window, dialog and button it shows,
        and note how long each one took to appear.
    """)
    tester.play("""
        Do what the window says, taking the button it puts first, until you reach the setup screens
        or a chat. Count the attempts. If no button helps, try the most obvious thing a user would
        try next and note it.
    """)
    tester.play("""
        Once the setup screens appear, go through them with the defaults, sign in with AWS Builder
        ID when asked, and send "Say hello."
    """)
    tester.play("""
        Quit the app the normal way, open it again, and check it starts straight to where you left
        off.
    """)

    tester.check("""
        Within 30 s of opening, the user sees the setup screens or a window that says what is wrong;
        never a blank window, a spinner with no words, or nothing at all.
    """)
    tester.check("""
        The message names the real cause in plain words (another program holds the port, an SSH
        tunnel holds it, the first launch never finished preparing), not a generic "can't reach the
        gateway" (rubric M3).
    """)
    tester.check("""
        The fix is a button in the window (Retry, start the app's own crew on another port, finish
        preparing). A terminal command appears only as a second option, never as the only way on
        (rubric M2).
    """)
    tester.check("""
        Following the window's advice reaches the setup screens in at most two attempts, with no
        reinstall, no restart of the computer and no file edited by hand (rubric M6).
    """)
    tester.check("""
        The app never stops or replaces a program it did not start, and never uses another machine's
        crew as if it were this computer's without saying so.
    """)
    tester.check("""
        After quitting and reopening, the app starts without the problem coming back and the user is
        still signed in.
    """)

    tester.look_for("""
        Today a launch where nothing answers ends in a dialog titled "Kiro Crew — can't reach the
        gateway" that says "Could not connect to the Kiro Crew backend. Make sure 'kirocrew gateway'
        is running, or check kirocrew doctor."; record whether a desktop user is sent to a terminal.
    """)
    tester.look_for("""
        Today a port held by another Kiro Crew gives "Kiro Crew — port 5476 already in use" and
        "Another Kiro Crew gateway is already using port 5476 (it may be wedged). Force-stop it and
        retry, or quit."; record whether the holder really is a Kiro Crew.
    """)
    tester.look_for("""
        Today a first launch that has not finished preparing can show "Kiro Crew — installation
        still finishing"; record whether it moves on by itself.
    """)
    tester.look_for("""
        Whether the cause is named only in the launch log the dialog offers, rather than in the
        dialog itself.
    """)
    tester.look_for("Seconds from opening the app to the first window that lets the user act.")
