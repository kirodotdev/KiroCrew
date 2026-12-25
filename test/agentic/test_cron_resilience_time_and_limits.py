"""Story cron-resilience-time-and-limits, for an AI tester. It has no gate, so it only reports. README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic


@agentic.story(
    priority="P1",
    sign_in="idc",
    preconditions={"kiro_cli": "signed-in"},
    operator_steps=[
        """
        For the time zone step, the tester changes the machine's time zone with the system's own
        tool (for example `timedatectl set-timezone Asia/Tokyo`, needs sudo) and changes it back
        afterwards.
        """,
    ],
    known_issues="#10233 #9888 #4674 #8330 #28123 #24409",
)
@agentic.machines("ubuntu-24.04-server")
@agentic.budget(minutes=50)
@agentic.variant(
    "dst-gap-day",
    change="""
        On a disposable machine, set the clock to the day the clocks go forward in Toronto (the
        second Sunday of March), a few minutes before 02:00. Make a job with `30 2 * * *` and the
        time zone America/Toronto. After 03:00 it must have run exactly once that day, with no
        double run and no skip.
    """,
    known_issues="#18450",
)
@agentic.variant(
    "slow-mcp-server-first-turn",
    change="""
        Needs the real Kiro backend. Add a Model Context Protocol server to the agent that takes
        about 20 seconds to start, then let a job (or a webhook) of that agent fire right after a
        gateway restart. The first turn of that run must have the server's tools available, not an
        empty tool list.
    """,
    machines=["ubuntu-24.04-desktop"],
    known_issues="#21591",
)
@agentic.variant(
    "critical-memory-postponed",
    change="""
        On a disposable machine, fill the memory until the dashboard reports memory as critical (use
        a test tool such as `stress-ng --vm 1 --vm-bytes 90%`), then let ok-1 reach its time. The
        run must be postponed, with the reason shown, and must run after memory is released.
    """,
    known_issues="#2432",
)
@agentic.variant(
    "windows-command-cron",
    change="""
        On Windows, create a job whose action is a command (not a message or a script) from the form
        or `kirocrew cron add`. It must be refused at create time with a message that says commands
        are not available on Windows and what to use instead, and nothing is saved.
    """,
    machines=["windows-11"],
    known_issues="#29366",
)
def test_cron_resilience_time_and_limits(tester):
    """My scheduled jobs survive a restart, a damaged file, an unwritable folder and a change of
    time zone

    As a user who relies on scheduled jobs overnight, I want one broken record, an unwritable
    folder, a restart, a skip day or a new time zone to affect only what is really broken, so that
    the rest of my jobs run on time and never twice.
    """
    tester.play("""
        Before the story, create three jobs from the Schedule page - ok-1 and ok-2, both every
        minute with the message "say hi", and notify-job, a script job every minute whose script
        calls `ctx.notify("hello from notify-job")`. Wait until each has run once.
    """)
    tester.play("""
        Stop the gateway with `kirocrew stop --port 5476` and start it again the way the installer
        said. Wait 2 minutes and read notify-job's history and the dashboard's inbox.
    """)
    tester.play("""
        Stop the gateway. Open the data home's crons file in an editor and make one job's name a
        number (`"name": 123`) instead of text. Start the gateway, wait 2 minutes, then request `GET
        /api/crons` from a terminal with your own dashboard token and read the status and the body.
    """)
    tester.play("""
        Stop the gateway, make the cron history folder in the data home read-only (`chmod 555` on
        the folder), and start it again. Wait 2 minutes, read the logs and the Schedule page, then
        give the folder write permission back.
    """)
    tester.play("""
        Edit the gateway's config so no `timezone` is set. Create a job "09:00 every day, say good
        morning" and leave its time zone empty. Read the zone the job shows. Change the machine's
        time zone 9 hours east (for example to Asia/Tokyo) and wait 2 minutes, read the job's next
        run and its history, then change the zone 9 hours west of the start (for example to
        America/Los_Angeles) and read them again.
    """)
    tester.play("""
        Set a skip date on ok-1 so that it skips today (use the form's skip-dates box), and note the
        exact time the skip ends. Wait until that time passes (on a disposable machine the operator
        may set the clock to a few minutes before the day ends, and sets it back afterwards) and
        watch ok-1 and ok-2 on the Schedule page.
    """)

    tester.check("""
        notify-job runs after the restart, and its message is delivered to the dashboard with no 403
        or permission error in the logs.
    """)
    tester.check("""
        With the damaged record, the gateway starts, ok-1, ok-2 and notify-job are still listed and
        still run, and the damaged one is reported in the logs.
    """)
    tester.check("""
        `GET /api/crons` answers 200 with the good jobs listed and does not return a 500 because of
        the damaged record.
    """)
    tester.check("""
        With the history folder unwritable, the gateway starts, jobs still fire, and a warning names
        the folder. Once permission is back, history is written again.
    """)
    tester.check("""
        A job with no time zone uses the machine's zone (`local`) and follows it when the zone
        changes. Moving east does not run the 09:00 job again to catch up, and moving west does not
        run it a second time on the same day.
    """)
    tester.check("""
        After the skip ends, ok-1 runs at the next poll, and ok-2 and the other jobs were not
        delayed or paused by the skip.
    """)

    tester.look_for("""
        Whether the dashboard says the damaged job's name or only that something was skipped.
    """)
    tester.look_for("How many seconds after a restart the first run fires.")
