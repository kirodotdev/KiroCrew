"""Story cron-run-results-and-delivery, for an AI tester. It has no gate, so it only reports. README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic

from .presets import linux_and_mac


@agentic.story(
    priority="P0",
    sign_in="idc",
    preconditions={"kiro_cli": "signed-in"},
    operator_steps=[
        """
        Connect a test Slack workspace and a private test channel to Kiro Crew before the story,
        with the Kiro Crew app invited to the channel.
        """,
    ],
    known_issues="#15840 #23247 #2532 #3199",
)
@linux_and_mac
@agentic.budget(minutes=45)
@agentic.variant(
    "partly-blocked-run",
    change="""
        Create a job whose task needs two things, one allowed (list the files in ~/projects/demo)
        and one the safety policy refuses (for example a command that deletes ~/projects/demo). Run
        it. The history row must carry a "partly blocked" badge, not a red "Error", must say which
        call was refused, and the owner must get a notification about it.
    """,
    known_issues="#24617 #11573",
)
@agentic.variant(
    "command-output-then-silence",
    change="""
        Create a command job `echo ready` and run it, then change its command to `true` (no output)
        and run it again. After the second run the job's last result must be empty (not left as
        "ready", and not replaced by the word "ok").
    """,
    known_issues="#3199",
)
@agentic.variant(
    "silent-job-that-sent-a-message",
    change="""
        Create a job whose task is only "send me a message saying the backup is done", telling the
        agent to reply with no text. After the run, the history row must say that delivery was
        attempted via send_message and how many tool calls ran, instead of "no output".
    """,
    known_issues="#13423",
)
@agentic.variant(
    "image-in-slack-reply",
    change="""
        Create a job connected to the test Slack channel whose reply must include the image written
        as ![chart](/tmp/cron-test-chart.png), where that file is a small PNG the tester made
        beforehand. The image must arrive in Slack as an uploaded picture, not as the raw text of
        the Markdown.
    """,
    known_issues="#16851",
)
@agentic.variant(
    "timeout-alert",
    change="""
        Create a job with a 30-second time limit and a task that takes 3 minutes (for example "count
        slowly to 500, one number per line, with a pause between"). When it times out the dashboard
        bell must ring and an alert must be posted in the job's Slack channel, naming the job and
        the timeout.
    """,
    known_issues="#22094",
)
@agentic.variant(
    "transient-backend-error",
    change="""
        While a job's run is streaming a long answer, break the network for 10 seconds (switch Wi-Fi
        off and on, or block the model's address for that time) and then restore it. The turn must
        resume once and finish, with one result in the history, not two runs and not a failed run.
    """,
    known_issues="#4547",
)
def test_cron_run_results_and_delivery(tester):
    """A scheduled job tells me what it did, where I asked it to, and never shows me an old result
    for a new run

    As a user who sets up jobs from Slack and the dashboard, I want each run's result to land in the
    place I asked for, with a short honest summary in the history and a clear signal when something
    went wrong, so that I can trust the history instead of opening every run.
    """
    tester.play("""
        Before the story, make ~/projects/demo and sign Kiro Crew in. Open the dashboard, then in
        the test Slack channel start a thread with a message that mentions the Kiro Crew app: "Every
        minute, say the current time and how it differs from your last answer."
    """)
    tester.play("""
        Wait for two runs. Read the Slack thread and, on the dashboard, the job's run history.
    """)
    tester.play("""
        In the dashboard chat ask "Create a job that runs every 5 minutes and only sends me a short
        note that says hi, using send_message with no channel." Press Run now on it and watch the
        dashboard bell and the Slack channel.
    """)
    tester.play("""
        Create a job whose message is "Print the numbers 1 to 400, one per line, then end with the
        line: done, see https://example.com/report/42". Run it and open the history row.
    """)
    tester.play("""
        Create a job that says "If the file ~/projects/demo/slow.txt exists, wait 10 minutes;
        otherwise say ok", with a time limit of 1 minute. Run it once without the file. Then create
        the file, run it again, and read both history rows.
    """)

    tester.check("""
        Each run's result is posted in the same Slack thread that created the job and also shows in
        the dashboard history; the second run's text refers to the first run's time or answer.
    """)
    tester.check("""
        A send_message with no destination rings the dashboard bell only (a notification) and
        nothing is posted in Slack; the tool's reply says it was delivered to the notification, not
        to a channel.
    """)
    tester.check("""
        The history summary of the long output shows the first lines, then "...", then the end of
        the output with the URL or the outcome, not just the head.
    """)
    tester.check("""
        The run that timed out is marked as timed out or failed and its row shows no text from the
        earlier successful run.
    """)

    tester.look_for("""
        Whether the second run's reply is the same words as the first, which would mean it did not
        see the previous result.
    """)
    tester.look_for("Whether the bell count goes up once or more than once per run.")
    tester.look_for("How long after the run the Slack post appears.")
