"""Story chat-steer-and-send-key, for an AI tester. It has no gate, so it only reports. README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic

from .presets import linux


@agentic.story(
    priority="P0",
    sign_in="idc",
    operator_steps=[
        """
        Use the real agent backend and a disposable test project containing a file named "my notes
        file.txt" (with spaces in the name).
        """,
        """
        Prepare a test widget artifact with one button that makes the page ask the agent a question
        through the dashboard's widget-to-chat bridge.
        """,
        """
        Have a second chat (chat B) and a third open session (session B) ready, and be ready to
        schedule a one-time cron job for chat A about one minute ahead.
        """,
    ],
    known_issues="""
        #9037 #9999 #23388 #25078 #25079 #30883 #30793 #25470 #9599 #11411 #3833 #7997 #8178 #25073
        #25574 #4960 #2331 #25711 #24418
    """,
)
@linux
@agentic.budget(minutes=60)
@agentic.variant(
    "optimize-fails",
    change="""
        Block the model call that rewrites the draft (the operator takes the network down for that
        one request), then press Send with Optimize Before Sending on. The text you typed must stay
        in the composer, with a clear message that the rewrite failed, and nothing is sent.
    """,
    known_issues="#30793",
)
def test_chat_steer_and_send_key(tester):
    """Steering a running turn and choosing what Enter does while the agent is busy

    As someone who corrects my agent while it works, I want to steer a turn, take a steer back, and
    choose which key sends or queues, so that my correction lands where I meant it and the keys
    behave the same in every composer.
    """
    tester.play("""
        Open Settings > Chat and note the current busy-send default and send key. Open chat A and
        send "Run `sleep 20`, then write a paragraph about ferns, then another about moss." While
        the command runs, send "Also mention lichen." as a steer. Watch the composer and the bubble
        until the agent has read it.
    """)
    tester.play("""
        Start another long turn and send a steer. Before the agent reads it, click Unsend. Do it
        again and click Edit. Do it a third time and click Queue. After each click read the line
        shown while it happens and the notice that settles after.
    """)
    tester.play("""
        Do one more steer and, before it is read, hover the Queue button and read the tooltip, then
        click it and read the in-flight line and the settled notice.
    """)
    tester.play("""
        While the agent is busy, type a line and press Enter, then type another line and press the
        Ctrl+Enter (Cmd+Enter on macOS) shortcut. Then swap the busy-send default in Settings > Chat
        and repeat with two new lines.
    """)
    tester.play("""
        In Settings > Chat set the send key to Ctrl+Enter (Cmd+Enter on macOS). Press plain Enter in
        the main composer, in a composer in a grid pane, and in the side-panel composer.
    """)
    tester.play("""
        In chat A set the busy-send mode to Steer. Open chat B and look at its busy-send mode.
    """)
    tester.play("""
        In chat B ask "Write one short paragraph about rain." and steer it with "Make it two
        sentences" as soon as text starts streaming, so the turn ends before the steer can be used.
        Watch what happens to your steer.
    """)
    tester.play("""
        Start a long turn, send a steer, press Stop hard, and on the steer row pick Edit.
    """)
    tester.play("""
        Start a long turn and steer it with an attachment: attach "my notes file.txt" and send "Read
        the attached file".
    """)
    tester.play("""
        Ask "Run `wait 600` and then say done." While it waits, send "hello again". Then ask for
        `wait 120` and click End early on the wait countdown.
    """)
    tester.play("""
        Have the operator schedule a one-time cron job for this chat about one minute ahead while
        the chat is idle. Type a message while the cron fires and send it when the cron turn has
        started.
    """)
    tester.play("""
        Start a long turn and send two steers one after the other. Wait until the agent has decided
        about each.
    """)
    tester.play("""
        Open Settings > Chat > Composer and look at Optimize Before Sending (it should be off). Turn
        it on. Type the rough draft "fix the thing in the file pls" and press Send, read what the
        composer holds, then press Send again.
    """)
    tester.play("""
        In session A ask the agent to send the line "hello from A" to session B with its
        session_send tool. Look at both sessions.
    """)
    tester.play("""
        Open the test widget artifact and click its button. Look at the composer and the transcript.
    """)

    tester.check("""
        The composer shows "Steering…" until the agent has read the steer, then the bubble gets a
        "Steered" acknowledgement chip (not a card between text parts). The reply reads in order:
        text before the steer, the tool call, then the new text.
    """)
    tester.check("""
        Unsend removes the steer, Edit puts the text back in the composer, Queue puts it in the
        queue. Each click shows an in-flight line and then a settled notice that names the action
        taken.
    """)
    tester.check("""
        The Queue tooltip reads "Send it when the agent finishes". After the click the in-flight
        line reads "Moving it to the queue to send when the agent finishes…" and the settled note
        adds "It sends when the agent finishes."
    """)
    tester.check("""
        Enter does the default action (steer or queue) and Ctrl+Enter or Cmd+Enter does the other
        one. After the swap in Settings the two keys trade roles.
    """)
    tester.check("""
        With the send key set to Ctrl+Enter or Cmd+Enter, plain Enter only inserts a newline in all
        three composers and sends nothing.
    """)
    tester.check("Chat B keeps its own busy-send mode and does not follow chat A's Steer.")
    tester.check("""
        The steer that arrives after the turn has ended becomes a queued card that runs next. No
        "Steered into…" badge shows and there is no duplicate row.
    """)
    tester.check("""
        After Stop and Edit, the steer's text returns to the composer, and the chat never says it
        "can't take back" the message.
    """)
    tester.check("""
        The attachment chip resolves to the file with spaces in its path and the agent reads it.
    """)
    tester.check("""
        The message sent during `wait 600` ends the wait and the agent responds. Clicking End early
        on the `wait 120` countdown stops the countdown and the turn continues.
    """)
    tester.check("""
        The cron turn and the typed message both run, one after the other, in the order they
        arrived.
    """)
    tester.check("Two steer rows appear, and each gets its own receipt.")
    tester.check("""
        Optimize Before Sending is off by default. With it on, the first Send leaves the rewritten
        text in the composer unsent, and the second Send sends what the composer holds, edits
        included.
    """)
    tester.check("""
        Session B shows a card naming the sender, not a raw "[sent by session …]" bubble. Session A
        shows an outgoing card with @recipient.
    """)
    tester.check("""
        The widget's click only fills the composer. Nothing is sent until the tester presses Send.
    """)

    tester.look_for("""
        Any steer that is silently dropped, sent twice, or shown as a raw text bubble.
    """)
    tester.look_for("Notice wording that does not name what the click did (Unsend, Edit, Queue).")
    tester.look_for("A newline-only key that still sends in one of the three composers.")
    tester.look_for("""
        Raw internal markers such as "[sent by session …]" anywhere in the transcript.
    """)
