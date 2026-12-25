"""Story cron-sessions-owner-and-run-tabs, for an AI tester. It has no gate, so it only reports. README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic

from .presets import linux


@agentic.story(
    priority="P1",
    sign_in="idc",
    preconditions={"kiro_cli": "signed-in"},
    known_issues="#6449 #25698 #23854 #9030 #10340 #8777 #8373 #9109 #4877 #4792 #8498",
)
@linux
@agentic.budget(minutes=50)
@agentic.variant(
    "slack-and-telegram-remove-all",
    change="""
        Run steps 1 to 3 with chat A and chat B being a Slack thread and a Telegram chat of a test
        workspace (connected in advance), each creating its own every-minute job. In the Slack
        thread send "remove all my jobs". The Telegram job must survive and the Slack reply must
        list only the jobs that were really deleted.
    """,
    known_issues="#25698",
)
@agentic.variant(
    "cron-fires-during-busy-turn",
    change="""
        Make chat A busy with a long answer (ask it to write a 2,000 word essay) and let tick-a fire
        while it is still answering. A "queued" card shows in the chat. When the cron's own turn
        starts, the queued card must disappear at once, without reloading the page.
    """,
    known_issues="#21340",
)
@agentic.variant(
    "switch-account-persistent-cron",
    change="""
        Needs the real Kiro backend and a second Kiro account. Create a persistent every-5-minutes
        job, then switch Kiro Crew to the second account from the account menu and wait for the next
        run. The run must happen on the new account, not fail on the old account's sign-in.
    """,
    known_issues="#18780",
)
@agentic.variant(
    "hide-in-chat-job",
    change="""
        Create a job with `hide_in_chat=true` (for example through the agent: "make that job hidden
        from chat"). When it runs, no slot appears in the chat list, and the run is listed in the
        job's History on the Schedule page.
    """,
)
@agentic.variant(
    "cron-spawns-subagents",
    change="""
        Create a job whose message says "spawn two sub-agents that each list the files in
        ~/projects/demo". When it runs, open its tab. Both sub-agents must be shown in that tab's
        Subagents panel.
    """,
    known_issues="#1954 #1952",
)
@agentic.variant(
    "busy-session-fast-script-cron",
    change="""
        Make chat A busy with a long answer, then add a script job that runs every 10 seconds and
        use it for about 3 minutes. The queue of waiting runs must stay capped at its limit. When an
        old queued run is dropped, its card must disappear from the chat at the same moment, without
        a reload.
    """,
    known_issues="#23117",
)
@agentic.variant(
    "type-while-run-ends",
    change="""
        Open the tab of a job that is running, and type a reply and press Enter in the second before
        the run ends. The reply must not be killed with the run. It is delivered, and the chat
        answers it.
    """,
    known_issues="#25685",
)
def test_cron_sessions_owner_and_run_tabs(tester):
    """My scheduled jobs belong to the right chat, I can see and steer each run, and removing one
    chat's jobs never touches another's

    As a user who schedules several jobs from different chats, I want every job to have a clear
    owner, a tab I can open and talk to when it runs, and removal tools that only touch what I own,
    so that one chat (or one agent) can never silently delete or lose another chat's jobs.
    """
    tester.play("""
        Before the story, make a small folder ~/projects/demo with a README. Open the dashboard and
        start three chats in that folder, called A, B and C. In chat A send "Every minute, say the
        time" as a scheduled job named tick-a. In chat B do the same for a job named tick-b. Open
        the Schedule page and read both jobs and their owner column.
    """)
    tester.play("""
        In chat C, which owns no scheduled jobs, send "List the scheduled jobs you own." Read the
        reply.
    """)
    tester.play("""
        In chat A send "Remove all of my scheduled jobs." Read the reply, then open the Schedule
        page and check tick-b.
    """)
    tester.play("""
        Wait for tick-b to run once. Open its tab from the Schedule page and from the bell, and read
        the unread note. Then use the session controls in that tab (send a message, stop, resume).
    """)
    tester.play("""
        In chat B send "In 2 minutes, run a one-shot job that creates another job named child-b that
        runs every hour." After the one-shot ran, open the Schedule page and pause, resume and
        delete child-b.
    """)
    tester.play("""
        In chat C start a sub-agent (ask "spawn a sub-agent and have it add a scheduled job that
        runs every minute with a 5 second timeout"). Read what the sub-agent's reply and the
        Schedule page say about who owns the job and about the timeout.
    """)
    tester.play("""
        In a new chat D ask for a job named keep-me that runs every hour, then delete that chat
        permanently from the chat list. Open the Schedule page and try to pause, edit and delete
        keep-me.
    """)
    tester.play("""
        In a terminal run `kirocrew cron add --name cli-job --every 1h --message "say hi"`. Open the
        Schedule page and read the owner of cli-job, then hand it to a chat. Then, in chat C, ask
        the agent to run `KIROCREW_CLI=1 kirocrew cron remove tick-b` (use the job id the Schedule
        page shows) and read the answer.
    """)

    tester.check("""
        The session that owns no scheduled jobs says so in plain words, and points to `kirocrew cron
        list` or the Schedule page for the jobs that exist elsewhere.
    """)
    tester.check("""
        Remove all in chat A removes only A's jobs. tick-b is still listed and still runs, and the
        reply lists only the jobs that were really deleted (no job that was already gone is claimed
        as deleted).
    """)
    tester.check("""
        A job's first run opens a tab for it, and the session controls (send, stop, resume) work in
        that tab.
    """)
    tester.check("""
        Opening a run's chat from the bell marks its note as read, and the unread count drops by
        one.
    """)
    tester.check("""
        The job created by the one-shot run is listed on the Schedule page and can be paused,
        resumed and deleted there.
    """)
    tester.check("""
        A job added by a sub-agent says it is owned by the sub-agent's session and names `kirocrew
        cron adopt` as the way to take it over, and a too-small timeout produces a warning that the
        value was raised to the minimum.
    """)
    tester.check("""
        After the chat D that created keep-me is deleted permanently, keep-me is still listed and
        can be paused, edited and deleted from the Schedule page.
    """)
    tester.check("""
        A job made with the CLI is shown as "ownerless" and can be handed to a chat session.
    """)
    tester.check("""
        The agent's attempt to remove another session's job with `KIROCREW_CLI=1` is refused and
        tick-b is unchanged.
    """)

    tester.look_for("How long after a job's time its tab appears.")
    tester.look_for("""
        Whether any message names the owner by a raw session id instead of the chat's title.
    """)
