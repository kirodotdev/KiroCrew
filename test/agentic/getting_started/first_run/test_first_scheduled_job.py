"""Story firstrun-first-scheduled-job, for an AI tester. ../../README.md says how to read it."""

from kiroagentic import agentic


@agentic.story(priority="P1", preconditions={"machine": "crew-signed-in"})
@agentic.variant(
    "ask-the-agent",
    change="""
        Do not use the form, and leave out the check on it. Ask in a chat "Make a job with a strict
        schedule. Every day at <the time in 5 minutes>, list the files in ~/projects/demo and say in
        one line what each is for." The Schedule page must show the job with that time.
    """,
)
@agentic.variant(
    "from-a-template",
    change="""
        While there is no job yet, press "Browse all templates" on the Schedule page and pick one.
        The form must open with the template's text. Then put the message, the time and "Strict
        schedule" of the main story into it, turn "Silent mode" off, and go on.
    """,
    known_issues="#409 #351",
)
def test_firstrun_first_scheduled_job(tester):
    """My first scheduled job runs while I am away, and I can see what it did

    As a new user who wants Kiro Crew to keep working when I am not at my desk, I want to set up my
    first scheduled job in plain words and come back to its result, so that my first hour ends with
    work done without me.
    """
    tester.play("""
        Make a small folder ~/projects/demo with a README and two text files. Finish the first-run
        screens and open the Schedule page.
    """)
    tester.play("""
        Add a job that runs every day, 5 minutes from now, with the message "List the files in
        ~/projects/demo and say in one line what each is for." Turn on "Strict schedule", because a
        daily job may start up to 59 minutes after its time without it. Save it.
    """)
    tester.play("""
        Close the browser tab. The gateway, or the desktop app, stays open. Wait 10 minutes.
    """)
    tester.play(
        "Open the dashboard again. Look at the bell, then find the job's run and its result."
    )
    tester.play("Pause the job, read its row on the Schedule page, and resume it.")

    tester.check("The form takes a daily time without cron syntax and names its time zone.")
    tester.check("After the save the list shows the next run at the time that the user chose.")
    tester.check("""
        The job starts within 1 minute of its time while no dashboard is open, and its result names
        the three files.
    """)
    tester.check("The bell has a note about the run, and the job's history has one row for it.")
    tester.check("A paused job shows as paused, and after resuming it has a next run again.")

    tester.look_for("Whether a first-run screen speaks of schedules, and what example it gives.")
    tester.look_for("Whether the page says what must stay on for the job to run.")
