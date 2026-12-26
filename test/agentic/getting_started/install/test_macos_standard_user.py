"""Story install-macos-standard-user, for an AI tester. It has no gate, so it only reports. ../../README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic


@agentic.story(
    priority="P1",
    sign_in="idc",
    preconditions={"machine": "clean"},
    operator_steps=[
        "Approve the Identity Center sign-in with the test user.",
        """
        Click through any macOS prompt the agent cannot reach. If macOS asks for an administrator
        name and password, do not enter one; cancel it and tell the agent exactly what it asked.
        """,
    ],
    also={"tier": "rc", "persona": "new-user"},
)
@agentic.machines("macos-arm64")
@agentic.budget(minutes=35)
@agentic.variant(
    "admin-installed-app",
    change="""
        An administrator dragged the Stable app into /Applications beforehand, and the standard user
        opens it there for the first time, then does the rest of the story. When a newer version is
        offered, the app must either update without an admin password or say that an administrator
        has to install it; it must never start an update that fails halfway.
    """,
    preconditions={"machine": "crew-installed"},
)
def test_install_macos_standard_user(tester):
    """macOS standard user installs the app and the command line, no admin password

    As someone on a company Mac whose account is a standard user with no administrator rights, I
    want to install the Kiro Crew app and its command line from the README without an admin
    password, so that I can start using it without opening an IT ticket.
    """
    tester.play("""
        Check that the macOS account you are signed in to is a standard user (System Settings →
        Users & Groups lists it as Standard) and that you know no administrator password.
    """)
    tester.play("""
        From the README, download the Stable macOS .dmg, open it, and drag Kiro Crew to the
        Applications shortcut in its window. If macOS asks for an administrator, cancel, note it,
        and do what the README, the disk image window or the macOS message suggests instead.
    """)
    tester.play("""
        Eject the disk image and open Kiro Crew from wherever it ended up (not from the disk image).
        Go through the setup screens with the defaults. If the app asks you to install Kiro CLI, run
        the command it shows in Terminal.
    """)
    tester.play("""
        When asked how you sign in, choose the option for a company that uses AWS IAM Identity
        Center, enter the test start URL and region, and hand the browser step to the operator.
    """)
    tester.play("""
        Send "Say hello and tell me one thing you can do for me." and wait for the reply.
    """)
    tester.play("Open Settings → About and read what it says about app updates.")
    tester.play("""
        Open Terminal and run the README's one-line install as this user. Read everything it prints
        and do what its Next steps say, then open a new Terminal window and run `kirocrew doctor`.
    """)
    tester.play("Log out of macOS, log back in, and open Kiro Crew again.")

    tester.check("""
        Before macOS asks for an administrator, the README or the disk image window says how to
        install without one (for example into the Applications folder inside your home folder).
    """)
    tester.check("""
        The app opens and runs from any place a standard user can put it, with no "damaged" or
        "unidentified developer" block on a Stable build.
    """)
    tester.check("""
        Settings → About says app updates will work from where the app is, or says plainly why they
        cannot and what to do; it never offers an update that then fails for lack of permission.
    """)
    tester.check("""
        Every command the app shows (installing Kiro CLI, signing in) works for a standard user with
        no sudo.
    """)
    tester.check("""
        The one-line install finishes with no sudo or password prompt, and `kirocrew` works in a new
        Terminal window, or the installer prints the exact line to add to ~/.zshrc.
    """)
    tester.check("""
        The README or install guide says whether the `kirocrew` command and the app share one crew
        (the same sign-in and chats), and nothing the one-line install does breaks the app's own
        gateway.
    """)
    tester.check("The first reply arrives within 60 s, on the first try.")
    tester.check("""
        After logging out and back in, the app opens signed in and `kirocrew doctor` shows no
        failure caused by missing administrator rights.
    """)

    tester.look_for("Every prompt for an administrator password, and what triggered it.")
    tester.look_for("""
        What `kirocrew gateway` or `kirocrew doctor` says while the app's own gateway is running.
    """)
    tester.look_for("""
        Whether a copy in the home Applications folder is treated differently by Gatekeeper or by
        the app than one in /Applications.
    """)
