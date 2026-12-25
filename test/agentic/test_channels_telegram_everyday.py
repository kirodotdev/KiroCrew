"""Story channels-telegram-everyday, for an AI tester. It has no gate, so it only reports. README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic

from .presets import linux_and_mac


@agentic.story(
    priority="P1",
    sign_in="builder_id",
    operator_steps=[
        "Use the Telegram test bot and two Telegram test accounts on a phone or Telegram Desktop.",
    ],
    known_issues="""
        #121 #2025 #2231 #2565 #2879 #2976 #3021 #3035 #5113 #8380 #8492 #9676 #13524 #19872 #23730
    """,
    also={"persona": "new-user"},
)
@linux_and_mac
@agentic.budget(minutes=50)
@agentic.variant(
    "proxy-api-base-url",
    change="""
        Set TELEGRAM_API_BASE_URL to a local proxy for the Telegram Bot API and repeat the chat and
        the photo send. Everything works through the proxy, including file downloads.
    """,
    known_issues="#16710 #19395",
)
@agentic.variant(
    "forum-group-topics",
    change="""
        Add the bot to a Telegram forum group with two topics. Each topic must be its own session.
        In one topic, while user A's turn runs, user B sends a message: it runs as B's own turn and
        B is answered.
    """,
    known_issues="#219 #17620 #30306",
)
@agentic.variant(
    "group-command-addressing",
    change="""
        In a group with two bots, send /new@ThisBot and /new@OtherBot. The first runs; the second is
        ignored.
    """,
    known_issues="#3736",
)
@agentic.variant(
    "many-agents",
    change="""
        With more than 24 agents installed, type /agent. Crew names are shown, internal agents
        hidden, unbound copies labelled, and the truncation is shown.
    """,
    known_issues="#14835 #24976 #25051",
)
def test_channels_telegram_everyday(tester):
    """Use the agent day to day from Telegram

    As someone who talks to my agent from Telegram, I want setup to be safe, commands to work, and
    busy turns to queue or steer, so that Telegram is a full way to work with my crew.
    """
    tester.play("""
        Open Settings → Messaging Channels → Telegram, leave the allowlist empty, save the bot token
        and reload.
    """)
    tester.play("""
        Message the bot from the test account while the allowlist is empty; then add your user id
        and message again.
    """)
    tester.play("Type / in the chat; use /model to change model; use /help.")
    tester.play("Start a long turn, send a second message mid-turn, then /stop.")
    tester.play("During a turn send two more messages.")
    tester.play('Reply to an earlier message with "use this format".')
    tester.play("Reply from the dashboard in the Telegram-linked chat; then /unlink and /new.")
    tester.play("Send a message to a busy dashboard session the chat is bound to.")
    tester.play("Resume a dashboard session from Telegram, and resume a restricted session.")
    tester.play("Chat, restart the gateway, and continue.")
    tester.play("Ask the agent to set the project for this chat (a set_project directive).")
    tester.play("""
        Ask the agent to send_message you (the owner) on Telegram, and to send_message with
        session="telegram".
    """)
    tester.play("Type /kirocrew dashboard 2h and open the link.")
    tester.play("Ask for a model your account does not have.")

    tester.check("""
        With an empty allowlist nobody is authorized; the saved token is masked after reload and
        never returned raw.
    """)
    tester.check("""
        / shows autocomplete, /model buttons change the model, and /help matches the menu.
    """)
    tester.check("""
        The mid-turn message steers (a new message per steer, with live edits), and /stop cancels.
    """)
    tester.check('One "⏳ Queued (2)" notice appears, and both messages run afterwards.')
    tester.check("The agent sees the quoted text.")
    tester.check("""
        The dashboard reply is mirrored; after /unlink nothing is mirrored, even after /new.
    """)
    tester.check("The message to the busy session is queued or steered, not refused.")
    tester.check("The resumed session continues; the restricted one adds no history.")
    tester.check("After the restart it is the same conversation.")
    tester.check("""
        set_project is refused: "set_project targets this turn's chat slot, and this turn holds none
        … Nothing was changed.", and the refusal is logged at WARNING.
    """)
    tester.check("""
        The owner DM is delivered (not channel_not_permitted), and the session="telegram" send is
        delivered.
    """)
    tester.check("The login link works for 2 hours.")
    tester.check("The reply gives the reason the model is not available.")

    tester.look_for("Messages answered twice, or a queue notice repeated.")
