"""Story install-wsl2, for an AI tester. It has no gate, so it only reports. ../../README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic


@agentic.story(
    priority="P2",
    sign_in="builder_id",
    preconditions={"machine": "clean"},
    operator_steps=["Approve the sign-in with the test identity."],
    known_issues="#21928",
    also={"persona": "new-user"},
)
@agentic.machines("windows-11-wsl2")
@agentic.budget(minutes=30)
def test_install_wsl2(tester):
    """Install inside WSL2, use it from the Windows browser

    As a Windows developer who works in WSL, I want to install Kiro Crew inside my WSL Ubuntu and
    use it from my Windows browser, so that my agent works on the same files I do.
    """
    tester.play("Open the WSL Ubuntu terminal and run the README's one-line install.")
    tester.play("Follow its next steps. Open the dashboard link in the Windows browser.")
    tester.play('Sign in when asked and send "Say hello and tell me one thing you can do for me."')
    tester.play("""
        Try the installer's suggestion for keeping Kiro Crew running (service install), if any.
    """)

    tester.check("The install guide or the Windows guide says whether WSL is supported and how.")
    tester.check("The dashboard link printed in WSL opens in the Windows browser without changes.")
    tester.check("Sign-in works from the Windows browser.")
    tester.check("""
        If a background service is not possible (systemd off in WSL), the message says so and what
        to do instead.
    """)

    tester.look_for("""
        Seconds from the end of the install to the dashboard showing in the Windows browser.
    """)
