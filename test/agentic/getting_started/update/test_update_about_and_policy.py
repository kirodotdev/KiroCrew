"""Story install-update-about-and-policy, for an AI tester. It has no gate, so it only reports. ../../README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic


@agentic.story(
    priority="P1",
    sign_in="builder_id",
    operator_steps=[
        "Approve the sign-in with the test identity when the app asks.",
        "Keep a build one version behind the current stable available for the update step.",
    ],
    known_issues="#4876 #4387 #16245 #15844 #15084 #30825 #4833 #14719",
    also={"persona": "returning-user"},
)
@agentic.machines("macos-arm64", "windows-11")
@agentic.budget(minutes=35)
@agentic.variant(
    "terminal-install-about",
    change="""
        Run the same four steps on a one-line terminal install, opened in a browser at the gateway's
        address. Settings → About must show only the gateway's switch (there is no desktop app), and
        the channel control must still list only Stable and Insider.
    """,
    machines=["ubuntu-24.04-server"],
)
@agentic.variant(
    "about-behind-proxy",
    change="""
        Direct internet access is blocked and only an HTTP proxy in HTTPS_PROXY (with a NO_PROXY
        list) can reach the internet. Start the gateway from that shell, open Settings → About and
        press "Check for updates". It must succeed through the proxy, honour the bypass list for
        local addresses, and show the real result, never a generic network error.
    """,
    machines=["ubuntu-24.04-min"],
    preconditions={"network": "proxy-only"},
    known_issues="#21880",
)
@agentic.variant(
    "source-checkout-behind-main",
    change="""
        Kiro Crew runs from the README's "Build from source" clone, a few commits behind origin/main
        and not diverged. Open Settings → About. It must show an "Update available" badge and a
        dialog when pressed. The dialog names no version number, and the badge shows no "N commits
        behind" count (that wording is only for a checkout that has diverged).
    """,
    machines=["ubuntu-24.04-server"],
    known_issues="#4494 #30273",
)
@agentic.variant(
    "externally-managed-marker",
    change="""
        Simulate a repackaged install: put an empty `EXTERNALLY-MANAGED` file in the install's
        Python standard-library folder (where Debian puts one for its own Python), the way a distro
        package of Kiro Crew would. Open Settings → About. The page must show no Update button, no
        automatic update switch and no channel control, and it must say the package manager updates
        this install.
    """,
    machines=["debian-12"],
    known_issues="#5069",
)
def test_install_update_about_and_policy(tester):
    """Read Settings → About: channels, update switches, policy and what's new

    As someone who wants to control how Kiro Crew updates itself, I want the About page to show my
    real version, the channels I can pick, the switches that decide who updates what, and what
    changed, so that I can tell what will happen before I press Update.
    """
    tester.play("""
        Install the Stable desktop app (the installer from the README), open it, and sign in. Open
        Settings → About and read the version line, the release channel control and every switch
        about updates.
    """)
    tester.play("""
        Turn "Automatic updates" off in Settings → About. Close Settings and open it again. Then
        open the update dialog (press "Check for updates" when an update exists) and look at the
        automatic-updates toggle.
    """)
    tester.play("""
        Create the update policy file that the About text or the install guide names, with a command
        in it that decides whether updates apply. Close and reopen the update dialog.
    """)
    tester.play("""
        Remove the policy file, turn "Automatic updates" back on if it is off, and take the update
        to the next version. When the app is back, read the "What's new" dialog, scroll it, and
        press its link to the releases page.
    """)

    tester.check("""
        The version line is the clean release number (for example 0.12.0) with no commit hash or
        build tag. The channel control offers only Stable and Insider. Two separate switches are
        shown, one for the desktop app downloading its own updates and one for the gateway's
        Automatic updates, and each says what it controls.
    """)
    tester.check("""
        The toggle in the update dialog shows Off, matching what was saved, after closing and
        reopening Settings. It does not turn itself on.
    """)
    tester.check("""
        With the policy command in place the toggle is still shown, with a notice under it that
        names the policy file and says the policy decides.
    """)
    tester.check("""
        "What's new" shows the notes for the version that is now running, in a dialog wide enough to
        read, and it scrolls for long notes. If the notes belong to an older version they are
        labelled as old. The releases link opens the project's releases page.
    """)

    tester.look_for("""
        Whether the two update switches contradict each other when one is on and one is off.
    """)
    tester.look_for("Whether the dialog says anything about when the update will actually apply.")
    tester.look_for("Whether the policy notice survives a gateway restart.")
