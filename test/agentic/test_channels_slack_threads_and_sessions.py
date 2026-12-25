"""Story channels-slack-threads-and-sessions, for an AI tester. It has no gate, so it only reports. README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic

from .presets import linux_and_mac


@agentic.story(
    priority="P1",
    sign_in="builder_id",
    operator_steps=[
        """
        Sign in to the test Slack workspace with its test member accounts (an owner and a second,
        non-owner member) when the story needs Slack's own pages.
        """,
    ],
    known_issues="""
        #8031 #9870 #10875 #11608 #11731 #11733 #14588 #14875 #15190 #15761 #17897 #19370 #19891
        #20353 #21709 #22339 #22600 #22858 #23662 #25538
    """,
)
@linux_and_mac
@agentic.budget(minutes=55)
@agentic.variant(
    "dm-single-session",
    change="""
        Turn on slack.dm_single_session and DM the bot twice. Both must land in one flat session at
        the channel root, not two threads.
    """,
    known_issues="#13017",
)
@agentic.variant(
    "failed-compact-keeps-link",
    change="""
        Make /compact fail in a linked Slack thread (send it while the backend is blocked). The
        thread must stay linked.
    """,
    known_issues="#3613",
)
@agentic.variant(
    "slack-code-agent-sessions",
    change="""
        In Settings → Slack → Slack Code turn on Agent sessions. Start a thread: the native status
        shows; the native Stop ends the turn; renaming the thread retitles the session. Remove a
        needed scope from the app and restart: the switch latches off and the panel lists the
        missing scopes with an App Manifest link.
    """,
    known_issues="#21425",
)
@agentic.variant(
    "code-channel-from-thread",
    change="""
        With code channels on, mention Kiro Crew in a Slack thread with multi-step work. It must
        open a Slack Code channel with the thread as context, run the work in a dashboard session in
        the configured folder with the configured agent, model and effort, and show the native
        "Working…" status while a turn runs.
    """,
    known_issues="#21410",
)
@agentic.variant(
    "code-channel-git-worktree",
    change="""
        Give the code channel a session project that is a git repo and ask for a change. It must run
        in its own worktree on a branch named from the channel, with the diff view and context bar
        shown. Trying to hand its anchor link to another session must be refused.
    """,
    known_issues="#28305 #29739",
)
def test_channels_slack_threads_and_sessions(tester):
    """Work with the agent in Slack threads: sessions, stop, context and agents

    As a team that works with the agent in Slack threads, I want each thread to see what it should,
    Stop to stop only my turn, and the right agent to answer, so that the bot behaves like a careful
    teammate in busy threads.
    """
    tester.play("Before the story connect Slack and add the second member to the allowed users.")
    tester.play("In the linked Slack DM type sessions, then press End on an idle row.")
    tester.play("Reply in Slack under a post made by a scheduled job.")
    tester.play("In a thread, let two people reply, then mention the bot.")
    tester.play("""
        Queue a message from each member in one thread; the first member presses Stop (and once,
        types !stop).
    """)
    tester.play("Start a turn and type !stop; then send another message.")
    tester.play("Ask for a long answer in Vietnamese, then a question whose answer is one word.")
    tester.play("""
        Run a long tool turn and make the progress-card append fail (revoke chat:write.customize
        briefly), then restore it.
    """)
    tester.play("Ask for a tool that takes about 2 minutes.")
    tester.play("""
        Watch the bot's reactions on your message during a turn, and on a turn that fails.
    """)
    tester.play("Kill the gateway's turn process mid-stream.")
    tester.play("Use an account that is already at its usage limit, then message the bot.")
    tester.play("""
        Change agent.default_agent in Settings and start a new Slack thread; then bind a Slack
        channel to a Crew agent record and chat there.
    """)

    tester.check("sessions lists the sessions ranked by last human turn; End removes the row.")
    tester.check("The thread session sees the parent cron post.")
    tester.check("The bot sees the replies posted since its last turn.")
    tester.check("Only the presser's run and queue stop; the other member's message is answered.")
    tester.check("""
        The "…is working" status and inline Stop clear, and the next message is processed.
    """)
    tester.check("""
        The Vietnamese stream never splits a word, and the one-word answer is sent (the turn does
        not fail).
    """)
    tester.check("""
        The placeholder keeps progressing, the final reply posts, and no "Something went wrong"
        appears.
    """)
    tester.check("""
        The collapsed card counts per-call outcomes and shows one updating elapsed time.
    """)
    tester.check("""
        At most one reaction is shown at a time: :eyes: to acknowledge, :scream: on failure.
    """)
    tester.check("The partial text is kept when the turn dies.")
    tester.check("The usage-limit reply names the limit.")
    tester.check("""
        The new default agent answers the new thread with no restart; the bound channel uses its
        agent.
    """)

    tester.look_for("Turns answered by the wrong agent, or a Stop that ends someone else's run.")
