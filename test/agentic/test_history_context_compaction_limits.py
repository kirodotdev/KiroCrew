"""Story history-context-compaction-limits, for an AI tester. It has no gate, so it only reports. README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic

from .presets import linux_mac_and_windows


@agentic.story(
    priority="P1",
    sign_in="builder_id",
    operator_steps=[
        "Keep a disposable crew config so the settings below can be changed and restored.",
        """
        For the compaction-failure step make the model unreachable on request (for example block the
        network after the context is near full) and restore it afterwards.
        """,
    ],
    known_issues="""
        #4740 #19579 #5110 #6246 #16195 #9817 #6215 #5640 #24384 #26545 #6335 #3499 #450 #1690
    """,
)
@linux_mac_and_windows
@agentic.budget(minutes=55)
@agentic.variant(
    "discord-other-harness",
    change="""
        Run the Discord step with the session running on another agent harness (the Kiro CLI
        engine). After the overflow, the later Discord messages must still land in the same recycled
        session and get a reply.
    """,
    sign_in="kiro_cli",
    preconditions={"kiro_cli": "signed-in"},
)
@agentic.variant(
    "windows-quick-send",
    change="""
        On Windows send five short messages in under two seconds. The transcript must show user then
        assistant for each message, with nothing duplicated or reordered.
    """,
    machines=["windows-11"],
)
def test_history_context_compaction_limits(tester):
    """Long chats, compaction and context limits that must not break a chat

    As someone who keeps one chat going for days, I want compaction, context warnings and size
    limits to work without losing the chat, so that the session keeps answering however long it
    gets.
    """
    tester.play("""
        In the crew config set session.autocompact_pct to 150 and restart the crew. Open a chat.
    """)
    tester.play("""
        Ask the agent to create a session with autocompact_pct set to 95 and then another with 40
        (the session_create tool).
    """)
    tester.play("""
        Grow a chat until its context is near the compaction threshold and watch the context
        warning.
    """)
    tester.play("Make auto-compaction fail (see operator steps) and send a message.")
    tester.play("""
        Set session.empty_response_max_continues to 3 and use a chat that sometimes ends a turn with
        an empty reply. Then set it to 0 and to 11 and restart.
    """)
    tester.play("Open the Context tab of a chat that used sub-agents. Click one of the turns.")
    tester.play("""
        Turn on "Compact Idle Chats Before Cache Expiry" in Settings and leave a chat idle above
        session.idle_compaction_min_context_pct. Check that it is off by default on a fresh config.
    """)
    tester.play("""
        In Settings → Chat open Auto-compact, choose Custom… and type an exact percentage, press
        Enter. Then type a value outside the range and click away.
    """)
    tester.play("""
        Send many large screenshots (at least 20) into one chat, one after another, then send a
        plain text message.
    """)
    tester.play("""
        Where a Discord direct-message channel is paired to a session, overflow the context in that
        session and then send more messages from Discord.
    """)
    tester.play("""
        Set the crew's time zone in the config. Ask a chat "what is today's date" and then "what
        time is it".
    """)
    tester.play("""
        On Windows send several messages in quick succession, before the first reply finishes.
    """)

    tester.check("""
        The value is clamped to the allowed range, the crew starts and the chat works. Nothing
        crashes.
    """)
    tester.check("""
        95 is refused and nothing is created. 40 is accepted and the session is created with that
        value.
    """)
    tester.check("""
        The warning appears only when the context is within 10 points of the threshold and not
        before.
    """)
    tester.check("""
        The turn ends within about 60 seconds and says in plain words why compaction failed.
    """)
    tester.check("With 3 the agent continues up to three times. 0 and 11 are clamped to 1 and 10.")
    tester.check("""
        The tab shows the sub-agent context tree. Clicking a turn shows its spend and a context
        breakdown.
    """)
    tester.check("""
        The idle chat is compacted once before the cache expires, and the setting is off by default.
    """)
    tester.check("""
        The exact percentage is saved on Enter or on blur. An out-of-range value is clamped and a
        "Saved N…" notice shows the number used.
    """)
    tester.check("""
        The session keeps answering after many large screenshots and does not hang or fail on the
        next text message.
    """)
    tester.check("""
        Later messages from Discord land in the same recycled session and not a new one.
    """)
    tester.check("The answers give the correct local date and the configured time zone.")
    tester.check("The messages show in the order user then assistant, with no duplicates.")

    tester.look_for("A compaction that silently drops the last user message.")
    tester.look_for("A warning that shows at 50 percent and never goes away.")
