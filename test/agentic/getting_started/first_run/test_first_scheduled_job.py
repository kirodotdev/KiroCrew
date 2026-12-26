"""Story firstrun-first-scheduled-job, for an AI tester. It has no gate, so it only reports. ../../README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic

from ...presets import linux_mac_and_windows


@agentic.story(
    priority="P1",
    sign_in="idc",
    known_issues="#7412 #8952",
    also={"tier": "nightly", "persona": "new-user"},
)
@linux_mac_and_windows
@agentic.budget(minutes=30)
@agentic.variant(
    "ask-the-agent",
    change="""
        Instead of the Schedule page, ask the first chat "Every day at <5 minutes from now>, exactly
        on time, list the files in ~/projects/demo that changed today and summarise them in three
        lines." The agent must create the job (or say exactly where to), and the Schedule page must
        show it with the same time and folder, marked as strict; the run must then happen as in the
        main story.
    """,
)
@agentic.variant(
    "laptop-asleep-at-run-time",
    change="""
        Put the Mac to sleep 2 minutes before the job's time and wake it 5 minutes later. The run
        must start by itself within 2 minutes after waking, and the history must show it once. Then
        move the job's time forward and do the same with a sleep of 30 minutes. A time that the
        computer slept through for more than about 10 minutes is not caught up: the Schedule page
        must show the next run a day later, and must never show the time it slept through as run.
        Report whether the dashboard says that a run was missed.
    """,
    machines=["macos-arm64"],
    known_issues="#750",
)
@agentic.variant(
    "desktop-app-quit",
    change="""
        Use the desktop app, and quit it fully (the tray icon's Quit on Windows, Cmd+Q on macOS)
        right after creating the job. Quitting must say that scheduled jobs will not run while the
        app is closed, or the job must still run. When the app is reopened after the job's time, the
        Schedule page must say whether it ran.
    """,
    machines=["windows-11", "macos-arm64"],
)
@agentic.variant(
    "skip-date-in-local-zone",
    change="""
        Set the machine's time zone to America/Los_Angeles (not UTC). After 9:00 local time, ask in
        a chat "Every day at 9:00, exactly on time, say good morning. Skip tomorrow." (the job form
        has no field for skip dates). The job list must show the job's own time zone, the Next run
        must show 9:00 in that zone and jump over the skip date to the day after, and the job must
        fire at 9:00 local time on the first day it is due.
    """,
    machines=["ubuntu-24.04-desktop", "macos-arm64"],
    known_issues="#10951 #24409",
    also={"tier": "manual"},
)
@agentic.variant(
    "ask-agent-for-timed-job-with-zone",
    change="""
        In the first chat ask "Every day at 9am Los Angeles time, list the files in ~/projects/demo
        and summarise them." The agent must create the job with the time and the zone
        "America/Los_Angeles" (even when the machine is in a different zone), and the Schedule page
        must show a next run at 9:00 in Los Angeles time (and the same moment in the machine's own
        zone).
    """,
    machines=["ubuntu-24.04-desktop", "macos-arm64"],
    known_issues="#15092",
    also={"tier": "manual"},
)
@agentic.variant(
    "every-ten-minutes-on-the-mark",
    change="""
        Create a job with the cron expression `*/10 * * * *` and watch the job's history for 40
        minutes. Every run must start on the exact marks :00, :10, :20, :30 and :40, with no more
        than a few seconds of drift, never later in the minute or on a different minute.
    """,
    machines=["ubuntu-24.04-desktop", "macos-arm64"],
    known_issues="#10921 #11325",
    also={"tier": "manual"},
)
@agentic.variant(
    "weekly-day-label",
    change="""
        Create a job that runs every Monday at 09:00. The Schedule page must show the day with the
        time, like "Weekly on Mon · 9:00 AM", in the dashboard's language, and the day name must
        follow the language setting when you switch the dashboard's language and reload.
    """,
    machines=["ubuntu-24.04-desktop", "macos-arm64"],
    known_issues="#6803",
    also={"tier": "manual"},
)
@agentic.variant(
    "strict-versus-jittered",
    change="""
        Create two jobs with the cron expression `0 * * * *`, one with the default settings and one
        with "Strict schedule" turned on (`strict_schedule`). Watch both for 3 hours. The default
        job must start within 0 to 5 minutes after the hour, and the strict job must start exactly
        on the hour, and the Schedule page must say which of the two is strict.
    """,
    machines=["ubuntu-24.04-desktop", "macos-arm64"],
    also={"tier": "manual"},
)
@agentic.variant(
    "daily-job-across-mac-sleep",
    change="""
        Create a daily job for 3 minutes from now with the default settings. When its time comes,
        the Schedule page shows it as Waiting, with "Starts by" and a time up to 59 minutes later.
        Close the lid so the Mac sleeps before that time, and open it again after it. The job must
        run right after the Mac wakes (the jitter must end on the wall clock, not on time spent
        asleep) and the history must show the run once.
    """,
    machines=["macos-arm64"],
    known_issues="#15896",
    also={"tier": "manual"},
)
@agentic.variant(
    "default-agent-when-none-chosen",
    change="""
        Set a second agent as the default in Customize → Custom agents (New sessions use), then
        create a job without choosing an agent. Run it. The run must use that default agent, and the
        job's page must name it (not a blank or the first agent in the list).
    """,
    machines=["ubuntu-24.04-desktop", "macos-arm64"],
    known_issues="#5706 #25290",
    also={"tier": "manual"},
)
@agentic.variant(
    "run-again-after-crashed-run",
    change="""
        Start a run and kill the gateway process while it is running, then start Kiro Crew again. On
        the job, press Run now. It must start a new run and never answer that the job is "already
        running" (409); the crashed run must show in the history as Cancelled, with a line that says
        it was interrupted.
    """,
    machines=["ubuntu-24.04-desktop", "macos-arm64"],
    known_issues="#12866",
    also={"tier": "manual"},
)
@agentic.variant(
    "template-gallery",
    change="""
        With no jobs, open the Schedule page: it must show empty-state cards, and clicking a card
        must open the new-job form already filled in with that card's text. Then press Browse all
        templates (once a job exists, it is in the menu beside Add Job): a gallery of templates,
        grouped by category, must appear, and picking a template must fill the form the same way.
    """,
    machines=["ubuntu-24.04-desktop", "macos-arm64"],
    known_issues="#409 #351",
    also={"tier": "manual"},
)
@agentic.variant(
    "three-runs-of-a-persistent-job",
    change="""
        Create a persistent job that runs every 2 minutes with a message of a few paragraphs (more
        than 500 characters) and let it run 3 times. The job's history must list 3 rows, each with
        its own date and time, and the job's chat tab must hold the whole message once, at the first
        run, and at the next runs a line that says it is unchanged.
    """,
    machines=["ubuntu-24.04-desktop", "macos-arm64"],
    known_issues="#7952 #8096",
    also={"tier": "manual"},
)
@agentic.variant(
    "project-folder-with-steering",
    change="""
        Make ~/projects/demo a repo with a .kiro/steering folder holding a rule "Always end answers
        with the word PINEAPPLE" and an AGENTS.md saying "Call me Captain". The job form has no
        field for a project folder, so create the job in a terminal with `kirocrew cron add`: the
        name greet, the message "Greet me and say your working directory", `--every 120` and
        `--project-path ~/projects/demo`. On every fire the session must run in ~/projects/demo and
        follow both files (PINEAPPLE at the end, the name Captain). A job without a project folder
        must follow neither.
    """,
    machines=["ubuntu-24.04-desktop", "macos-arm64"],
    known_issues="#29564",
    also={"tier": "manual"},
)
@agentic.variant(
    "result-footer-with-cost",
    change="""
        With Kiro Crew signed in and a real model, run a job once and open its result in the job's
        chat. The footer under the result must show the time the run took, the credits it used and
        the model's name.
    """,
    machines=["ubuntu-24.04-desktop", "macos-arm64"],
    known_issues="#15784",
    also={"tier": "manual"},
)
def test_firstrun_first_scheduled_job(tester):
    """My first scheduled job runs while I am away, and I can see what it did

    As a new user who wants Kiro Crew to keep working when I am not at my desk, I want to set up my
    first scheduled job in plain words and come back to its result, so that my first hour ends with
    work done without me, not with a cron expression or a job that never ran.
    """
    tester.play("""
        Before the story, give the user a small project folder at ~/projects/demo with a README and
        two text files, and sign Kiro Crew in. The first-run screens are not finished yet.
    """)
    tester.play("""
        Open the dashboard and go through the first-run screens. When one offers a schedule, read
        it; otherwise finish them and open the Schedule page.
    """)
    tester.play("""
        Create a job, in the words the screen invites, that runs 5 minutes from now and every day
        after at that time - "List the files in ~/projects/demo that changed today and summarise
        them in three lines." Turn on Strict schedule, because a daily job starts up to 59 minutes
        after its time without it. Leave the other choices at their defaults, and read the next run
        time it shows.
    """)
    tester.play("""
        Close the dashboard tab (and, for the desktop app, its window, without quitting the app).
        Wait 10 minutes.
    """)
    tester.play("""
        Open the dashboard again. Find the job's run, read its result, and check where the dashboard
        told you it had run.
    """)
    tester.play("""
        Change the job to run every hour, then pause it, and read what the Schedule page says about
        the next run.
    """)

    tester.check("""
        Creating the job needs no cron syntax - plain words or a time picker. The form names the
        time zone that it reads the time in, and the next run time shows in the list once the job is
        saved.
    """)
    tester.check("""
        The job runs within 1 minute of its time with the dashboard closed, reads the project folder
        the user named, and its result is listed on the Schedule page and in the job's history.
    """)
    tester.check("""
        The user is told the job ran (a notification, or the dashboard's inbox) without opening the
        job.
    """)
    tester.check("""
        A run that failed says why in plain words and offers to run it again now (rubric M1, M2).
    """)
    tester.check("""
        Pausing takes effect at once, the next run time disappears, and resuming brings it back.
    """)

    tester.look_for("""
        Whether the first-run screens offer a scheduled job at all, and what example they suggest.
    """)
    tester.look_for("""
        Whether the dashboard says, before the user leaves, what has to stay running for the job to
        run (the gateway, the app, the computer awake).
    """)
    tester.look_for("Credits a single run of the job costs, if the dashboard shows it.")
