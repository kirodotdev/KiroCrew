"""Story install-uninstall-reinstall, for an AI tester. It has no gate, so it only reports. ../../README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic


@agentic.story(
    priority="P2",
    sign_in="idc",
    operator_steps=["Approve the sign-in with the test identity, if the reinstall asks for one."],
    also={"tier": "nightly"},
)
@agentic.machines("ubuntu-24.04-server", "macos-arm64", "windows-11")
@agentic.budget(minutes=40)
@agentic.variant(
    "cli-sh-managed-venv",
    change="""
        Installed with the one-line install on a machine without pipx, so it uses the managed venv.
    """,
    machines=["ubuntu-24.04-server", "macos-arm64"],
)
@agentic.variant(
    "desktop-macos",
    change="The macOS desktop app; uninstall by the install guide's desktop app section.",
    machines=["macos-arm64"],
)
@agentic.variant(
    "desktop-windows",
    change="The Windows installer; uninstall from Windows Settings → Apps.",
    machines=["windows-11"],
)
def test_install_uninstall_reinstall(tester):
    """Uninstall Kiro Crew, then install it again

    As someone who wants Kiro Crew off my machine, or a fresh start after a broken install, I want
    the uninstall to remove the program and everything it runs in the background, tell me what it
    keeps, and a later install to pick up my data or start clean as I choose, so that I stay in
    control of my machine.
    """
    tester.play("""
        Install the way the variant names, sign in, send "Remember that my favourite colour is
        teal.", and install the gateway as a service if the installer offers it.
    """)
    tester.play("""
        Find how to uninstall (the install guide, the app, or `kirocrew --help`) and follow it
        exactly, in this OS's default shell.
    """)
    tester.play("""
        Check that no Kiro Crew process, service, login item or scheduled task is left, and that the
        command is gone from PATH. Read what the guide says it kept.
    """)
    tester.play("""
        Install again the same way and open the dashboard. Ask "What is my favourite colour?".
    """)
    tester.play("""
        If the data home holds anything you need, copy it first. Now follow the guide's clean
        reinstall (removing the data home as it says), install again and open the dashboard.
    """)

    tester.check("""
        Each install method has one short uninstall that works as written in this OS's default
        shell.
    """)
    tester.check("""
        After uninstalling, nothing of Kiro Crew runs or starts at login, and the command is gone
        from PATH.
    """)
    tester.check("""
        The guide or the uninstaller says the data home is kept, where it is, and how to remove it.
    """)
    tester.check("""
        A reinstall over the kept data home starts signed in (or asks once), with memory and chats
        intact, and does not run first-run setup again.
    """)
    tester.check("""
        After a clean reinstall the first-run screens appear as on a new machine, with nothing from
        before.
    """)

    tester.look_for("""
        Today the managed-venv uninstall in the install guide is a multi-line shell block; record
        whether it works pasted into zsh and bash as is, and what it lists as "left in place".
    """)
    tester.look_for("""
        Whether a service left installed keeps trying to start a gateway that no longer exists.
    """)
