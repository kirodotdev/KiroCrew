"""Story install-custom-data-home, for an AI tester. It has no gate, so it only reports. ../../README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic


@agentic.story(
    priority="P1",
    sign_in="idc",
    preconditions={"machine": "clean"},
    operator_steps=["Approve the Identity Center sign-in with the test user."],
    also={"tier": "nightly", "persona": "new-user"},
)
@agentic.machines("ubuntu-24.04-server", "macos-arm64")
@agentic.budget(minutes=30)
@agentic.variant(
    "set-for-install-only",
    change="""
        Set KIROCREW_HOME only on the install command line (`curl -fsSL
        https://download.crew.kiro.dev/cli.sh | KIROCREW_HOME=$HOME/crew-data sh`), not in the shell
        profile, then start the gateway from a new terminal as the Next steps say. Kiro Crew must
        not silently start a second, empty crew in ~/.kiro/crew: the installer must say the folder
        applies only while KIROCREW_HOME is set, or the gateway must say which data folder it is
        using and that it is not the one the install used.
    """,
    machines=["ubuntu-24.04-server"],
)
@agentic.variant(
    "service-install",
    change="""
        After the first reply, run `kirocrew service install` from the shell where KIROCREW_HOME is
        set, then reboot (on macOS, log out and back in) and open the dashboard. The service must
        run on $HOME/crew-data, still signed in and with the chat there, or `service install` must
        refuse, or warn before installing, that the service will not use that folder.
    """,
)
def test_install_custom_data_home(tester):
    """One-line install with a custom data home, through the first gateway start

    As someone who wants Kiro Crew's data in a folder I choose (another disk, or a crew kept apart
    from my first one), I want to point KIROCREW_HOME at it before I install, so that everything
    Kiro Crew keeps lands there and stays there every time it starts.
    """
    tester.play("""
        This story deliberately leaves the default data home. Use the folder crew-data in your home
        folder ($HOME/crew-data) as the data folder.
    """)
    tester.play("""
        Find in the install guide how to choose a different data folder. Set KIROCREW_HOME to
        $HOME/crew-data the way it says, in this shell's profile (~/.bashrc on Ubuntu, ~/.zshrc on
        macOS), and open a new terminal.
    """)
    tester.play("""
        In that new terminal, run the README's one-line install. Read everything it prints,
        especially any line that names a folder.
    """)
    tester.play("""
        Do what the installer's Next steps say to start the gateway, open the dashboard, sign in
        with the company Identity Center option, and send "Say hello and tell me one thing you can
        do for me."
    """)
    tester.play("""
        Stop the gateway, open a brand-new terminal, start it again the way you did before, and
        check you are still signed in and the chat is still there.
    """)
    tester.play("Run `kirocrew doctor` and read its Data Home section.")
    tester.play("List what now exists under ~/.kiro and next to $HOME/crew-data.")

    tester.check("""
        The install guide says how to choose a data folder before installing, and that the variable
        must stay set for every later `kirocrew` command, service start and app start.
    """)
    tester.check("""
        The installer names the data folder it is installing for, and its Next steps work unchanged
        with that folder.
    """)
    tester.check("""
        Config, credentials, chats, logs and databases are all inside $HOME/crew-data, nothing Kiro
        Crew writes appears under ~/.kiro/crew, and the program's own files sit where the installer
        said (beside the data folder, not inside it).
    """)
    tester.check("`kirocrew doctor` shows $HOME/crew-data under Data Home.")
    tester.check("Sign-in and the chat survive a gateway restart from a new terminal.")
    tester.check("""
        The first reply arrives within 60 s, and nothing from install to first reply shows a
        traceback or a red ❌ for something optional.
    """)

    tester.look_for("""
        Anything created under ~/.kiro outside the chosen folder (for example Kiro Crew's agent
        files in the Kiro CLI's agents folder), and whether any doc said it would be.
    """)
    tester.look_for("""
        Whether the dashboard shows the data folder anywhere, for example in Settings.
    """)
    tester.look_for("""
        The README says usage telemetry is automatically off whenever KIROCREW_HOME points somewhere
        other than ~/.kiro/crew; whether the dashboard's telemetry setting says so too.
    """)
