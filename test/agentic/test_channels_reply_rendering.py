"""Story channels-reply-rendering, for an AI tester. It has no gate, so it only reports. README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic

from .presets import linux


@agentic.story(
    priority="P1",
    sign_in="builder_id",
    operator_steps=[
        """
        Sign in to the test Slack workspace with its test member accounts (an owner and a second,
        non-owner member) when the story needs Slack's own pages.
        """,
        "Use the Telegram test bot and two Telegram test accounts on a phone or Telegram Desktop.",
        "Use the Discord test server, its test bot and two Discord test accounts.",
    ],
    known_issues="""
        #1043 #1051 #1467 #2178 #2756 #3212 #3712 #4669 #4670 #5112 #7849 #11257 #13494 #14313
        #14314 #18215 #19028 #19031 #19353 #25701 #28893
    """,
)
@linux
@agentic.budget(minutes=60)
@agentic.variant(
    "teams-long-and-throttled",
    change="""
        In Microsoft Teams ask for a reply longer than Teams allows, and make the first send get a
        429 once. The reply is cut at the tail, not rejected, and is delivered after the retry.
    """,
    known_issues="#3740 #10968",
)
def test_channels_reply_rendering(tester):
    """Long replies, code, tables and links read well in every chat app; the agent's choices show as
    buttons in chat apps and old buttons stay safe

    As someone reading the agent's answers in chat apps, I want long replies, code blocks, tables
    and links to arrive whole and readable, with secrets masked, so that I never get a broken fence,
    a cut link or a leaked token. As someone answering the agent from my phone, I want its [OPTIONS]
    choices to be buttons I can tap, and old buttons not to fire stale actions, so that I can steer
    the agent with one tap.
    """
    tester.play("""
        In Telegram and in Discord ask for a reply long enough to be split, with a code block
        crossing the split; block delivery of one part (drop the network for a second mid-send).
    """)
    tester.play("In Discord ask for a long code block with blank lines and indentation.")
    tester.play("""
        In Telegram and Discord ask the agent to repeat a fake secret (a string shaped like a
        token).
    """)
    tester.play("In Discord ask for a long message where a fake token falls on the split point.")
    tester.play("""
        Ask for a markdown table in Slack, Discord and Telegram; then a line with pipes that is not
        a table in Telegram.
    """)
    tester.play("""
        Ask the agent to send a Wikipedia link that ends in (…) to Slack and to Telegram.
    """)
    tester.play("Ask the agent in Slack to reply with text glued after [OPTIONS: a | b].")
    tester.play("""
        In a dashboard chat get a reply with OPTIONS, link the chat to Slack after the turn ends,
        send another message, then click the old button.
    """)
    tester.play("Ask the agent to send_message [OPTIONS: a | b] to Slack, then to Telegram.")
    tester.play("""
        Get a long, chunked channel reply that ends with [OPTIONS: a | b] and has a stray (OPTIONS)
        in the text.
    """)
    tester.play("Ask for more options than the channel's max_buttons.")
    tester.play("""
        In Telegram, get options with long labels; later, after the buttons rotate, press an old
        button.
    """)
    tester.play("In Discord get a reply with a long [OPTIONS] choice and pick it.")

    tester.check("""
        Every piece renders with balanced fences, and the missing part is marked by a notice.
    """)
    tester.check("The Discord code block stays fenced, with blank lines and indentation kept.")
    tester.check("The fake secret is replaced by a placeholder with a redaction notice.")
    tester.check("The token is redacted in both chunks.")
    tester.check("Each app shows a readable table; the non-table pipes show as text.")
    tester.check("The full URL, including the closing bracket, is kept.")
    tester.check("Buttons render and the trailing text is moved above them.")
    tester.check("""
        Buttons appear after linking; spent options no longer act, and the stale click is handled
        with a message.
    """)
    tester.check("""
        Slack gets real buttons; Telegram (a proactive non-Slack send) gets a numbered list.
    """)
    tester.check("The choices are shown after the chunked reply.")
    tester.check("The overflow options arrive as numbered text.")
    tester.check("Long Telegram labels get one button per row, and the old button is refused.")
    tester.check("The agent receives the full choice text, not the cut label.")

    tester.look_for("Formatting that differs between apps for the same reply.")
    tester.look_for("A button that acts twice, or acts on a different turn than it was shown for.")
