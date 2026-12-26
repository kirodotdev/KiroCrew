"""Story remote-ssm-shell, for an AI tester. It has no gate, so it only reports. ../../README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic


@agentic.story(
    priority="P1",
    sign_in="builder_id",
    preconditions={"machine": "clean"},
    operator_steps=["Approve the device code in the laptop browser with the test identity."],
    also={"tier": "nightly", "persona": "admin", "placement": "remote-ssm"},
)
@agentic.machines("remote-linux-ssm", "laptop-macos")
@agentic.budget(minutes=30)
@agentic.variant(
    "sudo-user-switch",
    change="""
        Start as the session's default user and `sudo -iu` to the install user before installing.
    """,
)
def test_remote_ssm_shell(tester):
    """Install over an SSM session on a box with no inbound ports

    As an engineer whose cloud boxes have no SSH and are reached only through Session Manager, I
    want to install Kiro Crew in that session and reach the dashboard from my laptop, so that I can
    run it without opening any port.
    """
    tester.play("""
        From the laptop, open an SSM session to the box. Switch to a normal user if the session
        starts as a system user.
    """)
    tester.play("Run the README's one-line install and follow its next steps.")
    tester.play("""
        Read what the gateway prints about reaching the dashboard. Set up an SSM port forward from
        the laptop the way the docs say, and open the dashboard link in the laptop browser.
    """)
    tester.play('Sign in when asked and send "Say hello and tell me one thing you can do for me."')

    tester.check("""
        The gateway does not try to open a browser on the box, and does not take over the terminal
        with a text browser.
    """)
    tester.check("""
        It tells the user how to reach it from another machine, and the docs cover the SSM
        port-forward case.
    """)
    tester.check("Sign-in uses a device code approved in the laptop browser.")
    tester.check("The first reply arrives within 60 s.")

    tester.look_for("""
        Whether the gateway's headless detection treats the SSM shell as local (it only looks for
        SSH_CONNECTION today), and what that costs the user.
    """)
    tester.look_for("Same check after `sudo -iu <user>`, which drops SSH variables.")
