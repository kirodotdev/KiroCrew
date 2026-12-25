"""Story cron-cli-and-api-checks, for an AI tester. It has no gate, so it only reports. README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic


@agentic.story(
    priority="P1",
    sign_in="idc",
    preconditions={"kiro_cli": "signed-in"},
    known_issues="""
        #17683 #15783 #25281 #26012 #16081 #10951 #19106 #26278 #25698 #25990 #10664 #11182 #4014
        #4289 #6730 #24251
    """,
)
@agentic.machines("ubuntu-24.04-server")
@agentic.budget(minutes=45)
@agentic.variant(
    "slack-app-home-zone",
    change="""
        With a test Slack workspace connected, open Slack's App Home for job-seoul after step 3. The
        job's time there must show Asia/Seoul too, not the machine's zone.
    """,
    machines=["ubuntu-24.04-desktop"],
    known_issues="#10951 #19106",
)
@agentic.variant(
    "save-failure",
    change="""
        Make the crons file in the data home read-only (`chmod 444` on it), then pause a job and
        edit another job's message from the dashboard. Each save must fail with an error shown in
        the dashboard and the terminal, and both jobs must be unchanged after the file is made
        writable again.
    """,
    known_issues="#21482",
)
@agentic.variant(
    "mcp-client-refusal",
    change="""
        From an MCP client connected to the gateway, call a cron tool in a way the gateway refuses
        (for example `cron_remove` for a job the client does not own). The tool result must have
        `isError: true` and the refusal text, not a successful empty result.
    """,
    known_issues="#12573",
)
@agentic.variant(
    "doctor-reports",
    change="""
        Pause one job, edit the deployed script file of a script job on disk after it was created,
        and set a job to use a deprecated agent alias. `kirocrew doctor` must report all three, each
        with the job's name.
    """,
    known_issues="#5272 #8765 #10316",
)
@agentic.variant(
    "restore-broken-cron-json",
    change="""
        Save a backup the way the docs describe, then damage the cron JSON inside the archive, and
        run `kirocrew restore broken-backup.tar.gz --mode merge` (the damaged archive's file name).
        The command must print a warning naming the broken cron data and still restore everything
        else.
    """,
    known_issues="#3353",
)
def test_cron_cli_and_api_checks(tester):
    """I manage scheduled jobs from the terminal and the local API, and every bad request fails
    loudly and leaves my jobs alone

    As a power user who scripts Kiro Crew, I want `kirocrew cron` and the dashboard's local API to
    give clear exit codes and errors, show times in the job's own time zone, and never half-save a
    job, so that my scripts can trust what they read and a bad call can never corrupt my schedule.
    """
    tester.play("""
        Before the story, open a terminal on the machine running Kiro Crew and a dashboard in a
        browser. Run `kirocrew cron list` and note it is empty, or note the jobs already there. Use
        only the test machine's own jobs.
    """)
    tester.play("""
        Run `kirocrew cron add --managed-by k1 --name k1-job --every 1h --message "say hi"` (use the
        flags `kirocrew cron add --help` shows), then run the same command a second time and print
        the exit code with `echo $?`. Run `kirocrew cron list`, then `kirocrew cron remove
        --managed-by k1`, then `kirocrew cron list` again.
    """)
    tester.play("""
        Run each of these and print the exit code after each one - `kirocrew cron pause badid`,
        `kirocrew cron remove nope`, `kirocrew cron update k1-job --channel no-such-channel` (add
        k1-job again first, without --managed-by), `kirocrew cron update k1-job` with no change
        asked for, and `kirocrew cron update missing-id --name x`. Then add a job whose schedule can
        never fire, `0 0 31 2 *`, and watch the gateway log or the terminal for 2 minutes. Change
        its schedule to another impossible one and watch again.
    """)
    tester.play("""
        Create a job `job-seoul` with the time zone Asia/Seoul at 09:00 every day (through the
        agent, "every day at 09:00 Seoul time, say good morning"). In chat ask the agent to list
        your scheduled jobs, run `kirocrew cron list`, and read the job's time on the Schedule page.
        Then ask the agent to schedule a one-time job "in 3 days" and another "in 2 weeks" and read
        the next-run time of each.
    """)
    tester.play("""
        Create two more jobs, job-x and job-y. Delete job-x from the Schedule page, then run
        `kirocrew cron remove-all`. Run `kirocrew cron remove-all` once more when nothing is left.
    """)
    tester.play("""
        Create a one-shot job `once-a` for 1 hour from now. On the Schedule page edit only its
        message and save, and read its run time. Then give a job a channel override, clear the
        override, reload the page, and read it again. Open another job, switch its persistent
        session off in the edit dialog, save, and reopen it.
    """)
    tester.play("""
        In a terminal, with your own dashboard token (copied from the address bar's link, never
        shared), send these - `PATCH /api/crons/k1-job` (use the job's real id) with a body that is
        a JSON list, with a name of 10,000 characters, with a numeric name, and with a bare scalar
        like `7`. Then request `GET /api/crons/history?offset=-3&limit=-1`.
    """)

    tester.check("""
        The second `kirocrew cron add --managed-by k1` exits 1 and writes nothing, so the list holds
        one k1-job, and `kirocrew cron remove --managed-by k1` removes it.
    """)
    tester.check("""
        Every command in the bad-input step prints an error on stderr and exits 1, and `cron update
        k1-job` with nothing to change says there is nothing to change.
    """)
    tester.check("""
        An impossible schedule warns once in plain words with no traceback, does not repeat the
        warning on every poll, and warns again after the schedule is changed.
    """)
    tester.check("""
        The agent's list, `kirocrew cron list` and the Schedule page all show job-seoul in
        Asia/Seoul time and name that zone.
    """)
    tester.check("""
        Both the 3-day and the 2-week one-time jobs are accepted, show the correct next-run date,
        and the jobs fire then (check the date only; no waiting).
    """)
    tester.check("""
        The first `remove-all` lists exactly the jobs it really deleted, and the second one says no
        jobs were removed.
    """)
    tester.check("Editing a one-shot job's message leaves its run time unchanged.")
    tester.check("""
        A cleared channel override is still cleared after a reload, and a job saved with persistent
        session off still has it off when reopened.
    """)
    tester.check("""
        Every bad PATCH body is answered with 400 and a message, and the job is unchanged.
    """)
    tester.check("""
        The history request with negative numbers returns a page clamped to valid values (no error,
        no negative skip).
    """)

    tester.look_for("""
        Whether the exit code is 1 for every error, or some commands exit 0 after printing an error.
    """)
    tester.look_for("Whether Slack's App Home also shows the zone (see the variant).")
