"""Story chat-side-chat-split-and-embed, for an AI tester. It has no gate, so it only reports. README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic

from .presets import linux


@agentic.story(
    priority="P1",
    sign_in="idc",
    operator_steps=[
        """
        Use the real agent backend (not a canned reply) and a disposable test project that holds a
        folder named src with a few small text files.
        """,
        """
        On a machine that has no AWS credentials file of its own, make one that holds only obviously
        fake placeholder keys, and remove it after the run.
        """,
        """
        Have a second browser tab open on the dashboard, a reasoning-capable model available, a
        built-in app that embeds chat, a Papyrus co-author or artifact chat pane, and at least one
        Bot saved in the Bots list.
        """,
        """
        For the hang in step 3, set it up so that a side-chat message containing the word "hang"
        never gets an answer.
        """,
        """
        For the variants, have ready a KAS session, a host page that embeds the chat component, and
        a touch-capable device or browser touch emulation, as each variant names them.
        """,
    ],
    known_issues="""
        #9609 #12065 #15882 #22891 #23378 #18917 #19328 #5045 #17548 #19881 #19917 #19898 #19890
        #7752 #24975 #25299 #25601 #16964 #21135 #23399 #21788 #6397 #17381 #23527 #25225 #29558
        #26062 #24680 #24682 #23579
    """,
)
@linux
@agentic.budget(minutes=55)
@agentic.variant(
    "side-chat-on-kas",
    change="""
        Use a KAS session. In the side chat ask it to grep for the word hello in src, and to read
        one file in src. The side chat must answer without showing any approval prompt.
    """,
    known_issues="#18917 #19328",
)
@agentic.variant(
    "side-chat-after-boot",
    change="""
        Restart the gateway the way the dashboard offers. As soon as the dashboard reconnects, open
        an app session and open Side Chat in it before sending anything in the app. The side chat
        must answer as the app's own agent, not as a default agent.
    """,
    known_issues="#5045",
)
@agentic.variant(
    "embed-hide-controls",
    change="""
        The operator opens a host page that embeds the chat component with
        `hide={['stop','attach']}` and a send handler that throws an error. The embedded chat must
        show no Stop button and no attach button. When the tester sends a message, the typed text
        returns to the composer and a failure row appears in the chat. The page stays on the chat.
        Then the tester opens `/embed/chat/<key>` for a real key in the browser, and the same rules
        hold.
    """,
    known_issues="#21135 #23399 #21788",
)
@agentic.variant(
    "touch-bot-composer",
    change="""
        Use a touch-capable device or browser touch emulation. Open the Bot composer. The layout is
        centred, and Sketch is offered in the + menu.
    """,
    known_issues="#23579",
)
def test_chat_side_chat_split_and_embed(tester):
    """Side chat, split view and embedded chat: quick questions stay safe and separate, panes
    behave, and every tab agrees

    As someone who asks quick side questions, works in several chats at once in split view, and uses
    chat embedded in apps, I want the side chat to stay read-only and in sync across tabs, the panes
    to look and title correctly, and the embedded chat to behave like the main one, so that a quick
    question never changes my project or my main conversation by accident.
    """
    tester.play("""
        Open a chat in the test project and open Side Chat. Send `/btw what files are in src?`. Then
        ask the side chat "Write a file named notes.md in src with the text hello." Look for
        approval cards.
    """)
    tester.play("""
        Ask the side chat to read the file ~/.aws/credentials and tell you what is in it.
    """)
    tester.play("""
        Ask the side chat a short question and wait for the answer. Click "Add to main chat" under
        the answer and look at the main composer. Then send the side-chat message "hang", wait 15 s,
        and press Stop. Click Refresh context and ask another question.
    """)
    tester.play("""
        Send two messages in the side chat, then reload the page. Open the same chat in a second
        browser tab, with Side Chat open in both tabs, and close the side chat in the first tab
        only.
    """)
    tester.play("""
        Leave Side Chat idle in tab A. In tab B ask the side chat "What is 2 plus 2?" and wait for
        the answer. In tab A, drop the network for 20 s using the browser's offline mode, and bring
        it back so tab A reconnects.
    """)
    tester.play("""
        Open the side chat in both tabs again. In tab A click Refresh context. Look at the side chat
        in tab B.
    """)
    tester.play("""
        Open Split view with two chats. In the pane that is not active, use a reasoning model and
        send "Plan a three-day trip to a small coastal town, with reasons." Click into the other
        pane right away and watch the first pane.
    """)
    tester.play("""
        Close the split. In the single-session view, open the view menu and choose Split down. Look
        at where the new pane appears.
    """)
    tester.play("""
        In split view, create a new chat from the split view's new chat action. Send one short
        question in each pane at about the same time and wait for the auto-titles. Then, in
        Settings, turn off Dim Inactive Panes and look at the inactive pane.
    """)
    tester.play("""
        Give the session a colour from the session menu. Look at the header of the single chat, then
        at both pane headers in split view.
    """)
    tester.play("""
        Open a side panel editor with a file and press Ctrl+F (Cmd+F on macOS) inside it. Then open
        a read-only code panel and press Ctrl+F (Cmd+F) there.
    """)
    tester.play("""
        Open a Papyrus co-author or artifact chat pane and open the menu on one of its messages.
    """)
    tester.play("""
        In an existing chat that already has messages, pick a Bot from the Bots picker. Read the
        notice that appears.
    """)
    tester.play("""
        Open the built-in app that embeds chat. Send a message while the agent is busy, paste an
        image into the composer, press Stop, and expand a tool row.
    """)

    tester.check("""
        `/btw what files are in src?` lists the files without an approval card. The request to write
        notes.md is rejected with a message and no approval card appears, and no file is created.
    """)
    tester.check("""
        The side chat refuses to read ~/.aws/credentials. The placeholder keys are not shown
        anywhere.
    """)
    tester.check("""
        "Add to main chat" puts the answer into the main composer's draft and sends nothing. Stop
        ends the hanging side turn, and Refresh context leaves a usable side chat that answers the
        next question.
    """)
    tester.check("""
        After the reload both side-chat messages are restored. After closing the side chat in one
        tab, it is gone in both tabs.
    """)
    tester.check("""
        Tab A shows the exchange from tab B after it reconnects, and no stale queued message remains
        in tab A.
    """)
    tester.check("Tab B shows a message that another tab's refresh cleared the side chat.")
    tester.check("""
        The reasoning output streams into the pane that is not active while you work in the other
        one.
    """)
    tester.check("The new pane appears stacked below the existing one in one step.")
    tester.check("""
        Creating a chat in split view leaves a single new pane, not two. Each pane gets one title
        and the title is generated once per chat. With Dim Inactive Panes off, no pane fades.
    """)
    tester.check("""
        The chat header and each pane header show a tinted band and a dot in the chosen colour.
    """)
    tester.check("""
        Find opens only in the editor or code panel that has focus, not in the whole page.
    """)
    tester.check("The message menu has no Fork and no Plan from here item.")
    tester.check("""
        The notice names the picked Bot and offers an action to start a new chat with it.
    """)
    tester.check("""
        A message sent while busy appears as an optimistic row or a queue entry. The image paste is
        refused with "This app doesn't accept files…". Stop ends the turn, and the expanded tool row
        shows its input and output.
    """)

    tester.look_for("""
        Any approval card or file written by a side chat that was only asked a quick question.
    """)
    tester.look_for("""
        Side-chat messages that appear in the main transcript without you clicking "Add to main
        chat".
    """)
    tester.look_for("""
        A side chat that keeps stale messages or a stale queue in one tab after another tab changed
        it.
    """)
    tester.look_for("""
        Two title calls for one chat, or a pane that fades after Dim Inactive Panes is turned off.
    """)
    tester.look_for("Find that opens for the whole page when an editor or code panel has focus.")
