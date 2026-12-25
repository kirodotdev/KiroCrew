"""Story cron-schedule-page-forms-and-layout, for an AI tester. It has no gate, so it only reports. README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic

from .presets import linux


@agentic.story(
    priority="P1",
    sign_in="idc",
    preconditions={"kiro_cli": "signed-in"},
    known_issues="""
        #7249 #7485 #7488 #9597 #8644 #11861 #7637 #9646 #26041 #4086 #4097 #4296 #4148 #4375 #13955
        #21113 #21483 #22075 #24632
    """,
)
@linux
@agentic.budget(minutes=50)
@agentic.variant(
    "slack-quiet-before-threshold",
    change="""
        Connect a test Slack workspace and set always-fails to alert there. Failures 1 and 2 must
        post nothing to Slack and send no direct message, and failure 3 must post one alert that
        names the job and the 3 failures in a row.
    """,
    known_issues="#26041",
)
@agentic.variant(
    "roster-api-timeout",
    change="""
        Instead of blocking the agent-list request, make it hang for 30 seconds (throttle it in
        developer tools). The form must show a loading state and then an error with a retry, never
        "No matches".
    """,
    known_issues="#7637",
)
@agentic.variant(
    "very-long-traceback",
    change="""
        Make always-fails print a traceback of about 400 lines before exiting. The failed-run dialog
        must scroll inside the dialog for the whole text, with the buttons still visible.
    """,
    known_issues="#21113",
)
def test_cron_schedule_page_forms_and_layout(tester):
    """The Schedule page stays readable and honest - folders, the job form, retries, alerts and a
    narrow screen

    As a user with many scheduled jobs, I want the Schedule page's folders, form, failure alerts and
    table to behave on a small screen and when the data is slow or broken, so that I can organise
    and fix my jobs without hunting for hidden buttons or being told "no matches" when the real
    problem is an error.
    """
    tester.play("""
        Before the story, add a job named always-fails whose script exits with an error every time
        it runs, set to run every minute, and a few harmless jobs (every hour, "say hi"). Open the
        Schedule page in a browser.
    """)
    tester.play("""
        On the Schedule page create 5 folders as fast as you can and rename one of them while the
        page is refreshing (it refreshes every few seconds).
    """)
    tester.play("""
        Press New job and read the form for a job whose message says "check every minute whether the
        build is finished". Save a job with the schedule `0 9,17 * * *`, then reopen it with Edit.
        Create another job whose "Chat" option is on and pick the Apps folder for its chat tab; wait
        for its first run.
    """)
    tester.play("""
        With the browser's developer tools, make the request that loads the list of agents and Bots
        fail (block that request), then open New job and open "Runs as".
    """)
    tester.play("""
        Add a job named flaky with a script that fails the first time and succeeds on the retry,
        with a retry enabled. After its run, read the run's row in the job's History and in the
        table, then wait for the next run and read both again.
    """)
    tester.play("""
        Ask the agent to change always-fails so it alerts after 3 failures in a row
        ("alert_after_failures 3"). Watch the bell for its first 3 failures. Then ask for 0
        failures.
    """)
    tester.play("""
        Make the browser window 390 px wide. Drag the edge of two table columns, reload the page,
        and read the widths. Press Delete on one job (do not confirm), read what the armed button
        says, then delete two jobs one after the other in quick succession.
    """)
    tester.play("""
        Open the History of always-fails and press its failed run to open the dialog. Switch to dark
        mode and read the status badges. Make a job's Running badge visible in a narrow column. Then
        create an empty folder, press its chip and choose Rename.
    """)

    tester.check("""
        Rapid folder creation and renaming never leaves a half-written or garbled name; every folder
        can be renamed afterwards.
    """)
    tester.check("""
        A polling-type message ("check every minute") makes the form suggest the cheaper script or
        minimal mode instead of a full agent run.
    """)
    tester.check("""
        A job saved with `0 9,17 * * *` reopens in cron mode with the same expression, not in a
        simple "every N" mode.
    """)
    tester.check("A persistent job's chat tab is filed in the folder chosen in the form.")
    tester.check("""
        When the list of agents fails to load, the form shows an error with a way to retry, not an
        empty list that says "No matches".
    """)
    tester.check("""
        A run that succeeded after a retry shows the retry count for that run only, and the next run
        starts again from zero.
    """)
    tester.check("""
        Failures 1 and 2 of always-fails show only in the bell, and the bell title names the streak
        and the threshold (for example "2 of 3 in a row"). The third failure sends the alert, and a
        threshold of 0 is refused with a message.
    """)
    tester.check("""
        At 390 px the job's preview is readable, the Actions column stays pinned on the right, the
        armed Delete button says what it will delete, widths stay after a reload, and both deleted
        rows are disabled until the deletes finish.
    """)
    tester.check("""
        The failed-run dialog scrolls to the full height of a long traceback, badges are readable in
        dark mode, and the Running badge is not clipped.
    """)
    tester.check("""
        Renaming an empty folder from its chip keeps the editor open and gives the focus back to the
        page when finished.
    """)

    tester.look_for("""
        How often the page refreshes and whether it moves the row you are working on.
    """)
    tester.look_for("""
        Whether the retry count or the failure streak is also shown in the job's own page.
    """)
