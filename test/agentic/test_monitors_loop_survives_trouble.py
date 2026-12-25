"""Story monitors-loop-survives-trouble, for an AI tester. It has no gate, so it only reports. README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic

from .presets import linux


@agentic.story(
    priority="P0",
    sign_in="idc",
    preconditions={"kiro_cli": "signed-in"},
    known_issues="#10500 #22189 #14140 #1266 #4479 #16993 #2496 #23911 #18648 #25702 #25731 #27227",
)
@linux
@agentic.budget(minutes=60)
@agentic.variant(
    "restart-without-github-token",
    change="""
        Repeat the babysit step, restart the gateway, and also remove the GitHub token from the
        environment before the restart. The loop must say it cannot reach GitHub, stay armed, and
        resume watching when the token is back; it must not silently stop.
    """,
)
def test_monitors_loop_survives_trouble(tester):
    """My loop keeps going through restarts, crashes, missing approvals and busy chats

    As someone who leaves loops running while I am away, I want them to survive restarts, crashes
    and stuck approvals, and to tell me clearly when they need me, so that I come back to finished
    work and not to a silent stall.
    """
    tester.play("""
        Before the story, sign Kiro Crew in with the Kiro CLI engine, make a project folder
        ~/projects/demo, open a chat in it, and have a test GitHub pull request ready (the operator
        gives you its full URL). Link two other chats to Slack threads in a test workspace.
    """)
    tester.play("""
        Ask the agent: "Babysit the pull request <the test PR's full URL> every 2 minutes." When the
        first cycle has run, restart the gateway (stop it and start it again the way the installer
        said). Open the dashboard again.
    """)
    tester.play("""
        Open two more chats, start a 2-minute loop in each, and keep both chats busy with long
        requests so that nudges come due while both are mid-turn. Leave them for 10 minutes.
    """)
    tester.play("""
        In one looping chat, end the Kiro CLI engine process for that chat from a terminal, then
        wait for the next nudge.
    """)
    tester.play("""
        In a looping chat, kill the gateway process hard (`kill -9`) while a nudge is being
        delivered, then start the gateway again. Open the chat and its popover.
    """)
    tester.play("""
        Start a loop whose chat has had several quiet cycles in a row (the agent answers "nothing to
        do"), restart the gateway in the middle of that quiet streak, and wait one interval.
    """)
    tester.play("""
        Ask the agent to run a very long task (for example "Count the lines of every file in this
        folder, one file per turn, for a long time") inside a loop, so that one turn goes past the
        wall-clock limit.
    """)
    tester.play("""
        In a looping chat, ask for something that needs a tool approval (for example "Write a file
        ~/projects/demo/out.txt") with auto-approve off. Do not answer the approval. Wait for 3
        intervals, then open the popover.
    """)
    tester.play("""
        While the loop is held, ask the agent in that chat to arm another monitor. Then press Play,
        or send a message, and watch the loop.
    """)
    tester.play("""
        Turn on auto-approve for a short time (the shortest option) in a looping chat that runs
        tools every cycle, and let it expire while the loop runs. Look at the bell, your direct
        messages, the chat, and gateway.log.
    """)
    tester.play("""
        In a chat linked to a Slack thread, ask the agent: "Wait for 15 minutes, then tell me the
        time." Watch the chat and your Slack direct messages for those 15 minutes.
    """)
    tester.play("""
        In another Slack-linked chat start a 2-minute loop and let some cycles end with "nothing to
        report". Look at the linked Slack thread.
    """)
    tester.play("""
        As the operator, make the terminal the loop reads unreadable (for example remove read
        permission on the terminal's output file), and let three intervals pass.
    """)
    tester.play("""
        Ask the agent to start a loop whose message says "patrol budget: check the demo folder".
        Have a skill installed whose trigger phrase is "patrol budget". Let the first nudge run.
    """)
    tester.play("""
        Start a loop, then ask the agent an open question and do not answer it (so the question goes
        stale). Let the loop's next cycle end while that question is still open.
    """)

    tester.check("""
        After the gateway restart the PR babysit loop is still active in the popover, its deadline
        is the original live one (not reset, not already expired), and the next nudge arrives on
        schedule.
    """)
    tester.check("""
        Both busy chats keep getting nudges on their own for the full 10 minutes. A loop that fell
        behind catches up by itself; the user does not press anything.
    """)
    tester.check("""
        After the engine is ended, the next nudge starts a fresh session and is answered. No error
        card appears in the chat.
    """)
    tester.check("""
        After the hard kill and restart, the cycle that was being delivered is recovered and shown
        as interrupted_cycle in the popover (or the loop's history). It is not lost and not run
        twice.
    """)
    tester.check("""
        A cycle that was owed during the quiet streak is delivered after the restart; the loop does
        not skip it.
    """)
    tester.check("""
        A turn that goes past the wall-clock limit shows a card that says the turn hit its time
        limit, and the loop carries on with the next cycle.
    """)
    tester.check("""
        With the approval unanswered, the loop is held: it stays `active`, `approval_stalled=true`,
        the cycle count stops going up, and the popover reads "Paused · an approval in this chat
        timed out. Press Play or send a message to resume."
    """)
    tester.check("""
        While the loop is held, a new `monitor_start` is refused with 409 (the session already has
        an automation). Pressing Play, or sending a message, resumes the same loop.
    """)
    tester.check("""
        When auto-approve expires, the bell shows "Auto-approve expired while an unattended run was
        in progress…" and the owner gets a direct message with the same news. gateway.log has a
        WARNING. Nothing is posted in the chat, and later cycles wait for per-tool approval.
    """)
    tester.check("""
        During the 15-minute wait the chat stays alive (not closed, not reset). No Slack direct
        message about the wait arrives.
    """)
    tester.check("""
        Each quiet cycle posts its outcome to the linked Slack thread, so the people in the thread
        can see the loop is still going.
    """)
    tester.check("""
        With the terminal unreadable, the loop does not start a new terminal turn on every interval;
        it stays quiet and shows no repeated terminal wake.
    """)
    tester.check("""
        The skill whose trigger is "patrol budget" is not loaded by the loop's own message. A skill
        is loaded only when the user's or agent's own text matches.
    """)
    tester.check("""
        The next cycle's end announces the next deadline, and the open question that went stale is
        dropped, not re-asked in the new cycle.
    """)

    tester.look_for("""
        How long a held loop shows as Paused before anyone notices, and whether the sidebar says so.
    """)
    tester.look_for("Whether a recovered cycle ever shows two nudges in the transcript.")
    tester.look_for("""
        Whether the Slack outcome post for quiet cycles is short enough not to spam the thread.
    """)
