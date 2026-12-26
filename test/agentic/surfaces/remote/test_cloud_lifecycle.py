"""Story remote-cloud-lifecycle, for an AI tester. It has no gate, so it only reports. ../../README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic


@agentic.story(
    priority="P1",
    sign_in="builder_id",
    operator_steps=[
        "Approve a sign-in code with the test identity, only if the crew asks for one again.",
        """
        For the terminated-outside variant, terminate the crew's instance in the AWS console when
        the agent asks.
        """,
    ],
    known_issues="#29777 #20191",
    also={"placement": "cloud"},
)
@agentic.machines("laptop-macos-aws", "laptop-linux-aws", "laptop-windows-aws")
@agentic.budget(minutes=75)
@agentic.variant(
    "cli-stop-start",
    change="""
        Use `kirocrew cloud stop`, `kirocrew cloud start` and `kirocrew cloud connect` in a terminal
        instead of the dashboard row, and check the dashboard row follows.
    """,
)
@agentic.variant(
    "resume-with-launch",
    change="""
        After `kirocrew cloud stop`, run `kirocrew cloud launch` again without `--new`. It should
        start the stopped instance and resume it, not create a second crew.
    """,
)
@agentic.variant(
    "overnight-laptop-asleep",
    change="""
        Keep the crew running and put the laptop to sleep overnight. In the morning, open the
        dashboard and check the pane reconnects by itself and the scheduled job kept running in the
        cloud.
    """,
)
@agentic.variant(
    "terminated-outside",
    change="""
        The operator terminates the crew's instance in the AWS console. The row, and `kirocrew cloud
        launch` afterwards, should say the instance is gone and what to do (today the CLI says "the
        saved instance is terminated — run `kirocrew cloud launch --new`.").
    """,
)
@agentic.variant(
    "stopped-past-token-lifetime",
    change="""
        Leave the crew stopped for more than a day, longer than its dashboard token lives (20h by
        default). After Start, the pane must reconnect with a fresh token, with no command run by
        the user.
    """,
)
def test_remote_cloud_lifecycle(tester):
    """Stop my cloud crew to save money, start it again, and pick up where I left off

    As the owner of a cloud crew, I want to stop it when I do not need it, start it again later, and
    find my chats, files, schedules and sign-in still there, so that I only pay for the hours I use
    it.
    """
    tester.play("""
        Start from a crew launched and signed in from this laptop. In its pane, send "Remember that
        my favourite colour is teal.", create a file in its workspace, and schedule a job that runs
        every 10 minutes and appends the time to a file.
    """)
    tester.play("""
        In Settings → Remote Crew → Your crews, press Stop on the crew. Read what it says about
        billing, then look at its pane and the status pill.
    """)
    tester.play("""
        Leave it stopped for at least 30 minutes. Meanwhile close the browser and restart the
        laptop's own Kiro Crew.
    """)
    tester.play("""
        Press Start on the crew's row. Wait until it says it is ready, then open its pane without
        typing any command.
    """)
    tester.play("""
        Ask the crew "What is my favourite colour?", check the file is still there, and look at what
        the scheduled job did while the crew was stopped.
    """)
    tester.play("""
        Press Disconnect, then Connect, on the crew's row, then send "Say hello." in the same chat.
    """)

    tester.check("""
        Stop says what keeps billing while the crew is stopped (its disk) and what stops (the
        instance hours).
    """)
    tester.check("""
        While stopped, the row, the pane and the status pill all say stopped; none of them says
        connected.
    """)
    tester.check("""
        Start brings the crew back within 5 minutes; the pane reconnects without a new token or a
        command, and the crew is still signed in.
    """)
    tester.check("""
        Chats, memory, workspace files and scheduled jobs survive the stop, and runs that were due
        while it was stopped are shown as missed, not silently dropped.
    """)
    tester.check("""
        Disconnect and Connect bring the pane back to the same chat, with no new sign-in.
    """)

    tester.look_for("""
        Today `kirocrew cloud stop` prints "Compute billing paused (EBS storage still bills).";
        compare with what the dashboard row says.
    """)
    tester.look_for("""
        Which local port and token the pane uses after Start, and whether a browser tab left open
        from before the stop recovers.
    """)
    tester.look_for("""
        Whether a turn that finishes on the crew raises a notification on the laptop while the user
        is in another tab.
    """)
