"""Story monitors-goal-loop-controls, for an AI tester. It has no gate, so it only reports. README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic

from .presets import linux


@agentic.story(
    priority="P0",
    sign_in="idc",
    known_issues="""
        #354 #717 #893 #2116 #2419 #2755 #3539 #5185 #5407 #6279 #6512 #6799 #7411 #7665 #7777 #8106
        #8735 #8993 #9788 #9845 #10446 #11726 #14131 #14822 #15495 #16352 #16353 #19592 #20092
        #20292 #24795 #24800 #25774 #25890
    """,
)
@linux
@agentic.budget(minutes=75)
@agentic.variant(
    "max-cycles-24-pause-at-7",
    change="""
        Run the 24-cycle loop from the main story on its own, pause at 7/24, close the browser,
        reopen the dashboard 5 minutes later, and press Play. The chip must still read 7/24, and the
        loop must not have fired while paused.
    """,
)
@agentic.variant(
    "nudge-now-while-busy",
    change="""
        Press "Nudge now" while the agent is in the middle of a long reply. The click must either
        queue the nudge to run right after that reply or say it cannot run now; it must never
        interrupt the reply or count a cycle that was not delivered.
    """,
)
@agentic.variant(
    "two-tabs-stop-race",
    change="""
        Open the chat in two browser tabs and press Stop on the loop in both tabs at the same
        moment. Both tabs must end up showing a stopped loop and neither may show an error.
    """,
)
def test_monitors_goal_loop_controls(tester):
    """I set a goal loop and watch, pause, nudge and stop it from the dashboard; stopping a loop or
    monitor, being refused, and arming it again

    As someone who wants the agent to keep working on a goal while I do other things, I want to
    start a goal loop and see its progress, then nudge, pause, resume or end it, so that I always
    know what the loop is doing and can steer it. As someone who starts and stops loops and monitors
    often, I want a stop to work every time and a wrong request to be refused with a clear reason,
    so that I never believe something is running when it is not, or the other way round.
    """
    tester.play("""
        Before the story, sign Kiro Crew in and make a small project folder ~/projects/demo with a
        README and two text files. Open the dashboard and a new chat in that folder.
    """)
    tester.play("""
        In a chat, ask the agent: "Start a loop that nudges you every 2 minutes to check the demo
        folder, with max_cycles 3." Straight after, keep the chat busy with a long request ("Write a
        60-line story, slowly") so that some nudges come due while the agent is mid-turn.
    """)
    tester.play("""
        Find that chat's row in the sidebar and hover its icon. Read the tooltip while the loop is
        running.
    """)
    tester.play("""
        Wait until three nudges have been delivered and the loop ends. Read the last message the
        chat shows about the loop.
    """)
    tester.play("""
        Open a second chat that is not about a pull request. Click the goal button in the chat
        header to open the automation popover and read the form: its trigger button and any link
        under it.
    """)
    tester.play("""
        In that popover set the goal "Keep the demo README tidy", set max_cycles to 24, tick "Run
        first cycle now", and start it.
    """)
    tester.play("""
        Hover the goal button and read what it shows. Open the popover again and read the loop chip
        and anything listed under the goal.
    """)
    tester.play('Press "Nudge now" and watch the chip and the countdown.')
    tester.play("""
        In a third chat start a 5-minute goal loop. At minute 3 send a message to that chat. Note
        when the next nudge fires.
    """)
    tester.play("""
        In a fourth chat ask the agent to start a loop with `max_runtime_secs=120`. Note the clock
        time at the start and when it stops.
    """)
    tester.play("""
        In the 24-cycle goal loop from earlier, wait until the chip reads 7/24, press Pause, wait a
        minute, then press Play. Read the chip.
    """)
    tester.play("""
        Tell the agent in that chat: "The goal is finished. Write the stop file named in the loop
        message ({{STOP_FILE}})." Open the goal popover.
    """)
    tester.play("""
        Ask the agent to start a loop with a `banner` of "Checking the demo folder" and a long
        message of about 600 characters. Look at the transcript row for the nudge, then ask the
        agent to repeat the full text of the nudge it received.
    """)
    tester.play("""
        Ask the agent to start a loop with `max_cycles=0`. Then, as the operator, create a loop for
        another chat through the dashboard's loop endpoint (POST autonudge) with `max_cycles=0` and
        look at that chat's chip.
    """)
    tester.play("""
        As the operator, make the model fail every reply for a chat that has a goal loop (for
        example, block the model's address), and let the loop stall. Watch that chat's sidebar card.
    """)
    tester.play("""
        Open the same goal in two browser tabs. Change the goal text in tab 2 and save. Back in tab
        1, change a different field in the popover and save.
    """)
    tester.play("""
        Let a loop sit idle between two nudges and look at how the dashboard counts that chat (for
        example in the "In progress" group). Then press Stop on the chat's turn to interrupt it and
        look again.
    """)
    tester.play("""
        Start a loop with a low cycle cap and a short runtime budget, and let it hit whichever comes
        first. Read what the chat and popover say.
    """)
    tester.play("""
        Start a goal loop, then reload the browser tab while the loop's first message is still being
        seeded into the chat. Look at the chat header and sidebar row.
    """)
    tester.play("""
        Before the story, sign Kiro Crew in, make a project folder ~/projects/demo, and open a chat
        in it. Find where the gateway log is (gateway.log in the data home) so it can be read later.
    """)
    tester.play("""
        Ask the agent: "Start a loop that nudges you every 2 minutes to check the demo folder." Then
        ask it: "Call autonudge_stop on that loop." Read the answer, then read the last lines of
        gateway.log.
    """)
    tester.play("""
        Start a loop again and press its Stop button in the dashboard five times in a row, quickly,
        then once more after it is stopped. Read each response.
    """)
    tester.play("""
        In a chat that has no loop at all, ask the agent to call `autonudge_stop`. Then ask it to
        call `autonudge_stop` with a wrong argument (for example a session id that is a number, or
        an extra field it does not accept).
    """)
    tester.play("""
        In a chat, ask the agent to start a monitor on the demo folder with `monitor_start`, then
        stop that monitor with `monitor_stop`. In the same chat, straight away ask it to arm another
        monitor.
    """)
    tester.play("""
        Open the chat's automation popover, find the record of the stopped monitor and clear it
        (confirm the question). Then ask the agent to arm a monitor again.
    """)
    tester.play("""
        As the operator, make the model fail every reply for a chat with a 1-minute loop (for
        example, block the model's address) and let 5 cycles in a row fail. Look at the chat and the
        popover.
    """)
    tester.play("""
        Open a temporary (incognito) chat and ask the agent to call `monitor_start` on the demo
        folder.
    """)
    tester.play("""
        Paste a message of about 3,000 characters (any repeated text) and ask the agent to start a
        monitor whose message is exactly that text.
    """)
    tester.play("""
        Ask the agent to set a PR watch with `pr_watch` and pass `wake_on_green` as the text "false"
        (in quotes) instead of true or false.
    """)
    tester.play("""
        In the notification settings, mute the category `system.monitor`. Start a loop and stop it
        from the dashboard. Look at the bell and the chat.
    """)
    tester.play("""
        As the operator, send a request to the dashboard's autonudge endpoint (POST autonudge) with
        `idle_secs` set to the text "abc" and read the response.
    """)
    tester.play("""
        As the operator, send a POST to /api/hooks/agent with the hook token the dashboard settings
        show, then send it again with a wrong token. Look at the target chat after each.
    """)

    tester.check("""
        Only nudges that were actually delivered count toward max_cycles. A nudge that came due
        while the agent was busy is not counted. The loop stops after 3 delivered nudges and the
        chat announces that the loop has ended.
    """)
    tester.check("""
        While the loop runs, the sidebar row shows the goal-loop icon, and its tooltip reads "Goal
        loop · cycle N of 3" with the right N. No "Loop N/3" text appears anywhere.
    """)
    tester.check("""
        The popover for a chat that is not about a pull request shows the goal form, with the
        trigger button "Set a goal" and a link "Watch a pull request instead".
    """)
    tester.check("""
        With "Run first cycle now" ticked, cycle 1 fires at once, not after a full interval.
    """)
    tester.check("""
        Hovering the goal button shows a countdown to the next nudge. The popover lists every armed
        watch and monitor of the chat with its budget.
    """)
    tester.check("""
        The chip reads the cycle out of the cap (for example 3/24). "Nudge now" runs a cycle
        immediately, the chip count goes up, and the countdown restarts from the full interval.
    """)
    tester.check("""
        Sending a message at minute 3 does not move the schedule: the next nudge still fires at
        minute 5.
    """)
    tester.check("""
        The loop with `max_runtime_secs=120` stops about 2 minutes after it started (within a few
        seconds) and says it stopped because its runtime limit was reached.
    """)
    tester.check("""
        After Pause then Play the chip resumes at 7/24, not 0 and not 8, and the next nudge is
        scheduled from the Play press.
    """)
    tester.check("""
        When the agent writes the stop file, the loop turns itself off and the popover shows "Done".
        The reason is recorded as stop_sentinel.
    """)
    tester.check("""
        A loop with a `banner` shows only the short banner as the transcript row. The model still
        received the full message: the agent repeats the whole text.
    """)
    tester.check("""
        `monitor_start` with `max_cycles=0` is refused with "max_cycles: must be >= 1". The loop
        created through the REST endpoint with `max_cycles=0` shows a bare count in its chip (for
        example "3"), never "3/0".
    """)
    tester.check("""
        When a goal loop stalls, its sidebar card flashes red so the user notices it from another
        chat.
    """)
    tester.check("""
        Saving the popover after the goal was changed elsewhere shows a stale warning (the server
        answers 409) and does not overwrite the newer goal without asking.
    """)
    tester.check("""
        While a loop sits between nudges, the chat is counted as In progress. After the user
        interrupts it, the chat shows as idle.
    """)
    tester.check("""
        When the loop reaches its cap or budget it stops cleanly: a final message says which limit
        was reached, there is no error card, and no further nudges arrive.
    """)
    tester.check("""
        After the reload, the loop chip is present in the chat header and on the sidebar row.
    """)
    tester.check("""
        `autonudge_stop` on an active loop stops it and the agent is told it worked; there is no
        403. gateway.log has a WARNING line that names the reason, the number of cycles run, and the
        total runtime.
    """)
    tester.check("""
        Stopping the same loop again and again never produces a 500 or the text "Event loop is
        closed". Each press answers either "stopped" or "already stopped".
    """)
    tester.check("""
        A wrong-shaped call is rejected by the schema and the message names the argument. On a chat
        with no loop the agent is told there was nothing to stop; it never reports success.
    """)
    tester.check("""
        The second arm is refused with a message that the session already has an automation or a
        stopped record; it is not announced as "monitoring started". The monitor list shows only the
        one record.
    """)
    tester.check("""
        Clearing asks for confirmation, removes the stopped record, and the next arm is accepted.
    """)
    tester.check("""
        After 5 failed cycles in a row the loop stands down with a notice that says it stopped
        because of repeated failures, and the popover offers to arm it again. Arming again works.
    """)
    tester.check("""
        `monitor_start` in a temporary chat is refused at once with a message that a temporary chat
        cannot hold a monitor. Nothing is armed.
    """)
    tester.check("""
        The 3,000-character message is refused with a message that names the argument (message) and
        says how many characters to cut.
    """)
    tester.check("""
        `wake_on_green: "false"` as text is refused with an error that says it must be true or
        false, not text. The watch is not armed with the wrong meaning.
    """)
    tester.check("""
        With `system.monitor` muted the stop shows no stop notice in the bell, but the agent's own
        notes in the chat still arrive.
    """)
    tester.check("""
        The request with `idle_secs="abc"` gets a 400 whose body names `idle_secs`. No loop is
        created.
    """)
    tester.check("""
        With a valid token the text is injected into the target chat as a message; with a bad token
        the answer is 401 and nothing appears in the chat.
    """)

    tester.look_for("""
        Whether the chip, tooltip and popover all agree on the same cycle number at the same moment.
    """)
    tester.look_for("""
        Whether Pause really stops the countdown, and whether the first nudge after Play comes late
        or early.
    """)
    tester.look_for("Whether a stalled loop is easy to tell from a loop that is simply waiting.")
    tester.look_for("""
        Whether the words of each refusal say what the user can do next, not just that it failed.
    """)
    tester.look_for("""
        Whether stopping from the dashboard and stopping from the agent leave the same record
        behind.
    """)
