"""Story chat-edit-fork-and-pin, for an AI tester. It has no gate, so it only reports. README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic

from .presets import linux


@agentic.story(
    priority="P0",
    sign_in="idc",
    operator_steps=[
        "Use the real agent backend and a disposable test project.",
        """
        Prepare a second chat of more than 300 messages in the test project (a saved fixture chat is
        fine) for the fork step.
        """,
        """
        For the regenerate step, be ready to stop the chat's agent runtime from a terminal so that
        new turns fail, and to restore it. Prepare one reply whose version list is already full.
        """,
        """
        For the pinned prompt banner step, prepare one chat that loops on its own (a recurring
        auto-nudge), and one image file to send alone.
        """,
        """
        Use the real agent backend and a disposable test project. Have a rich-text editor (a word
        processor or an online document editor) and a plain text editor open on the test machine.
        """,
    ],
    known_issues="""
        #1676 #3894 #5142 #6555 #7894 #8040 #8047 #8145 #8565 #8947 #8990 #9687 #9879 #10503 #10582
        #10589 #13949 #14200 #14968 #16970 #16977 #18838 #19871 #21222 #21961 #23356 #23769 #25292
        #25834 #26157
    """,
)
@linux
@agentic.budget(minutes=75)
@agentic.variant(
    "claude-edit-keeps-tool-calls",
    change="""
        Use the Claude backend. In a chat where the agent has already run a tool, edit an earlier
        message and send it. The earlier tool calls must stay in the agent's context: ask "What did
        the last tool call return?" and the answer must match.
    """,
    known_issues="#19871",
)
@agentic.variant(
    "plain-http-copy",
    change="""
        Open the dashboard through the machine's network address over plain HTTP instead of
        localhost, and click a message's Copy button and the table's CSV copy button. The text must
        reach the clipboard. If the browser blocks clipboard access (deny the clipboard permission),
        the button must not say "Copied".
    """,
    known_issues="#10503",
)
@agentic.variant(
    "social-share-off",
    change="""
        The operator pins the capability social_share off in the dashboard configuration and reloads
        the page. Open Share on a reply: the dialog must still offer Download PNG and Copy PNG, and
        must show no X or LinkedIn buttons.
    """,
    known_issues="#8565",
)
def test_chat_edit_fork_and_pin(tester):
    """Edit an earlier message, fork, regenerate and pin without losing the chat; copy, share and
    select text from messages

    As someone who goes back to change a conversation, I want to edit an earlier message, fork it,
    regenerate a reply and pin what matters, so that I can try another path without losing the chat
    I already have. As someone who takes answers out of the chat, I want to copy, quote, share and
    select text from messages in the form I need, so that I can paste clean text, tables and cards
    into other tools.
    """
    tester.play("""
        Open the dashboard and start a new chat in the test project. Rename it "Edit test", give it
        a colour and move it into a folder.
    """)
    tester.play("""
        Send five turns, one at a time: "Turn 1: say hi.", "Turn 2: Remember the code word
        PELICAN.", "Turn 3: Remember the code word WALRUS.", "Turn 4: say ok.", "Turn 5: say ok."
    """)
    tester.play("""
        Hover message 2, choose Edit, change the text to "Turn 2: Remember the code word HERON." and
        send it.
    """)
    tester.play('Send "List every code word I gave you." and read the reply.')
    tester.play("""
        Open the chat of more than 300 messages. Type "do not send this draft" in the composer,
        hover a reply near message 40 and choose Fork.
    """)
    tester.play("Look at the forked chat: scroll to its last message and look at the composer.")
    tester.play("""
        Back in "Edit test", ask the operator to break the agent runtime and click Regenerate on the
        latest reply. Restore the runtime. Then open the reply whose version list is full, switch to
        its oldest version, ask the operator to break the runtime again and click Regenerate.
    """)
    tester.play("""
        Hover a message, choose Pin, then reload the page and open the same chat in a second browser
        tab. Send a new message and pin it at once, before its reply arrives.
    """)
    tester.play("""
        Open the Pins tab in the side panel. On a pinned message click Copy, then click Copy link.
    """)
    tester.play("""
        Send a long prompt of about 20 lines and look at the pinned prompt banner at the top of the
        chat, then hover it. Send an image alone with no text. Open the looping chat and look at the
        banner again. Click the banner.
    """)
    tester.play("""
        In Settings turn Feature Preview on, turn on the Tail-only Fork preview, then open the menu
        of a message in a chat.
    """)
    tester.play('Start an incognito chat, send "Say hi." and fork it from the reply.')
    tester.play("Keep pinning messages in one chat until you pass the pin limit.")
    tester.play("""
        Open the dashboard, start a new chat in the test project and send "Reply with: a short
        paragraph, a link to https://example.com/docs, a blockquote, a 3 by 3 markdown table where
        one cell holds a comma and another holds a double quote, and a line with the fake key
        sk-test-1234567890abcdef."
    """)
    tester.play("""
        Hover your own message, then hover the assistant reply, and look at the buttons that appear.
    """)
    tester.play("""
        Double-click a word in your own message. Then open Settings, Chat, Transcript, turn on the
        setting that makes a double-click edit a message, and double-click the word again.
    """)
    tester.play("""
        On the reply open the More menu and choose Share. Look at the dialog. Click Download PNG,
        Copy PNG, and the X and LinkedIn buttons. Close the pages they open and post nothing.
    """)
    tester.play("""
        Right-click the reply and choose Copy as rich text, then paste it into the rich-text editor.
        Right-click the link in the reply.
    """)
    tester.play("""
        Copy the table as CSV, paste it into the plain text editor and open the text in a
        spreadsheet app.
    """)
    tester.play("Hover the blockquote, click its copy button and paste.")
    tester.play("""
        Send "Write a 600-word essay about tides." While it streams, select a few words of the
        reply. Repeat in a direct message chat and in a split view with a side chat.
    """)
    tester.play("""
        In Settings turn on copy on select. Select some reply text with the mouse and paste it into
        the composer.
    """)

    tester.check("""
        After the edit, turns 3 to 5 are gone, the agent runs again from message 2, and the title,
        folder and colour are unchanged.
    """)
    tester.check("""
        The reply to "List every code word" names only HERON. The agent knows nothing of the removed
        turns.
    """)
    tester.check("""
        The fork holds the history up to exactly that reply and no later message. The draft stays in
        the composer and is not sent.
    """)
    tester.check("""
        When the runtime is broken, Regenerate leaves the old reply in place. Regenerating from the
        oldest version of a full list keeps that version.
    """)
    tester.check("""
        The pin survives the reload, shows in the second tab and in the Pins tab. A message you just
        sent can be pinned at once.
    """)
    tester.check("""
        The banner is one line and peeks to 3 lines on hover. An image-only prompt shows a
        thumbnail. In the looping chat the banner pins the last real prompt, not a nudge. Clicking
        the banner glides to that row.
    """)
    tester.check("""
        The message menu offers "Fork with later messages only" and "Fork with earlier messages",
        each with a short explanation.
    """)
    tester.check("Forking an incognito session succeeds.")
    tester.check("Copy and Copy link in the Pins panel each show a green check.")
    tester.check("Pinning past the limit shows a message that says the limit is reached.")
    tester.check("Copy shows on hover over a message, and Quote and More are available.")
    tester.check("No reaction button appears when hovering a message.")
    tester.check("""
        A double-click on a word selects the word. With the setting on, the double-click opens the
        editor instead.
    """)
    tester.check("""
        The Share dialog shows a branded card, with Download PNG, Copy PNG, X and LinkedIn buttons,
        and a warning that the reply may hold a sensitive value because of the fake key.
    """)
    tester.check("""
        The pasted rich text is clean and formatted. The link's context menu offers "Open link in
        new tab".
    """)
    tester.check("""
        The pasted CSV is valid RFC 4180: the cell with a comma is in quotes and the double quote is
        doubled.
    """)
    tester.check("Copying the blockquote copies its quote text.")
    tester.check("""
        Quote, Ask in Side Chat and Copy appear for the selection and stay while the reply keeps
        streaming, in the main chat, the direct message chat and the split view.
    """)
    tester.check("With copy on select on, the selected text is on the clipboard at once.")

    tester.look_for("""
        Turns after the edited message that still show, or the agent remembering WALRUS.
    """)
    tester.look_for("A draft that is sent by the fork.")
    tester.look_for("A regenerate that deletes the old reply when the backend fails.")
    tester.look_for("A banner that grows past 3 lines or jumps to the wrong row.")
    tester.look_for("A selection toolbar that vanishes as new text streams in.")
    tester.look_for("A CSV cell that breaks into two columns.")
    tester.look_for("A Share card that shows the fake key without a warning.")
