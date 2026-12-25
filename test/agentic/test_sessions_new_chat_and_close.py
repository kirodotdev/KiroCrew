"""Story sessions-new-chat-and-close, for an AI tester. It has no gate, so it only reports. README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic

from .presets import linux_mac_and_windows


@agentic.story(
    priority="P0",
    sign_in="builder_id",
    operator_steps=[
        """
        Before the failed-create step, make the model backend refuse new chats (for example block
        its network address with the host firewall) and undo that afterwards.
        """,
        """
        Before the Delete all step, make one closed session's folder in the data home read-only so
        its delete fails, and restore it afterwards.
        """,
    ],
    known_issues="""
        #69 #1106 #936 #11864 #23299 #15592 #22818 #22989 #23501 #11225 #14374 #23033 #23079 #23297
        #19553 #19640 #18373 #21426 #21978 #18003 #18136 #26128 #10397 #16435 #20807 #23638
    """,
)
@linux_mac_and_windows
@agentic.budget(minutes=45)
@agentic.variant(
    "non-english-title",
    change="""
        Switch the dashboard language to German first, then repeat step 2. The temporary title and
        the generated title should both be in German.
    """,
)
def test_sessions_new_chat_and_close(tester):
    """Start, fork and close chats without ghosts, duplicates or hangs

    As someone who opens and closes many chats a day, I want creating, forking, closing and deleting
    a chat to do exactly what I asked once, so that I never end up with ghost tabs, duplicate chats
    or a stuck session.
    """
    tester.play("""
        In one dashboard tab, open a chat and send two messages one right after the other without
        waiting for the first reply (for example "Count slowly from 1 to 10" and then "Now say
        done").
    """)
    tester.play("""
        Click New and send "Say hello and tell me one thing you can do for me." as the first
        message. Watch the sidebar title from the moment you press Enter until the reply ends, and
        note the language of the title.
    """)
    tester.play("""
        Click New and paste only a web address (for example https://example.com/docs) as the first
        message. Let the first reply finish and watch the sidebar title.
    """)
    tester.play("""
        Count the folders in the sessions folder of the data home. Then, with the model backend made
        to refuse new chats (see the operator step), click New and send a message. Count the folders
        again.
    """)
    tester.play("""
        Press Alt+Shift+N twice with about a second between the presses. Then press Fork on a chat
        and, before the fork appears, click a different chat in the sidebar.
    """)
    tester.play("""
        Double-click the New button. Then hold Alt+Shift+N for two seconds, and double-click Fork on
        a chat.
    """)
    tester.play("""
        Close the active session from its tab. Then close the last session in the sidebar list and
        open History.
    """)
    tester.play("""
        Close the active session and then click New. Then click New again and close the current tab
        straight afterwards.
    """)
    tester.play("""
        Open Settings → Chat and turn "Confirm before closing" on. Close an idle session, then start
        a long reply in another session and close that one mid-turn. Turn the setting off and repeat
        both closes.
    """)
    tester.play("""
        Ask the agent in one session to start two worker sessions that each run a slow task. While
        they run, close that parent session.
    """)
    tester.play("""
        Open new chats until the dashboard refuses to open another, then press Fork on a chat. Open
        yet more tabs than the dashboard keeps live and read the notification that appears.
    """)
    tester.play("""
        Start a long turn in session A. In session B send a message that has to wait for the same
        gateway slot. Close session A and choose to discard it while its turn is still running.
    """)
    tester.play("""
        Open the dashboard in two browser tabs. In the first, delete a session from History. In the
        second, click that session in the sidebar.
    """)
    tester.play("""
        In History, delete a closed session and confirm. Reload the dashboard and open History
        again.
    """)
    tester.play("""
        Only in a crew made for this story, make one closed session impossible to delete (see the
        operator step). Open History → Older sessions, type a word in the search box, and press
        Delete all. Then clear the search and press Delete all again.
    """)

    tester.check("""
        The second message is answered after the first one finishes, and the two replies are not
        interleaved.
    """)
    tester.check("""
        The sidebar shows "New Session…" and then a real title within a few seconds, never a name
        like chat-3, and the title is in the dashboard's language.
    """)
    tester.check("""
        A pasted address does not produce a refusal as the title. The sidebar shows a real title
        once the first turn ends.
    """)
    tester.check("""
        The failed chat leaves no ghost tab, and the sessions folder count is the same as before the
        attempt.
    """)
    tester.check("""
        You stay on the chat you clicked and are not pulled to the new fork. Two separate presses of
        Alt+Shift+N make two new sessions.
    """)
    tester.check("""
        Each double action creates exactly one chat, and holding the shortcut does not create a
        stream of chats.
    """)
    tester.check("""
        The closed row disappears at once and does not flash back. The row below becomes active, or
        the row above when the closed one was last. The closed session is in History.
    """)
    tester.check("""
        New opens a new chat each time (not the oldest chat) and still opens one after the current
        tab is closed.
    """)
    tester.check("""
        Closing mid-turn always asks and says it will stop the reply. Closing an idle session asks
        only while the setting is on.
    """)
    tester.check("""
        Exactly the session you closed goes away. No "Can't close" pill appears, and the running
        workers move under the nearest open ancestor.
    """)
    tester.check("""
        The fork at the session cap is refused with a message that says to close a session and gives
        the gateway's reason. The notification for tabs past the slot cap links to History.
    """)
    tester.check("""
        The discarded session goes away, the message waiting in session B is woken and answered, and
        nothing hangs.
    """)
    tester.check("""
        The second tab shows an error notice and the stale row is removed from its sidebar.
    """)
    tester.check("""
        Delete asks for confirmation, the session disappears, and it does not come back after a
        reload.
    """)
    tester.check("""
        The failed delete is reported as a partial result such as "1 older session was not deleted.
        2 were deleted." Delete all ignores the search text and removes every listed closed session.
    """)

    tester.look_for("A tab or sidebar row that flashes back after closing.")
    tester.look_for("Any session title that reads like chat-N or a refusal sentence.")
    tester.look_for("Which chat has focus after each create, fork or close.")
