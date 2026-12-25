"""Story chat-streaming-and-scroll, for an AI tester. It has no gate, so it only reports. README.md says how to read it.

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
        Before the story, load two test sessions into the crew: chat A with 100 short turns, and a
        very long session of about 5000 messages that reaches past the archive boundary. Name them
        "Long A" and "Very long".
        """,
        'Keep a second normal chat named "Chat B" with a few messages.',
        "Use the real model service; ask for the long prompts below as written.",
    ],
    known_issues="""
        #1089 #966 #8214 #7380 #18508 #18047 #24604 #5404 #7916 #2882 #8581 #1308 #25776 #9643
        #12733 #13318 #3425 #12984 #732 #747 #16585
    """,
)
@linux
@agentic.budget(minutes=50)
@agentic.variant(
    "firefox-long-reply",
    change="""
        Run the same story in Firefox. Send "Write a 1500-word essay about tides, in 30 short
        paragraphs." and do not touch the scroll bar. The view must stay pinned to the bottom for
        the whole streamed reply.
    """,
    known_issues="#19978",
)
@agentic.variant(
    "phone-activity-panel",
    change="""
        Open the same chat on the test phone and toggle the activity panel. The chat must fill the
        phone screen, and the activity panel must open and close without breaking the layout.
    """,
    machines=["macos-arm64", "phone"],
    known_issues="#732 #747",
    also={"placement": "phone"},
)
def test_chat_streaming_and_scroll(tester):
    """Reading a streaming chat: smooth reveal, scroll position, long sessions, drafts and layout

    As someone who reads long streamed answers while scrolling around a chat, I want the view to
    stay where I put it, long sessions to load quickly and my drafts to stay put, so that I can
    read, scroll back and switch chats without losing my place.
    """
    tester.play("""
        Open the dashboard and a new chat. Send "Write a long reply with three headings, a table of
        10 rows, an image of a small diagram you create in this folder, a 30-line python code block,
        and a diff of a change to README.md." Watch it arrive.
    """)
    tester.play("""
        Send "Write a 1500-word essay about tides, in 30 short paragraphs." While it streams, scroll
        up a few screens and wait 10 s, then scroll back to the bottom and keep watching until the
        turn ends.
    """)
    tester.play("""
        Open "Long A" (100 turns) and scroll to the bottom. Send "Reply with ok." with the view at
        the bottom.
    """)
    tester.play("""
        In "Long A", open the chat minimap, hover a marker and read the preview, then click a
        marker.
    """)
    tester.play("""
        Open "Very long" and note how long it takes to show. Scroll to the top, then repeat several
        times, each time waiting for older messages to load, until you pass the archive boundary.
    """)
    tester.play("""
        In "Long A", scroll up about ten turns, then switch to Chat B and straight back to "Long A",
        twice, quickly.
    """)
    tester.play("""
        In "Long A", type "draft for A" in the composer without sending. Switch to Chat B, open
        Settings, come back to the chat list, open "Long A", then reload the page and open both
        chats again.
    """)
    tester.play("""
        In Settings turn off the option that jumps to the bottom when you send. In "Long A", scroll
        up five turns and send "Reply with ok."
    """)
    tester.play("""
        In Settings set Content Width to compact, then comfortable, then full. After each, paste a
        600-character line of text as a prompt (do not send) and look at the bubble in a sent
        message of the same length.
    """)
    tester.play("""
        In Settings choose the Light theme. Send "Write a 1000-word story." and, while it runs, send
        "Then summarise it in one line." so that it queues. Look at the queue card and its buttons.
    """)
    tester.play("""
        In Settings raise the Chat font size two steps. Look at a chat holding normal text, code, a
        table, tool chips and the composer.
    """)
    tester.play("""
        Resize the browser window to 800 px wide and toggle the activity panel on and off.
    """)
    tester.play("""
        Set the send key to Enter in Settings. Resize the window narrower than 768 px, type "narrow
        test" in the composer and press Enter.
    """)

    tester.check("""
        The reply is revealed smoothly with no flash and no row remount, a loader is visible during
        tool waits, and the diff arrives as a folded chip.
    """)
    tester.check("""
        While scrolled up mid-stream, the view stays put; scrolling back to the bottom re-engages
        follow, and the footer is visible when the turn ends.
    """)
    tester.check("Sending a prompt at the bottom of a long chat does not make the view jump.")
    tester.check("""
        The minimap shows markers for the 100 turns, hovering a marker shows a preview, and clicking
        a marker jumps to that turn.
    """)
    tester.check("""
        The very long session opens fast, older pages load behind a spinner as you scroll up, and
        scrolling continues past the archive boundary with no message missing.
    """)
    tester.check("""
        "Long A" restores your reading position on return, and Chat B never briefly shows messages
        from "Long A".
    """)
    tester.check("""
        The draft "draft for A" is still in "Long A" after switching, another page and reload, and
        Chat B's composer is empty.
    """)
    tester.check("""
        With jump-to-bottom turned off, sending while scrolled up keeps the reading position.
    """)
    tester.check("The user bubble gets wider at each Content Width step, past the old 550 px cap.")
    tester.check("""
        In the Light theme the queued message's card shows all its buttons, readable and visible.
    """)
    tester.check("Text, code, tables, chips and the composer all grow with the Chat font size.")
    tester.check("""
        At 800 px wide the chat works and the activity panel toggles without breaking the layout.
    """)
    tester.check("Below 768 px wide with Enter as the send key, pressing Enter sends the message.")

    tester.look_for("Flicker, blank gaps or a sudden jump while a long reply streams.")
    tester.look_for("""
        The scroll position after every chat switch, even when it looks right at first.
    """)
    tester.look_for("Whether older pages of the very long session ever load twice or leave a gap.")
    tester.look_for("Layout breaks at other widths between 360 px and 1280 px.")
