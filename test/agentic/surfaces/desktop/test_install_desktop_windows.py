"""Story install-desktop-windows, for an AI tester. It has no gate, so it only reports. ../../README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic


@agentic.story(
    priority="P0",
    sign_in="idc",
    preconditions={"machine": "clean"},
    operator_steps=[
        "Approve the Identity Center device code or browser sign-in with the test user.",
        "Answer a SmartScreen or UAC prompt if the agent cannot reach it.",
    ],
    known_issues="#24455 #31193 #31420",
    also={"tier": "rc", "persona": "new-user"},
)
@agentic.machines("windows-11")
@agentic.budget(minutes=35)
@agentic.variant(
    "personal-builder-id",
    change="Pick the personal account option and sign in with AWS Builder ID.",
)
@agentic.variant(
    "github-social",
    change="Sign in with GitHub through the browser.",
    sign_in="github",
    known_issues="#32425",
)
@agentic.variant(
    "reinstall-over-existing",
    change="Run the installer a second time over an existing install.",
    known_issues="#27748 #16745",
)
@agentic.variant(
    "arm64",
    change="""
        Windows on ARM has no native build. The download page or installer must say so clearly
        before installing anything.
    """,
    machines=["windows-11-arm64"],
    known_issues="#24955",
)
@agentic.variant(
    "standard-user-no-admin",
    change="""
        The Windows account is a standard user with no administrator rights, as on many company
        laptops. The installer must finish without an elevation prompt the user cannot answer, or
        say before installing that it needs one.
    """,
)
@agentic.variant(
    "profile-path-with-space-and-accent",
    change=r"""
        The Windows user's profile folder has a space and an accented letter (for example
        C:\Users\José test). Install, sign in, send the first message, then ask "List the files in
        my home folder." and check Settings for hooks and imports that loaded nothing.
    """,
    known_issues="#27853",
)
@agentic.variant(
    "first-hour-idle-terminal-doctor",
    change=r"""
        After the first reply, do what a new user does in the first hour: leave the app idle for 2
        minutes in front of other windows, then open the dashboard's built-in terminal, then run
        `kirocrew doctor` in a new PowerShell window if the app or installer put `kirocrew` on PATH.
        No console window may flash up while the app sits idle; the terminal must open in the user's
        home folder (not C:\); and doctor must say the app's gateway is running, marking anything it
        could not check as unknown rather than missing.
    """,
)
@agentic.variant(
    "japanese-system-locale",
    change="""
        Windows is set to Japanese for the display language and for the language for non-Unicode
        programs (code page 932), with the beta UTF-8 option off, as on most PCs sold in Japan; the
        user name is in ASCII. Install, sign in and get the first reply, then type a message in
        Japanese with the Microsoft IME (convert with Space, confirm with Enter) and send it, and
        ask "List the files in my home folder." The app must start and keep running, the IME's Enter
        must confirm the text without sending it, and every reply, file name and terminal line must
        show Japanese text without mojibake.
    """,
    known_issues="#5969 #3219 #9824",
)
@agentic.variant(
    "sixteen-gb-laptop-under-load",
    change="""
        A laptop with 16 GB of memory that is already busy when the app is first opened - a browser
        with about 30 tabs and an IDE with a project open, about 10 GB in use, as on a normal
        workday. Over the first hour, hold three chats, one of them asking the agent to hand part of
        its work to a helper agent. No chat may be refused, recycled or held back for memory without
        the screen saying so; any memory warning must say how much Kiro Crew itself uses, what else
        is using memory, and what to close, and must not stay on screen once memory is free again.
    """,
    known_issues="#11022 #5033",
)
@agentic.variant(
    "built-in-terminal",
    change="""
        After the base steps: Open the dashboard's built-in terminal on this fresh install. No
        terminal setting has been made. Type `kiro` and press Tab, and read what the terminal does.
        Quit the app. In the crew config file, set the terminal to `enabled: false`, start the app
        again and look for the terminal in the dashboard. Set it back to enabled, restart the app,
        and confirm the terminal returns. Expected: Pressing Tab in the Windows terminal shows that
        completion is unavailable there, and the terminal stays usable. The terminal is on for a
        fresh install with no terminal setting, and with `enabled: false` it is off. Turning it back
        on returns it.
    """,
    known_issues="#28981",
    also={"tier": "manual"},
)
@agentic.variant(
    "image-paste-and-windows-path",
    change=r"""
        The operator puts a test image at C:\Temp\crew-test.png first. After the base steps: Copy a
        screenshot to the clipboard and paste it into the chat box with Ctrl+V, then send "What is
        in this picture?" Then send "Show me the image C:\Temp\crew-test.png" (a file the operator
        put there) and open it in the viewer. Expected: The pasted image appears in its own message
        bubble, and the `C:\` path opens in the viewer and displays the image.
    """,
    known_issues="#3497 #4647",
    also={"tier": "manual"},
)
@agentic.variant(
    "decisions-local-model",
    change="""
        After the base steps: Find the Decisions local model in Settings (turn the Feature Preview
        on first if it is hidden), start it, and wait 2 minutes with the app open. Expected: The
        Decisions local model starts and stays running, and no message such as "stopped 4 times"
        shows.
    """,
    known_issues="#26102",
    also={"tier": "manual"},
)
@agentic.variant(
    "ime-confirm-rename-question-korean",
    change="""
        The Windows machine has the Microsoft Chinese or Japanese IME and the Korean IME added. With
        the Chinese or Japanese IME, type a few characters and press Enter to confirm a candidate in
        three places: the chat box, a chat title being renamed, and the text answer of a question
        card (ask the agent "Ask me a question with a free-text answer."). In every place Enter must
        confirm the candidate, send nothing and add no new line. Then switch to the Korean IME, type
        a Korean word in the chat box and press Enter once: the message must send.
    """,
    known_issues="#4216 #4305 #16924",
    also={"tier": "manual"},
)
@agentic.variant(
    "title-bar-zoom-and-console",
    change="""
        Watch the launch from the installer's Finish page: from launch until the first window, no
        console window appears for the app's own gateway. The installer is a normal signed Windows
        installer, and the window has one title bar that follows the app's light or dark theme. Then
        zoom the app out twice (Ctrl+minus) and open an image from a reply in the viewer: the
        notification bell is not under the window's minimise, maximise and close buttons, and the
        viewer's controls sit below the title bar band.
    """,
    known_issues="#1125 #1177 #1428 #1452 #3695 #17664 #17717 #18546 #30962",
    also={"tier": "manual"},
)
@agentic.variant(
    "cold-boot-launch",
    change="""
        Restart Windows, sign in, and open the app at once. Time the first window, then quit and
        open it again. The first open after a restart has no 30-s stall and is close to the second
        one.
    """,
    known_issues="#9865 #11653",
    also={"tier": "manual"},
)
def test_install_desktop_windows(tester):
    """Windows installer, first reply, no terminal

    As a Windows user at a company rolling Kiro Crew out to everyone, I want to run the installer,
    pick how my company signs in, and talk to my agent, so that I can set it up without IT help or a
    PowerShell window.
    """
    tester.play("From the README, download the Stable Windows .exe and run it.")
    tester.play("""
        Go through the installer with defaults. Read every screen. If a screen asks you to copy a
        command into PowerShell, note it as friction, then do it exactly as instructed.
    """)
    tester.play("""
        When asked how you sign in, pick the option that matches "my company uses AWS IAM Identity
        Center" and enter the test start URL and region.
    """)
    tester.play("Launch Kiro Crew from the installer's Finish page or the Start Menu.")
    tester.play("""
        Go through the setup screens with defaults and send "Say hello and tell me one thing you can
        do for me."
    """)
    tester.play("""
        Open a new PowerShell window and try any `kirocrew` or `kiro-cli` command the app or
        installer told you about.
    """)

    tester.check("""
        SmartScreen does not block a Stable build, or the installer page says in advance what to
        expect.
    """)
    tester.check("The user never has to copy a command into PowerShell.")
    tester.check("""
        The sign-in choice names identity providers in words a non-AWS user understands, and an
        organisation whose SSO is not AWS Identity Center has a correctly labelled path.
    """)
    tester.check("""
        Every command the app or installer names works in a new Windows PowerShell 5.1 window (no
        `&&`, the binary is on PATH or the full path is given).
    """)
    tester.check("The first reply arrives within 60 s, on the first try.")
    tester.check("After a reboot, the app opens signed in.")

    tester.look_for("""
        Antivirus or Defender delays on first launch, and whether the app shows progress meanwhile.
    """)
    tester.look_for("""
        Whether the installer offers the CLI on PATH, and what happens when it does not.
    """)
