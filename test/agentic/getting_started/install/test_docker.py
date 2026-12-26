"""Story install-docker, for an AI tester. It has no gate, so it only reports. ../../README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic


@agentic.story(
    priority="P1",
    sign_in="builder_id",
    preconditions={"machine": "clean"},
    operator_steps=["Approve the device code with the test identity."],
    also={"tier": "nightly", "persona": "admin"},
)
@agentic.machines("ubuntu-24.04-min", "al2023")
@agentic.budget(minutes=25)
def test_install_docker(tester):
    """Docker image on a server, first reply

    As someone who runs services in containers, I want to start the published image, sign it in, and
    reach the dashboard, so that I can run Kiro Crew on a server without installing Python.
    """
    tester.play("Install Docker with the distro's package manager.")
    tester.play("""
        Run the README's Docker command exactly. Then read `docker logs kirocrew`. If it says that
        agent command execution is disabled, remove the container and start it again with the
        options that Option A under "Sandbox troubleshooting" in the Docker guide gives for this
        host.
    """)
    tester.play("Follow the Docker guide's first-run login steps.")
    tester.play("""
        Get a dashboard link the way the guide says and open it (through an SSH tunnel if the host
        is remote).
    """)
    tester.play('Send "Say hello and tell me one thing you can do for me."')
    tester.play("Restart the container and check the sign-in survives.")

    tester.check("The container is healthy within about a minute of its start.")
    tester.check("""
        Sign-in from inside the container uses a device code and never waits on a browser callback
        that cannot arrive.
    """)
    tester.check("The dashboard link works and the first reply arrives within 60 s.")
    tester.check("Sign-in and chats survive a container restart (they are on the volume).")

    tester.look_for("""
        Whether the guide's commands mention kiro-cli or Kiro Crew's own sign-in, and whether that
        matches what the container actually uses.
    """)
