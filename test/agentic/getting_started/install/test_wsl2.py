"""Story install-wsl2, for an AI tester. ../../README.md says how to read it."""

from kiroagentic import agentic


@agentic.story(priority="P2", known_issues="#21928")
@agentic.machines("windows-11-wsl2")
def test_install_wsl2(tester):
    """Install inside WSL2, use it from the Windows browser

    As a Windows developer who works in WSL, I want to install Kiro Crew inside my WSL Ubuntu and
    use it from my Windows browser, so that my agent works on the same files I do.
    """
    tester.play("Open the WSL Ubuntu terminal and run the README's one-line install.")
    tester.play("""
        Follow its next steps. Open the dashboard address that the gateway prints in the Windows
        browser.
    """)
    tester.play('Sign in when asked and send "Say hello and tell me one thing you can do for me."')
    tester.play("Stop the gateway and run `kirocrew service install`.")

    tester.check("The Windows guide says how to install Kiro Crew inside WSL.")
    tester.check("The address printed in WSL opens in the Windows browser without changes.")
    tester.check("Sign-in works from the Windows browser, and the message gets a reply.")
    tester.check("""
        Where systemd is off in WSL, the service install refuses, says so, and writes nothing. Where
        it is on, the service starts.
    """)

    tester.look_for("The time from the end of the install to the dashboard in the Windows browser.")
