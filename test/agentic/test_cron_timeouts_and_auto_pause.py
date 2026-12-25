"""Story cron-timeouts-and-auto-pause, for an AI tester. It has no gate, so it only reports. README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic

from .presets import linux_and_mac


@agentic.story(
    priority="P0",
    sign_in="idc",
    preconditions={"kiro_cli": "signed-in"},
    known_issues="#21496 #3812 #15891 #15524 #22642 #22875",
)
@linux_and_mac
@agentic.budget(minutes=60)
@agentic.variant(
    "long-timeout-not-reaped",
    change="""
        Create a job with a time limit of 7200 seconds and a task that runs for 1 hour (for example
        "Run sleep 3500 and then say done"). At 30 minutes the run must still be running, and it
        must finish normally after 1 hour, not be stopped as a stale run at 30 minutes.
    """,
    known_issues="#3148",
)
@agentic.variant(
    "busy-pool-queue-wait",
    change="""
        Create more jobs than the cron pool has slots (start 10 jobs at the same minute, each
        running for 3 minutes, with a 2-minute time limit counted from the start). Jobs waiting for
        a slot must not be marked timed out before they ran, no "CronQueueTimeout" error may appear
        in a history row of a job that never started, and a one-shot job that did not get a slot
        must still be there afterwards.
    """,
    known_issues="#4400",
)
@agentic.variant(
    "delivery-keeps-failing",
    change="""
        Create a job that posts its result to a Slack channel, then remove the Kiro Crew app from
        that channel so every delivery fails. After the default number of failed deliveries the job
        must pause itself and the Schedule page must say the delivery was the reason.
    """,
    machines=["ubuntu-24.04-desktop"],
    known_issues="#2721",
)
@agentic.variant(
    "denied-tool-counts-as-failure",
    change="""
        Create a job whose only action is a command the policy refuses. Run it until the failure
        count reaches its limit: each refused run must count as failed. Then change the job's
        message to something harmless and run it once: the failure counter must reset to zero and
        the job must not pause.
    """,
    known_issues="#2666 #3446",
)
@agentic.variant(
    "pause-and-resume-mid-run",
    change="""
        While a job is in the middle of a run (message "Run sleep 120 and say done"), pause it and
        resume it before the run ends. The job must show as resumed (not paused) when the run
        finishes, and its next run time must still be there.
    """,
    known_issues="#19909",
)
@agentic.variant(
    "failed-one-shots-are-kept",
    change="""
        Create one one-shot job that fails (message "Run the command false and report failure") and
        a second one-shot job with a 1-second time limit. After both have run, each must still be
        listed, disabled, with its failure or timeout visible, and neither may fire again.
    """,
    known_issues="#18653 #19407",
)
def test_cron_timeouts_and_auto_pause(tester):
    """A job that hangs or keeps failing is stopped, says so, and does not hold up the jobs next to
    it

    As a user with several jobs on one machine, I want a job that hangs to be stopped at its time
    limit and a job that keeps failing to pause itself in a way I can see and change, so that one
    bad job never starves the others or silently stops without telling me.
    """
    tester.play("""
        Before the story, make ~/projects/demo and sign Kiro Crew in. Open the Schedule page and
        make sure no job is listed.
    """)
    tester.play("""
        Create a job with a time limit of 60 seconds and the message "Run the command sleep 300 and
        then say done." Press Run now and wait 2 minutes. Open the job's history and its Executions
        view.
    """)
    tester.play("""
        Create two jobs: a "hanger" (message "Run sleep 3000", time limit 2 minutes, every 5
        minutes) and a "fast" job (message "Say ok", every minute). Leave both alone for 12 minutes
        and watch the Schedule page.
    """)
    tester.play("""
        Let the hanger hit its deadline until it has failed 5 times (the default limit) and read the
        Schedule page and the job's history.
    """)
    tester.play("""
        Run `kirocrew cron add --help` and create a failing job from the terminal with the flag that
        turns auto-pause off (`--auto-pause-after 0`), with a message that always fails (for example
        a command job `false`) every minute. After 6 failures read the Schedule page. Then open the
        job's edit form, set "pause after failures" to 2, save, and wait for 2 more failures.
    """)

    tester.check("""
        The 60-second job is stopped at about 60 seconds, its history row says it timed out, and the
        Executions view shows the run's real duration (about a minute), not "…" or a blank.
    """)
    tester.check("""
        The fast job keeps firing every minute for the whole 12 minutes, and the hanger is stopped
        at its 2-minute deadline each time instead of running on.
    """)
    tester.check("""
        After the 5th deadline the hanger is paused automatically and the Schedule page says it was
        paused after repeated time-outs.
    """)
    tester.check("""
        With auto-pause off the failing job is never paused and the Schedule page shows "backing
        off" with a real next-run time that gets later after each failure; with the limit set to 2
        it pauses after 2 failures.
    """)

    tester.look_for("Whether the Executions list shows a run as still running after its deadline.")
    tester.look_for("Whether the fast job ever skips a minute while the hanger is running.")
    tester.look_for("The back-off times shown for the failing job.")
