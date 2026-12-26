"""Story install-from-source, for an AI tester. It has no gate, so it only reports. ../../README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic


@agentic.story(
    priority="P2",
    sign_in="builder_id",
    preconditions={"machine": "clean"},
    operator_steps=["Approve the sign-in with the test identity."],
    also={"persona": "contributor"},
)
@agentic.machines("macos-arm64", "ubuntu-24.04-min", "windows-11")
@agentic.budget(minutes=45)
@agentic.variant(
    "distro-node-18",
    change="""
        The distro's own Node.js is installed and first on PATH, older than the README's minimum
        (`sudo apt install nodejs npm` on Ubuntu 24.04, or the distro nodejs package on Amazon Linux
        2023, both Node 18). Build exactly as the README says. The build must either bring in a
        supported Node by itself or stop early and say which Node it needs and how to get it; it
        must never build with the old Node, and never report success while the dashboard is missing
        or broken.
    """,
    machines=["ubuntu-24.04-server", "al2023"],
    known_issues="#29814",
)
@agentic.variant(
    "in-a-container",
    change="""
        Build inside a disposable container (the stock ubuntu:24.04 image with the README's
        prerequisites installed), as a contributor trying it without touching their own machine
        does. The container's overlay filesystem must not break any build step, and the dashboard
        the build stages must load in the browser.
    """,
    machines=["ubuntu-24.04-min"],
    known_issues="#29779",
)
def test_install_from_source(tester):
    """Build from a fresh clone, first reply

    As a would-be contributor, I want to clone the repository, build it with the documented commands
    and get a first reply, so that I can start on a change the same day.
    """
    tester.play("""
        Follow the README's "Build from source" steps exactly (the Windows guide on Windows),
        including installing the prerequisites it names.
    """)
    tester.play("Start the gateway, open the dashboard, sign in, send a first message.")

    tester.check("Every command works as written, including the directory name after `git clone`.")
    tester.check("Prerequisite errors name the right minimum versions (Python 3.12, Node 22.12).")
    tester.check("""
        On Windows, the guide's commands work in a new PowerShell window in the order given.
    """)
    tester.check("No step tells the user to install software Kiro Crew no longer needs.")

    tester.look_for("Time to first reply for a contributor, and which step took longest.")
