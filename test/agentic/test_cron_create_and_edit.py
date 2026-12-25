"""Story cron-create-and-edit, for an AI tester. It has no gate, so it only reports. README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic

from .presets import linux_and_mac


@agentic.story(
    priority="P0",
    sign_in="idc",
    known_issues="#8769 #10208 #2002 #12917 #19555 #3829 #5800 #5803",
)
@linux_and_mac
@agentic.budget(minutes=45)
@agentic.variant(
    "restart-keeps-job-firing",
    change="""
        Create a recurring job that runs every 2 minutes. Stop the gateway the way the dashboard
        offers and start it again, then wait for 2 intervals without opening the job. The job must
        still be listed and must fire after the restart, and the history must show a run that
        started after the restart.
    """,
    known_issues="#11325",
)
@agentic.variant(
    "corrupt-job-store",
    change="""
        Stop Kiro Crew, overwrite ~/.kiro/crew/crons.json with the text "not json {", and start it
        again. The gateway must come up with an empty Schedule page, and a file named like
        crons.json.corrupt-<UTC time> must sit next to the store with the damaged text, so nothing
        is lost.
    """,
    known_issues="#16979",
)
@agentic.variant(
    "delete-by-every-route",
    change="""
        Create four jobs and delete one by each route: the dashboard, the agent (ask in chat "delete
        the cron called X"), `kirocrew cron remove <id>`, and a Slack message to the connected test
        workspace asking the agent to delete it. Each route must remove the job, write a
        `cron.remove` entry to the event log, and delete that job's history file.
    """,
    machines=["ubuntu-24.04-desktop"],
    known_issues="#5405 #5428 #19010",
)
@agentic.variant(
    "cancel-one-shot-before-fire",
    change="""
        Create a one-shot job that fires in 3 minutes. Cancel it from the job's menu once while it
        is still waiting and once (a second job) as it starts to run. The job must show as parked or
        cancelled, must not run on the next tick, and must not fire again later.
    """,
    known_issues="#25130 #19018",
)
@agentic.variant(
    "command-job-from-terminal",
    change="""
        Run `kirocrew cron add --command 'echo hi' --every 3600 --name hello-cmd` (or the nearest
        flags from `--help`). The Schedule page must list it as a command job (no agent or model
        shown), and Run now must produce a run whose result contains "hi".
    """,
    machines=["al2023", "macos-arm64"],
    known_issues="#13001 #15253",
)
@agentic.variant(
    "change-agent-then-reset",
    change="""
        Open a job, change its agent to a second agent that exists, save, and press Run now: the run
        must use the new agent. Then run `kirocrew cron update <id> --agent ""` with the job's real
        id; the job must go back to the default agent, and the next run must use it.
    """,
    known_issues="#17701",
)
@agentic.variant(
    "unusual-model-names",
    change="""
        Create one job with the model text `ollama/qwen3:8b` and another with `gpt-x[high]`. Both
        must be accepted and saved, listed with exactly that model text, and neither may be rejected
        as an unknown model at save time.
    """,
    known_issues="#19275 #17892",
)
@agentic.variant(
    "minimal-context",
    change="""
        Create an agent job with "minimal context" turned on (or `minimal_context: true` through the
        agent) and a message that asks the run to list any memory notes, lessons and skills it was
        given. The run's reply must say it has none, while the same message with minimal context off
        must list some.
    """,
)
def test_cron_create_and_edit(tester):
    """I create, rename, move, run, cancel and delete scheduled jobs and nothing about them changes
    behind my back

    As a user who keeps a handful of scheduled jobs, I want to edit, group, run, cancel and delete
    them from the dashboard, the terminal and the agent without a job changing its schedule, losing
    its folder or surviving its deletion, so that the Schedule page can be trusted as the single
    list of what will run.
    """
    tester.play("""
        Before the story, make the folder ~/projects/demo and sign Kiro Crew in. Open the dashboard
        on the Schedule page and make sure it lists no jobs.
    """)
    tester.play("""
        In a terminal run `kirocrew cron add --every 5400 --name ninety-minute-check --message "Say
        the time in one line."` (or the closest flags `kirocrew cron add --help` shows). Open the
        new job on the Schedule page and read how often it repeats.
    """)
    tester.play("""
        In the job's edit form change only the name to "ninety-minute-check-2" and save. Read the
        repeat on the Schedule page again and in the output of `kirocrew cron list`.
    """)
    tester.play("""
        Press Run now on the job and, as soon as the run appears, press Cancel. Then open the job's
        history.
    """)
    tester.play("""
        Create a second job whose message is 20,000 characters long (paste a text file of that
        size), save it, and open it again.
    """)
    tester.play("""
        Create a folder named "Daily" on the Schedule page, drag the second job into it, reload the
        page, then move the job into the folder it is already in.
    """)
    tester.play("""
        Delete the second job from the dashboard and read the Schedule page and the event log (the
        dashboard's Security or Activity view, whichever lists `cron.remove`).
    """)

    tester.check("""
        The job still repeats every 90 minutes after the rename: the Schedule page and `kirocrew
        cron list` both show "every 90m", never 1 h, 2 h or 5 m.
    """)
    tester.check("""
        Run now starts a run without a "not found" error, and Cancel stops it at once without a
        "conflict" or 409 message; the history row for that run says "cancelled".
    """)
    tester.check("""
        The 20,000-character message is accepted and shows in full when the job is opened again (the
        limit is 50,000).
    """)
    tester.check("""
        The "Daily" folder is still there after the reload with the job inside it, and moving a job
        into the folder it is already in changes nothing.
    """)
    tester.check("""
        After the delete the job is gone from the list, the event log has a `cron.remove` entry for
        it, and its history file no longer exists in ~/.kiro/crew/.
    """)

    tester.look_for("""
        Whether the repeat is ever shown in seconds or in a unit other than the one the user typed.
    """)
    tester.look_for("""
        Whether the error text for a cancelled run mentions anything other than the cancel.
    """)
    tester.look_for("How long Cancel takes to show on the history row.")
