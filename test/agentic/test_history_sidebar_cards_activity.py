"""Story history-sidebar-cards-activity, for an AI tester. It has no gate, so it only reports. README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic

from .presets import linux_mac_and_windows


@agentic.story(
    priority="P1",
    sign_in="builder_id",
    operator_steps=[
        """
        Seed one chat whose last reply with an options line is older than 7 days, or point the
        tester to an old one in the history.
        """,
    ],
    known_issues="""
        #30009 #20741 #23301 #23566 #4340 #1786 #1475 #1315 #18265 #25757 #17544 #23341 #26588
        #27308 #30394 #30224
    """,
)
@linux_mac_and_windows
@agentic.budget(minutes=50)
@agentic.variant(
    "keyboard-only",
    change="""
        Do the hover-card and toolbar steps with the keyboard only (Tab and arrow keys). Every
        action reached by hover must be reachable by focus and be announced by a screen reader.
    """,
)
def test_history_sidebar_cards_activity(tester):
    """Read what each chat is doing from the sidebar and act on it

    As someone running several agents at once, I want sidebar rows, hover cards, unread marks and
    previews to show what each chat is doing and let me answer it, so that I can steer many chats
    without opening each one.
    """
    tester.play("""
        Start a chat that asks for a tool approval and another that asks you a question, and leave
        both unanswered. Hover each sidebar row with the mouse.
    """)
    tester.play("""
        Open the sidebar menu (⋮), choose Broadcast message…, tick "in progress", write a message
        and send it. Have one chat running, one idle and one unticked.
    """)
    tester.play("""
        Create a cron job that runs in a chat, close that cron chat's tab, then open the Schedule
        page and click View last result on the job.
    """)
    tester.play("""
        Close a Bot thread (a chat that a messaging channel feeds). Wait until the bot receives new
        messages, then reopen the thread.
    """)
    tester.play("""
        With the sidebar open change the operating system time zone to one a day apart, and wait a
        minute.
    """)
    tester.play("Collapse the sidebar. Hover the sidebar toggle.")
    tester.play("""
        Open a row's ⋯ menu and choose Mark as unread. Then press the arrow keys with the sidebar
        focused.
    """)
    tester.play("""
        Click a row, then move the mouse away from the row. Then press Tab until focus reaches the
        row.
    """)
    tester.play("""
        In Settings → Display turn the Sidebar unread dot off. Look at the rows and at the folder
        counts.
    """)
    tester.play('In Settings → Chat → Sessions turn on "open in tab". Click a row in the sidebar.')
    tester.play("""
        Hover an unpinned row that sits right under the pinned group. Fork a pinned chat.
    """)
    tester.play("""
        In a chat arm a goal loop and wait for one cycle. Look at the sidebar row and its tooltip.
    """)
    tester.play("""
        Open the chat prepared by the operator whose last reply with an options line is over 7 days
        old. Look at the waiting counts.
    """)
    tester.play("""
        Steer a running turn by typing into it. Run a cron job inside a chat. Read the sidebar
        previews of both chats.
    """)

    tester.check("""
        A card opens beside the row with the recap or last reply, every ask in full and a
        quick-reply box. Approve and Deny work from the card.
    """)
    tester.check("""
        Running chats receive the message as a steer, idle chats start a new turn and unticked chats
        get nothing.
    """)
    tester.check("""
        The chat opens and stays open, and it is not closed again by the tab-restore logic.
    """)
    tester.check("Reopening lands at the last-read marker, not at the top or the very bottom.")
    tester.check("The sidebar groups say Today and Yesterday correctly for the new time zone.")
    tester.check("The Recents list shows on hover and clicking an entry switches to that chat.")
    tester.check("Mark as unread does not open the chat. The arrow keys move between rows.")
    tester.check("""
        The row toolbar hides when the mouse leaves and shows when the row has keyboard focus.
    """)
    tester.check("The dots on the rows are gone and the folder counts stay.")
    tester.check("A click on a sidebar row opens the chat in a new tab.")
    tester.check("""
        There is no double divider between the pinned and unpinned rows while hovering or after the
        fork.
    """)
    tester.check("The sidebar row shows a loop icon and the tooltip gives the cycle count.")
    tester.check("The old chat is not counted as waiting.")
    tester.check("""
        The previews show neither the steer acknowledgement text nor the cron run marker text.
    """)

    tester.look_for("A hover card that covers the row you are trying to click.")
    tester.look_for("Counts that disagree between the sidebar, the tab title and the board.")
