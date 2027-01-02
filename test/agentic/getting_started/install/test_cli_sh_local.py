"""Story install-cli-sh-local, for an AI tester. ../../README.md says how to read it."""

from kiroagentic import agentic


@agentic.story(priority="P0", known_issues="#22583 #22581 #29743")
@agentic.machines("ubuntu-24.04-desktop", "macos-arm64")
@agentic.variant("insider-channel", change="Use the install guide's form for the Insider channel.")
def test_install_cli_sh_local(tester):
    """One-line install, first reply

    As someone who just heard about Kiro Crew, I want to paste the one-line install from the README,
    open the dashboard, sign in, and get a reply from my agent, so that I know it works before I
    invest more time.
    """
    tester.play("""
        Open the project's README on GitHub and copy the command under "One-line install" exactly as
        shown.
    """)
    tester.play("""
        Paste it into a terminal as a normal user (not root) and wait for it to finish. Read
        everything it prints.
    """)
    tester.play("""
        If it says that its folder is not on your PATH yet, run the lines that it prints for that.
    """)
    tester.play("""
        Start Kiro Crew the way its "Next steps" say. If it prints a NOTE that agents cannot run
        yet, use the command that the NOTE names: it starts Kiro Crew as a service.
    """)
    tester.play("""
        Open the dashboard in a browser. If the page says that you need a sign-in link, get one the
        way the page says.
    """)
    tester.play("""
        Go through the setup screens with the defaults. Sign in with AWS Builder ID when they ask,
        with the operator's help.
    """)
    tester.play('Send "Say hello and tell me one thing you can do for me." and wait for the reply.')

    tester.check("The installer says which version it installed.")
    tester.check("""
        What the installer prints, and what the commands that it names print, is enough to reach the
        dashboard. No step needs the README again.
    """)
    tester.check("""
        This shell finds the command `kirocrew`, at the latest after the lines that the installer
        prints for the PATH.
    """)
    tester.check("""
        The user is asked to sign in before the first message, on a clear screen and not by an
        error.
    """)
    tester.check("A reply that answers the message arrives within 60 s.")
    tester.check("Nothing from the install to the reply shows a traceback.")

    tester.look_for(
        "The time from the paste to the first reply, and where nothing showed progress."
    )
    tester.look_for("Every place where the user had to guess.")
