"""Story sessions-compaction-and-context, for an AI tester. It has no gate, so it only reports. README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic

from .presets import linux_mac_and_windows


@agentic.story(
    priority="P0",
    sign_in="builder_id",
    operator_steps=[
        """
        Set a small context limit for the test chat so auto-compaction triggers within a few
        messages, or use a model with a small window.
        """,
        """
        Prepare a session that cannot be shrunk (for example one whose newest turns are one huge
        pasted file) for the cooldown step.
        """,
        """
        Make /compact fail once while the subagents run, for example by blocking the model backend
        for a minute, then restore it.
        """,
        "Connect a Slack and a Telegram test channel before the channel step.",
    ],
    known_issues="""
        #178 #276 #9449 #2310 #2313 #1650 #9043 #25173 #1224 #1943 #6870 #7346 #18906 #4723 #14159
        #14791 #14308 #18281 #6853 #7421 #5198 #10239
    """,
)
@linux_mac_and_windows
@agentic.budget(minutes=60)
@agentic.variant(
    "windows-long-wait",
    change="""
        On Windows run /compact on a session of more than 500 messages. It should finish inside the
        configured wait with no timed out notice.
    """,
    machines=["windows-11"],
)
def test_sessions_compaction_and_context(tester):
    """Long chats stay usable through compaction, reset and the context meter

    As someone who keeps one chat going for days, I want compaction to run on time, keep my skills
    and lessons, and show an honest context meter, so that a long session never stalls, loses its
    rules or lies about its size.
    """
    tester.play("""
        In a chat with a small context limit (see the operator step), keep chatting until the
        context meter nears the auto-compact percentage. Queue two more prompts first so there is
        work waiting.
    """)
    tester.play("""
        In a very large session, type /compact and press Enter. Wait for it to finish and do not
        touch the session.
    """)
    tester.play("""
        After a /compact, ask "Which skills do you have?" and "Do you remember any lessons?". Then
        send a message that starts with a $skill name.
    """)
    tester.play("""
        Look at the context meter right after the compaction: read its token count and its
        percentage.
    """)
    tester.play("""
        Reopen a long session from the sidebar and look at the context bar before you type anything.
        Then open a scheduled job's session and read its meter.
    """)
    tester.play("""
        Open Settings → Chat and change the auto-compact percentage while a chat is open, without
        restarting. Then open the context popover on one chat, move its per-session slider, and
        restart the gateway.
    """)
    tester.play("""
        Give a crew member its own auto-compact default, start a chat with that member and open the
        context popover.
    """)
    tester.play("""
        Use a session whose context cannot be reduced (see the operator step) and keep sending short
        messages for several turns past the auto-compact threshold.
    """)
    tester.play("""
        Ask the agent to start two subagents on a slow task, then make /compact fail (see the
        operator step) while they run.
    """)
    tester.play("""
        With the Slack and Telegram channels connected, trigger a compaction restart and send a
        Slack message and a Telegram message while it runs.
    """)
    tester.play("""
        Open Settings → Chat → Advanced and set the compaction wait to 10 seconds. Reload Settings
        and read the field.
    """)
    tester.play("""
        Tell the agent "Use reset_conversation now, then tell me what we discussed." Look at the
        transcript afterwards.
    """)
    tester.play("""
        Ask the agent to run a monitor loop that records its state with session_ledger_record every
        minute for several minutes. Then run /compact and send "What is the ledger state?".
    """)

    tester.check("""
        The session keeps answering, an "Auto-compacted at N%" card appears collapsed, older
        messages stay visible above it, and the queued prompts are answered.
    """)
    tester.check("""
        /compact finishes without a "timed out" message, and no "Turn interrupted" or Resume marker
        appears when it is done.
    """)
    tester.check("""
        The agent lists its skills and the lesson, and the $skill message works, so the skills and
        lessons block is present after compaction.
    """)
    tester.check("The meter's token count and percentage drop together to the same smaller size.")
    tester.check("""
        The context bar is shown before the next message, and the scheduled job's meter is not 0%.
    """)
    tester.check("""
        The new global percentage is used at once without a restart. The per-session slider survives
        the restart and applies to that session only.
    """)
    tester.check("""
        The popover shows session over member over global, and labels which source the value comes
        from.
    """)
    tester.check("Auto-compaction is not retried on every turn. A cooldown spaces the attempts.")
    tester.check("The restart waits for the subagents, and both finish their work.")
    tester.check("The successor session answers both channel messages.")
    tester.check("A notice says the wait was clamped, and the stored value reads 60.")
    tester.check("""
        The next turn has no memory of the earlier conversation, and the transcript is still visible
        above.
    """)
    tester.check("""
        The ledger state is re-injected after the compaction and the agent reports it correctly.
    """)

    tester.look_for("Meter percentage and token count that disagree.")
    tester.look_for("Any compaction that starts again right after the last one.")
    tester.look_for("Words in the compaction card that do not match what happened.")
