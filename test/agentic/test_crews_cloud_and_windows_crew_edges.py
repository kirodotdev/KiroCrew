"""Story crews-cloud-and-windows-crew-edges, for an AI tester. It has no gate, so it only reports. README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic


@agentic.story(
    priority="P2",
    sign_in="idc",
    operator_steps=[
        """
        Use a profile for a disposable AWS account; the crews that this story launches cost money
        there. Before the story, put a Fargate entry in the laptop's cloud.json with a
        `task_ttl_seconds` of 600, and note one valid subnet ID in the test Region and one made-up
        ID.
        """,
        "Remove every crew from the test account when the story is over.",
    ],
    known_issues="#14905 #12471 #14422",
    also={"placement": "cloud"},
)
@agentic.machines("laptop-linux-aws", "laptop-macos-aws")
@agentic.budget(minutes=60)
@agentic.variant(
    "windows-saved-crews-list",
    change="""
        On a Windows gateway where the operator has already added two remote crews, open Settings →
        Remote Crew and read the list of saved crews. Every saved crew must be listed with its own
        Connect and Edit buttons, and Edit then Connect on one of them must open the crew's pane (a
        saved crew must not vanish from the list after a restart of the gateway).
    """,
    machines=["windows-11"],
    known_issues="#7371",
    also={"placement": "local"},
)
@agentic.variant(
    "failed-ec2-setup-in-app",
    change="""
        Use the desktop app on the Mac. Launch an EC2 crew from Settings → Remote Crew while the
        operator removes the new instance's outbound internet access, so that the install step on
        the instance cannot finish. When the launch fails, the message in the app must name the step
        that failed (installing Kiro Crew on the instance) and show the last lines of the instance's
        setup log, not only a general failure. The crew's row must then not look healthy.
    """,
    machines=["laptop-macos-aws"],
    known_issues="#5663 #8138",
    also={"placement": "desktop-client"},
)
def test_crews_cloud_and_windows_crew_edges(tester):
    """The edges of my cloud crews - the Members page, Fargate's time limit, a failed setup and a
    Windows crew list

    As someone who runs crews in the cloud and on a Windows laptop, I want the Members page,
    Fargate's time limit and a failed launch to behave exactly as they say, so that I never pay for
    a crew I thought had stopped or hunt for a button that is not there.
    """
    tester.play("""
        Open the Members page. Read the header's buttons, and read what the page says in "Your crew
        in the cloud".
    """)
    tester.play("""
        Launch a Fargate crew from Settings → Remote Crew, with the cloud.json set to
        `task_ttl_seconds` 600. Wait 12 minutes after the launch has finished and look at Your crews
        and at the task in the cloud account.
    """)
    tester.play("""
        Launch again with the valid subnet ID in the Subnet ID field. Then try once more with the
        made-up subnet ID.
    """)

    tester.check("""
        The Members page header has no Cloud button. The cloud crew is reached only through "Your
        crew in the cloud" and Settings → Remote Crew.
    """)
    tester.check("""
        The Fargate task is stopped about 10 minutes after it started (between 9 and 11 minutes),
        and Your crews says the crew stopped and that its time limit was reached, not that it
        failed.
    """)
    tester.check("""
        A valid subnet ID launches, and the made-up one is refused before anything is created, with
        a message that names the Subnet ID field.
    """)

    tester.look_for("""
        Whether the crew's row warns that a Fargate task stops by itself before the user launches
        it.
    """)
    tester.look_for("""
        Whether the made-up subnet message and the "no route" message read differently.
    """)
