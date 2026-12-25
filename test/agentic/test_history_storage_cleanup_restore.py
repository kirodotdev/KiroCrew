"""Story history-storage-cleanup-restore, for an AI tester. It has no gate, so it only reports. README.md says how to read it.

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
        Create a crew with at least 200 chats beforehand (seeded sessions are fine), and keep a
        terminal on the same machine.
        """,
    ],
    known_issues="#2208 #5195 #7081 #7633 #16034 #22365 #27512 #10420 #24252",
)
@linux_mac_and_windows
@agentic.budget(minutes=45)
@agentic.variant(
    "resume-single-chat",
    change="""
        Interrupt only one chat and restart the gateway. The sidebar must still offer a way to
        continue that single chat, and resume-all must not appear for just one.
    """,
)
def test_history_storage_cleanup_restore(tester):
    """Clean up storage and bring interrupted chats back

    As someone who keeps a crew for months, I want to see what my chats use, clean up in bulk and
    resume what was interrupted, so that the disk stays small and nothing I still need is lost.
    """
    tester.play("""
        Open Settings → System → Storage. Read the inventory. Do the next steps only in a crew made
        for this story. Delete one item. Empty the Trash while it holds many chats, and while it is
        running resume one of the chats in the Trash.
    """)
    tester.play("""
        Set session.idle_exempt_keys to the key of one chat. Leave the chat idle past the idle
        limit. Then close the chat's tab.
    """)
    tester.play("""
        Start a bulk cleanup of old chats with dry run first, note the count, then run it for real.
        Look at the age presets.
    """)
    tester.play("""
        Start several chats, each in the middle of a turn. Restart the gateway. In the sidebar use
        resume-all.
    """)
    tester.play("In a terminal run kirocrew ledger-sweep with no flags.")
    tester.play("""
        In the browser tools or a terminal request GET /api/sessions?offset=-3 with the dashboard
        sign-in.
    """)

    tester.check("""
        The inventory opens fast with sizes. A delete works. Emptying the Trash shows progress and
        then a finished state. The resumed chat is kept and is not deleted.
    """)
    tester.check("The exempt chat is not expired while idle. Closing its tab still reaps it.")
    tester.check("""
        The preview count equals the number of chats archived. Active and pinned chats are kept. The
        presets are 1, 3, 7, 14 and 30 days.
    """)
    tester.check("Every interrupted chat resumes in a single action.")
    tester.check("The command lists what it would remove and deletes nothing.")
    tester.check("""
        The response is a normal first page and not an error, with the offset treated as 0.
    """)

    tester.look_for("A storage page that freezes the browser tab while Trash empties.")
    tester.look_for("Chats that come back without their transcript after resume.")
