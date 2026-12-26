"""Story remote-cloud-upgrade, for an AI tester. It has no gate, so it only reports. ../../README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic


@agentic.story(
    priority="P1",
    sign_in="builder_id",
    operator_steps=[
        "Approve a sign-in code with the test identity, only if the crew asks for one again.",
    ],
    known_issues="#25246",
    also={"tier": "rc", "placement": "cloud"},
)
@agentic.machines("laptop-macos-aws", "laptop-windows-aws", "laptop-linux-aws")
@agentic.budget(minutes=60)
@agentic.variant(
    "laptop-on-insider",
    change="""
        The laptop follows the insider channel and the crew was launched from a stable build. Check
        what the crew can update to and what the offer says.
    """,
)
@agentic.variant(
    "launched-from-prerelease",
    change="""
        Launch a new crew from a release-candidate build on the laptop. Check which version the crew
        runs right after launch, and whether the launch warns when it cannot match the laptop's
        version.
    """,
)
@agentic.variant(
    "cli-only",
    change="""
        The laptop runs Kiro Crew from the one-line install and the user only uses `kirocrew cloud`.
        Update the laptop with `kirocrew update`, then find out from the terminal output and the
        guides how to update the crew.
    """,
    machines=["laptop-linux-aws"],
)
@agentic.variant(
    "crew-running-scheduled-job",
    change="A scheduled job is running on the crew when the update is confirmed.",
)
@agentic.variant(
    "crew-stopped-during-update",
    change="""
        The crew is stopped when the laptop updates. Today the offer can say "No version from <name>
        yet, so they may be behind too."; start the crew and check it is offered the update then.
    """,
)
def test_remote_cloud_upgrade(tester):
    """My laptop updated; bring my cloud crew to the same version

    As someone with a cloud crew, I want Kiro Crew on my laptop to tell me when the crew runs an
    older version after the laptop updates, and update it for me without losing work, so that the
    two keep working together.
    """
    tester.play("""
        With the previous stable release on the laptop, launch a cloud crew from Settings → Remote
        Crew, sign it in and send it "Say hello." (or start from a crew the previous release
        launched).
    """)
    tester.play("""
        Update the laptop to the release under test the way the laptop offers it (Settings → About,
        or the desktop app's update prompt). Reopen the dashboard.
    """)
    tester.play("""
        Read every banner or notice about the crew's version. Open the crew's pane and send "Say
        hello." before updating anything.
    """)
    tester.play("""
        Start a long task on the crew ("Count slowly to 300, one number per line."), then use the
        update offer for the crew and confirm it.
    """)
    tester.play("""
        Wait for the update to finish. Send "Say hello." again and check the crew's version in its
        own Settings → About.
    """)

    tester.check("""
        After the laptop updates, the dashboard names each crew that runs an older version, with
        both version numbers, and offers to update it.
    """)
    tester.check("""
        Until the crew is updated, anything that does not work across the two versions says so with
        both version numbers; no version reads as unknown or "0" when both sides are reachable.
    """)
    tester.check("""
        Update says it waits for running work, shows progress, and either waits for the long task or
        asks before stopping it.
    """)
    tester.check("""
        After the update the crew runs the laptop's version, reconnects by itself, stays signed in
        and keeps its chats.
    """)
    tester.check("""
        If the crew's release channel cannot offer the laptop's version, the message says so and
        what to do instead.
    """)

    tester.look_for("""
        Today the notice title reads "Some remote crews run an older version", and a chat on a
        mismatched crew says "This crew runs Kiro Crew <peer> but this machine runs <local>. Update
        one so they match."
    """)
    tester.look_for("""
        Today an updater that installed nothing reads "<name> restarted but still runs <version>:
        its updater installed nothing."
    """)
    tester.look_for("Time from confirming Update to the first reply on the new version.")
