"""Story chat-options-and-questions, for an AI tester. It has no gate, so it only reports. README.md says how to read it.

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
        Use the real agent backend and a disposable test project. Keep a second disposable folder
        that is not a git repository for the follow-up suggestion step.
        """,
        """
        Set the chat's trust level to Normal so that a file-writing shell command asks for approval.
        """,
    ],
    known_issues="""
        #17948 #2131 #368 #2179 #9174 #11371 #25636 #24766 #10615 #6324 #6092 #464 #844 #15250 #9950
        #14152 #11792 #13196 #2903 #461 #19131 #2703 #9552 #10084 #26023 #28849 #6136 #6073 #14035
    """,
)
@linux
@agentic.budget(minutes=45)
@agentic.variant(
    "options-after-compaction",
    change="""
        End a turn with [OPTIONS: Left | Right]. Force a context compaction with the compact
        command, then reload the page while the silent auto-nudge reply follows. The chips must
        still show after the reload and after the auto-nudge reply.
    """,
    known_issues="#25636",
)
@agentic.variant(
    "options-then-tool",
    change="""
        Send "Offer [OPTIONS: A | B], then wait for my answer", click neither chip, and send "Now
        list the files in this project with the shell." Send one more plain message after the tool
        has run. The old chips must disappear as soon as a newer reply or tool call exists, and the
        chat must show no "Waiting" card for the older turn.
    """,
    known_issues="#24766 #10615",
)
@agentic.variant(
    "chips-when-network-is-down",
    change="""
        The operator cuts the network between the browser and the gateway. Click a chip, then bring
        the network back. The chips must return and nothing must be sent twice. Repeat with your own
        text typed in the composer before you select and unselect a chip: your text must stay
        intact.
    """,
    known_issues="#6324 #6092",
)
@agentic.variant(
    "question-card-survives-nudges",
    change="""
        The operator makes the chat go through 10 automatic nudge cycles while an ask_question card
        is open, then reload the page. The card must still show after the nudges and the reload.
        Dismiss must remove it for good, also after another reload.
    """,
    known_issues="#9950 #14152",
)
@agentic.variant(
    "several-pending-approvals",
    change="""
        Send a request that makes the agent ask for approval of several different shell commands in
        a row, and leave them all pending. The card must offer "Approve all N" and "Reject all N"
        with a preview of the commands, "Reject once" must leave the other approvals still asking,
        and a new approval must play the approval chime.
    """,
    known_issues="#6136 #6073 #14035",
)
def test_chat_options_and_questions(tester):
    """Answer buttons, question cards, follow-up suggestions and Reject on an approval

    As someone who answers the agent by clicking, I want option chips, question cards, follow-up
    suggestions and approval buttons to show up cleanly and send exactly what I picked, so that I
    can steer the agent without typing and without a stray click sending the wrong thing.
    """
    tester.play("""
        Open the dashboard, start a new chat in the test project and send "Answer in one sentence:
        which colour should I paint a door? End your reply with exactly this line: [OPTIONS: Red |
        Green | Blue]". Wait for the reply and the answer chips.
    """)
    tester.play("""
        Click the Red chip, then the Blue chip. Then click Red again, slower than a double-click,
        and click Red once more.
    """)
    tester.play("""
        Click Send in the chip bar. Wait for the reply, then send "Say hello." and wait for that
        reply.
    """)
    tester.play("""
        Send "End your next reply with exactly this line, with OPTION in the singular: [OPTION: Yes
        | No]". Click Yes, then click No.
    """)
    tester.play("""
        Send "Ask me one question. End with this line: [OPTIONS: Use [x] | Skip] and write the words
        then go on straight after the closing bracket, on the same line." Watch the reply while it
        streams. Then send "Reply with one line that ends in [OPTIONS: Yes | No】 using the fullwidth
        closing bracket, and a second line with the marker `[OPTIONS: not | a chip]` inside
        backticks."
    """)
    tester.play("""
        Send "Reply with the text [OPTIONS: A | B then check arr[0] and no closing bracket, then one
        more sentence." Read the reply.
    """)
    tester.play("""
        Send "Offer three options. Make the first option a sentence of about 300 characters." Hover
        the long chip, then double-click the second chip.
    """)
    tester.play("""
        Send "End your reply with exactly this line: [OPTIONS: Alpha | Beta]". Click into the
        composer, make sure it is empty, and press Tab.
    """)
    tester.play("""
        Send "Use your suggest_followup tool to offer three follow-up suggestions about tides."
        Click Start on one suggestion and look at the other two. Ask for three more suggestions and
        click "Add to this session" on one of them.
    """)
    tester.play("""
        Open a new chat in the folder that is not a git repository, ask for follow-up suggestions
        the same way, and click "Add to this session", then "Start in new chat" on another
        suggestion.
    """)
    tester.play("""
        In Settings turn the MCP pool off. In a chat send "Use your ask_question tool to ask me
        which fruit I prefer, with the choices apple and pear, then tell me what I picked." Answer
        on the card. Turn the MCP pool on and repeat.
    """)
    tester.play("""
        Repeat the ask_question request twice: the first time press Dismiss on the card, the second
        time ignore the card and type "pear, please" in the composer instead. Read what the agent
        says each time.
    """)
    tester.play("""
        Send "Use your ask_question tool with three separate questions. Give the first question the
        choices [OPTIONS: One | Two]." Answer the questions one at a time.
    """)
    tester.play("""
        Send "Create a file called reject-test.txt in this project with the shell, containing the
        word hi." When the approval card appears, click Reject.
    """)

    tester.check("""
        Both clicked chips show highlighted and Send sends both choices in one message. Clicking Red
        slowly adds it, then removes it. After the next turn the old chips are gone and only the
        newest reply's chips are shown.
    """)
    tester.check("""
        A double-click on a chip sends it at once. A 300-character option is clamped to a few lines
        and an instant tip shows its full text on hover.
    """)
    tester.check("With a single [OPTION: ...] marker, clicking Yes then No sends only one pick.")
    tester.check("""
        Chips stay intact for `Use [x]` and for the fullwidth closing bracket. The words after the
        closing bracket go on the next line. The backticked marker shows as plain code and makes no
        chips. The raw [OPTIONS: text never shows while the reply streams.
    """)
    tester.check("""
        An unterminated [OPTIONS: A | B then check arr[0] shows no chips and the prose after it
        stays visible.
    """)
    tester.check("""
        Tab on an empty composer fills the first option (Alpha) into the composer and does not send
        it.
    """)
    tester.check("Starting one follow-up suggestion leaves the other suggestions in place.")
    tester.check("""
        "Add to this session" only pre-fills the composer and sends nothing. "Start in new chat"
        works in a folder that is not a git repository.
    """)
    tester.check("""
        The ask_question card appears with the MCP pool off and on. After the answer the same turn
        continues, and the answer is a tool result, not a user bubble.
    """)
    tester.check("""
        Dismiss tells the agent the question was dismissed. Typing in the composer instead tells the
        agent you replied in chat.
    """)
    tester.check("""
        The multi-question card shows one question at a time with the composer visible, and no chip
        appears twice.
    """)
    tester.check("Reject stops the agent. It does not retry the same work.")

    tester.look_for("Chips that are sent twice, or a pick that is lost.")
    tester.look_for("Raw [OPTIONS: text flashing on screen while a reply streams.")
    tester.look_for("Chips from an older reply that stay clickable.")
    tester.look_for("""
        A question card that sends a user bubble, or a turn that stops after the answer.
    """)
