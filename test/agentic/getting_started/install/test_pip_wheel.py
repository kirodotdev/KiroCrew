"""Story install-pip-wheel, for an AI tester. It has no gate, so it only reports. ../../README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic


@agentic.story(
    priority="P2",
    sign_in="builder_id",
    preconditions={"machine": "clean"},
    operator_steps=["Approve the sign-in with the test identity."],
)
@agentic.machines("macos-arm64", "ubuntu-24.04-min")
@agentic.budget(minutes=20)
@agentic.variant(
    "python-3.11",
    change="""
        Use a Python 3.11 venv. The story passes if the user is told clearly what Python they need.
    """,
)
def test_install_pip_wheel(tester):
    """Wheel into my own virtualenv, first reply

    As a Python developer who manages my own environments, I want to pip install the wheel into a
    venv I control and run the gateway, so that Kiro Crew does not touch my system Python or shell
    profile.
    """
    tester.play("""
        Run `umask 022`, as the install guide says, create a venv with Python 3.12 and activate it.
    """)
    tester.play("Install the wheel with the pip command from the install guide.")
    tester.play("""
        Start the gateway the way the guide says, open the dashboard, sign in, send a first message.
        If Kiro Crew says that the agent sandbox cannot start, do what that message says first.
    """)

    tester.check("The guide's pip command works as written.")
    tester.check("""
        Anything the wheel does not bring (the KAS engine) is fetched on first use with visible
        progress, or the guide names the one extra command.
    """)
    tester.check("""
        With Python 3.11, pip refuses to install and its message names Python 3.12 or newer, as the
        install guide does.
    """)

    tester.look_for("Any message that tells a wheel user to run a source-checkout command.")
