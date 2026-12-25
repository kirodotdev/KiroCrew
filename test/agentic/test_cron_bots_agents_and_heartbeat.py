"""Story cron-bots-agents-and-heartbeat, for an AI tester. It has no gate, so it only reports. README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic

from .presets import linux


@agentic.story(
    priority="P1",
    sign_in="idc",
    preconditions={"kiro_cli": "signed-in"},
    known_issues="#22055 #19169 #18159 #22136 #23150 #21172 #26312 #24224 #1195 #206",
)
@linux
@agentic.budget(minutes=40)
@agentic.variant(
    "unreadable-heartbeat-file",
    change="""
        Make HEARTBEAT.md unreadable (`chmod 000` on the file) and press "Run heartbeat now". The
        heartbeat must treat the file as absent and still tick, with no crash and no error that
        stops later ticks.
    """,
    known_issues="#26312 #24224",
)
@agentic.variant(
    "slack-asks-for-privileged-agent",
    change="""
        From a chat that is a Slack thread of a test workspace (connected in advance), ask the agent
        to add a job that runs as a privileged agent, one the chat is not allowed to use (the agent
        list marks it). The request must be refused with a reason, and no job is created.
    """,
    known_issues="#9049",
)
def test_cron_bots_agents_and_heartbeat(tester):
    """My Bot runs scheduled jobs with its own memory, and its heartbeat keeps ticking

    As a user with a Bot (a crew member with its own memory), I want scheduled jobs to run as that
    Bot, be labelled and filterable that way, and the Bot's heartbeat to keep working even when its
    notes file is odd, so that the Bot can do routine work for me without me babysitting it.
    """
    tester.play("""
        Before the story, create a Bot named Helper on the Bots page. Then create an ordinary job
        named tmpl-job that runs as a custom agent (not a Bot) every hour with the message "say hi".
    """)
    tester.play("""
        Open the Schedule page, press New job, and open "Runs as". Choose Bot and read the list.
        Then open tmpl-job to edit it and read its "Runs as" field.
    """)
    tester.play("""
        Ask the agent "Every 10 minutes, as Helper, write one line about the time." Open the new job
        and check it is listed under Helper. Then edit tmpl-job and try to change its agent to
        Helper, and save.
    """)
    tester.play("""
        Wait for a run of the Helper job. On the Schedule page read the type label of that job, and
        use "Filter by Bot" to pick Helper.
    """)
    tester.play("""
        Open the tab of a job's last run, switch that tab's agent to another agent with the agent
        menu, then wait for the next run of the job.
    """)
    tester.play("""
        Open Helper's page, turn its heartbeat on at 60 minutes, and in Helper's folder write
        HEARTBEAT.md with a first line `<!-- never closed` followed by two lines "- Task one" and "-
        Task two". Press "Run heartbeat now" on the Schedule page.
    """)
    tester.play("""
        Press "Run heartbeat now" three more times, a minute apart, and open the heartbeat's slot in
        the chat list each time.
    """)

    tester.check('The "Runs as" Bot choice lists only Bots, never ordinary agents.')
    tester.check("""
        Opening tmpl-job shows "Runs as" as Custom agent with the reason "A job can't switch between
        custom agent and Bot after it's created."
    """)
    tester.check("""
        A job created as Helper is listed under Helper and runs with Helper's memory (it can state
        what Helper remembers).
    """)
    tester.check("""
        Changing tmpl-job's agent to Helper is refused with a message that says re-pointing an
        existing schedule to a crew member isn't supported and to create a new schedule, and
        tmpl-job is unchanged.
    """)
    tester.check("""
        The Helper job's type label on the Schedule page says "Bot", and "Filter by Bot" narrows the
        table to the Helper's jobs only.
    """)
    tester.check("""
        After the agent is switched in a run's tab, the job's next run lands in that same session
        and uses the new agent.
    """)
    tester.check("""
        The heartbeat ticks even with the unclosed comment in HEARTBEAT.md, and the tasks after the
        comment are still run.
    """)
    tester.check("""
        Across the four heartbeat runs the transcript does not grow (each run starts fresh), and the
        heartbeat slot in the chat list has a title.
    """)

    tester.look_for("Whether a heartbeat tick says which tasks it found in HEARTBEAT.md.")
    tester.look_for("Credits used by the four runs, if shown.")
