"""Story install-from-source, for an AI tester. ../../README.md says how to read it."""

from kiroagentic import agentic


@agentic.story(priority="P2")
@agentic.machines("ubuntu-24.04-desktop", "macos-arm64")
@agentic.variant(
    "distro-node-18",
    change="""
        Install the distro's own Node.js 18 (`sudo apt install nodejs npm`) and no other one. The
        build must either bring in a newer Node by itself and finish, or stop because of the old
        Node and say which one it needs. When it stops for that reason, the story ends there: leave
        out each step after the build, and the check on the dashboard and the reply. When it
        finishes, go on as written. It must never report success while the dashboard is missing.
    """,
    machines=["ubuntu-24.04-desktop"],
    known_issues="#29814",
)
def test_install_from_source(tester):
    """Build from a fresh clone, first reply

    As a would-be contributor, I want to clone the repository, build it with the documented commands
    and get a first reply, so that I can start on a change the same day.
    """
    tester.play("""
        Open a terminal and run `umask 022`: on Ubuntu the agent sandbox cannot start when Kiro Crew
        lies in a folder that a group can write. Install the prerequisites that the README names
        under "Build from source", then follow its steps up to and including `kirocrew doctor`.
    """)
    tester.play("""
        If `kirocrew doctor` says that the agent sandbox cannot start, run the command that it
        names: it also starts Kiro Crew as a service. If not, run the README's last step,
        `kirocrew gateway`.
    """)
    tester.play('Open the dashboard, sign in and send "Say hello."')

    tester.check("""
        A message about a missing or old prerequisite names the version that is needed (Python 3.12,
        Node.js 22.12).
    """)
    tester.check("The dashboard loads, and the message gets a reply.")

    tester.look_for("A step of the README that needs something it does not name.")
    tester.look_for("The time to the first reply, and which step took longest.")
    tester.look_for("A step that asks for Kiro CLI, which Kiro Crew does not need.")
