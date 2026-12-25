"""Story chat-queue-busy-send, for an AI tester. It has no gate, so it only reports. README.md says how to read it.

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
        Use the real agent backend (not a canned reply) and a disposable test project that holds a
        small text file named notes.txt and a second file named other.txt.
        """,
        """
        Prepare a knowledge block the tester can attach from the composer (any short test document).
        """,
        "Have a second browser tab and a second chat pane (split view) available for the tester.",
    ],
    known_issues="""
        #2250 #3590 #5591 #13056 #19680 #7208 #16279 #16686 #2218 #3963 #9757 #7764 #7932 #4180
        #24281 #5892 #12833 #23816 #23663
    """,
)
@linux
@agentic.budget(minutes=60)
@agentic.variant(
    "monitor-wake-refused",
    change="""
        The operator makes a monitor's wake- up for this chat be refused. While that is in place,
        send two messages one right after the other. The second message must run, the turn must end
        normally (the chat shows it is done), and no turn-ceiling card appears.
    """,
    known_issues="#23029",
)
@agentic.variant(
    "api-empty-message",
    change="""
        While a long answer is running in a chat, the operator sends `POST /api/chat` to the gateway
        on localhost with the dashboard's session token and an empty message for that chat's slot.
        The gateway must answer 400 and nothing is added to the queue.
    """,
    known_issues="#4233",
)
@agentic.variant(
    "api-note-line",
    change="""
        The operator sends `POST /api/chat/slots/{slot}/note` for an open chat with a one-line text.
        The line shows in the transcript, no turn starts, and no "Thinking…" indicator appears.
    """,
    known_issues="#3248 #4366",
)
@agentic.variant(
    "api-script-banner",
    change="""
        The operator sends `POST /api/chat` with a short banner text as the message. The transcript
        row shows the banner, and the bubble is marked as sent by a script.
    """,
    known_issues="#29329 #30128",
)
def test_chat_queue_busy_send(tester):
    """Sending while the agent is busy: queued messages stay in order, none is lost or stuck

    As someone who types faster than my agent answers, I want to send more messages while it is
    still working, reorder or cancel them, and have every one run in the order I chose, so that I
    never lose a message or see a stuck "sending" or "thinking" state.
    """
    tester.play("""
        Open the dashboard, start a new chat in the test project, and leave Settings at their
        defaults. Send four short messages one after another as fast as you can, without waiting for
        replies: "one", "two", "three", "four".
    """)
    tester.play("""
        Send "Count from 1 to 40, one number per line, with a short comment on each." Leave the chat
        alone for 60 s while the agent answers, and watch the whole chat for warnings.
    """)
    tester.play("""
        Send "Write a 600-word story about a lighthouse." While it streams, queue three messages
        with the composer's Queue action (use the other key if Enter steers in your Settings):
        "queued A", "queued B", "queued C". Watch the queue band and the transcript position while
        the story keeps streaming.
    """)
    tester.play("""
        With the three cards still waiting, drag them into the order C, A, B. Then click the
        lightning (Run now) button on the third card.
    """)
    tester.play("""
        Start another long answer ("Write a 600-word story about a harbour."), queue "after stop 1"
        and "after stop 2", and press Stop once.
    """)
    tester.play("""
        Straight after that Stop, while the chat still shows it is stopping, type "typed while
        stopping" and send it. If the stopping window is too short, repeat with a new long answer.
    """)
    tester.play("""
        Start a long answer again. Attach notes.txt to the composer, type "Summarise this and
        compare it with @other.txt" and queue it. Reload the page, then cancel the queued card.
        Repeat the same queue and cancel with the chat open in a split pane.
    """)
    tester.play("""
        Send "Reply with the single word ready." and queue "second message" right behind it. Let the
        first turn finish and watch both replies.
    """)
    tester.play("""
        Start a long answer, queue "queued before goal", then run the `/goal` command with a
        one-line goal such as "list three colours".
    """)
    tester.play("""
        Attach the knowledge block to the composer and send "Use the attached notes" while the agent
        is busy with a long answer.
    """)
    tester.play("""
        Send a short question, and send a second message at the moment the reply is finishing (type
        it ahead and press send as the last words appear). Try up to five times to hit the moment.
    """)
    tester.play("""
        Open the same chat in a second browser tab. In the first tab start a long answer and queue
        three messages. In the second tab reorder the cards, then in the first tab edit the text of
        one queued message.
    """)
    tester.play("""
        Ask the agent to start two sub-agents that each wait 60 s and then report. While they run,
        type "Use the colour blue in your summary" and press Enter.
    """)
    tester.play("""
        When the parent agent is idle but a sub-agent is still running, queue two messages and click
        Run now on the second card only.
    """)
    tester.play("""
        Restart the gateway the way the dashboard offers. As soon as the dashboard reconnects, queue
        two messages: "after restart 1" and "after restart 2".
    """)

    tester.check("""
        Each of the four user bubbles appears exactly once, above its reply, and none stays marked
        "sending".
    """)
    tester.check('No "Message not confirmed" warning appears at any point during the 60 s answer.')
    tester.check("""
        The queue band appears with three cards, and the transcript stays pinned to the bottom as
        cards are added and the story streams.
    """)
    tester.check("""
        After the drag, the cards show the new order. Run now on the third card makes it run next,
        and the other two keep their new order.
    """)
    tester.check("""
        One Stop ends the running turn, and the two queued messages then run in the order they were
        queued.
    """)
    tester.check("""
        While the chat is stopping the composer accepts the text and sending it puts the message in
        the queue, where it runs afterwards.
    """)
    tester.check("""
        Cancelling the card returns the typed text, the file chip for notes.txt and the @other.txt
        mention to the composer, in the main chat after the reload and in the split pane.
    """)
    tester.check("""
        The first reply finishes and is finalised, then the second message starts and is answered.
    """)
    tester.check("""
        The queued message runs after the `/goal` command has finished, not before or during it.
    """)
    tester.check("""
        The queue card and the user bubble show only the text you typed, not the contents of the
        knowledge block.
    """)
    tester.check("""
        A message sent as the turn ends is queued and runs, and the chat never stays on "thinking".
    """)
    tester.check("""
        Order and text changes appear in both tabs, and the messages run in the new order with the
        edited text.
    """)
    tester.check("""
        The text steers the running turn (Steer is the default while sub-agents run) instead of
        waiting in the queue.
    """)
    tester.check("Only the card you clicked runs now. The other card stays queued until its turn.")
    tester.check("Both messages run after the restart, in order, and none is lost.")

    tester.look_for('A user bubble that shows twice, appears after its reply, or stays "sending".')
    tester.look_for("""
        Any "Message not confirmed" or "Stop Failed" style warning, and any "thinking" state that
        never ends.
    """)
    tester.look_for("The transcript jumping away from the bottom when a card is added or removed.")
    tester.look_for("""
        A queued card whose text differs from what was typed (for example, extra knowledge text).
    """)
