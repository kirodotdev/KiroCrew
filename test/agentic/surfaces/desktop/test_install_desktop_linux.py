"""Story install-desktop-linux, for an AI tester. It has no gate, so it only reports. ../../README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic


@agentic.story(
    priority="P1",
    sign_in="github",
    preconditions={"machine": "clean"},
    operator_steps=["Complete the GitHub sign-in with the test account."],
    known_issues="#27964",
    also={"tier": "nightly", "persona": "new-user"},
)
@agentic.machines("ubuntu-24.04-desktop", "fedora-41")
@agentic.budget(minutes=30)
@agentic.variant("deb-ubuntu", change="Install the x86_64 .deb.", machines=["ubuntu-24.04-desktop"])
@agentic.variant("rpm-fedora", change="Install the x86_64 .rpm.", machines=["fedora-41"])
@agentic.variant(
    "appimage",
    change="""
        Download the AppImage, make it executable, run it. Checks the FUSE and sandbox requirements
        are explained in the app, and that a `kirocrew` command is offered or not promised.
    """,
    machines=["ubuntu-24.04-desktop"],
)
@agentic.variant(
    "after-one-line-install",
    change="""
        Follow the README's Linux advice literally: start with the one-line install, run `kirocrew
        gateway`, sign in and send a first message in the browser, and leave that gateway running.
        Then add the x86_64 .deb as the README suggests "when you want a native window", and open
        the app. The app must use the crew that is already running (same sign-in, same chat) or say
        plainly that it starts a separate one and what happens to the first; two gateways must never
        fight over port 5476, and the README or install guide must say which of the two to keep and
        how to remove the other.
    """,
    machines=["ubuntu-24.04-desktop"],
)
@agentic.variant(
    "app-menu-and-title-bar",
    change="""
        After the first reply, open the app's menu (the window menu, or the ☰ menu in the header)
        and look for Settings, About and Check for updates; all three are there. Then look at the
        top edge of the window: it has one title bar, not the desktop's own bar on top of the app's.
    """,
    known_issues="#393 #3695",
    also={"tier": "manual"},
)
@agentic.variant(
    "no-kiro-cli-setup-gate",
    change="""
        The machine has no kiro-cli. Where the default Kiro Agent harness can start, the setup
        screens pass their harness check and open onboarding. Where it cannot, the check says
        kiro-cli is missing (never that it is installed), and while it shows "Install still
        finishing" it checks again about every 5 s and goes on by itself once the harness is ready.
    """,
    known_issues="#13268 #22021",
    also={"tier": "manual"},
)
@agentic.variant(
    "appimage-without-libfuse2",
    change="""
        Remove libfuse2 before the story (sudo apt remove libfuse2t64, or the package your release
        names). Make the AppImage executable and run it. It starts and reaches the setup screens.
    """,
    machines=["ubuntu-24.04-desktop"],
    known_issues="#11034",
    also={"tier": "manual"},
)
@agentic.variant(
    "appimage-launcher-stays-current",
    change="""
        Run the AppImage once, then check the desktop's app menu: it has a Kiro Crew entry with its
        icon. Download a newer AppImage (or move the file to another folder) and run that one. The
        menu entry is kept current and opens the file you ran last.
    """,
    machines=["ubuntu-24.04-desktop"],
    known_issues="#9931 #29618",
    also={"tier": "manual"},
)
@agentic.variant(
    "deb-without-libgbm",
    change="""
        Remove libgbm1 before the story (sudo apt remove libgbm1). Install the .deb with apt. apt
        pulls libgbm back in by itself and the app starts.
    """,
    machines=["ubuntu-24.04-desktop"],
    known_issues="#28980",
    also={"tier": "manual"},
)
def test_install_desktop_linux(tester):
    """Linux desktop package (.deb, .rpm, AppImage), first reply

    As a Linux desktop user, I want to install the desktop package for my distro, open Kiro Crew
    from my app menu and talk to my agent, so that it feels like any other desktop app.
    """
    tester.play("""
        Read the README's advice for Linux, then the install guide section it links for choosing a
        package.
    """)
    tester.play("""
        Download the package for this distro and architecture and install it the usual way (apt or
        dnf, with sudo).
    """)
    tester.play("Open Kiro Crew from the desktop's app menu.")
    tester.play("Go through the setup screens with defaults. Sign in with GitHub when asked.")
    tester.play('Send "Say hello and tell me one thing you can do for me."')

    tester.check("""
        The package installs with the distro's own tool and pulls in what it needs; nothing it pulls
        in stops the app from starting.
    """)
    tester.check("The app appears in the app menu and opens a window within 20 s.")
    tester.check("""
        Any sandbox or AppArmor setup the app needs is done by the package, or the app explains the
        one step in the window.
    """)
    tester.check("The first reply arrives within 60 s.")

    tester.look_for("""
        Whether the README's "start with the one-line install" advice confuses a desktop user who
        only wants the app.
    """)
