"""Story conductor-work-ledger-survives, for an AI tester. It has no gate, so it only reports. README.md says how to read it.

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
        Before the story, install Kiro Crew fresh and sign in, and have a terminal open on the same
        machine. Do not change any ledger config.
        """,
        """
        Prepare a second conductor goal with at least 60 items (the operator scripts the items with
        work_ledger_record) for the long-ledger step.
        """,
    ],
    known_issues="#14295 #22304 #12314 #10420 #15646",
)
@linux
@agentic.budget(minutes=50)
@agentic.variant(
    "kas-long-chat",
    change="""
        Use a conductor running on the KAS engine and keep it going (the operator fills its chat
        with filler) until the chat is over 400K tokens. The next turn must show a trim note, the
        ledger and the tail of the chat, and the conductor must keep working: it answers "which
        items are open?" correctly.
    """,
    known_issues="#22718",
)
@agentic.variant(
    "bot-conductor",
    change="""
        Open a Bot's own chat (a Bot, not the default Conductor) and ask it to dispatch one worker.
        The work ledger must be mounted on the Bot's session and on the worker's session, and the
        default ledger patrol must be armed on the Bot's thread, so the Bot is woken when the worker
        reports.
    """,
    known_issues="#27940 #27933 #27948",
)
def test_conductor_work_ledger_survives(tester):
    """The work ledger stays correct after compaction, long runs and cleanup

    As a user whose goal runs for hours, I want the conductor's work ledger to survive compaction
    and size, and to be easy to clean up, so that I never lose track of which items are done.
    """
    tester.play("""
        On a fresh install, send any message in a chat. Then open the right panel and the Crew log.
        Open the Status fold and the Usage fold, and read the footer.
    """)
    tester.play("""
        In that chat, ask the agent: "Record 'checked the demo' in the session ledger with
        session_ledger_record." Look for the entry in the Crew log. Then delete the conversation and
        look at the Crew log again.
    """)
    tester.play("""
        Start a Conductor session, make three items on its ledger, and bind a worker to each. Then
        type /compact in the conductor session. Read the first conductor reply after the compaction
        and ask it "Which items are on my ledger and what state is each in?"
    """)
    tester.play("""
        In the terminal, run `kirocrew ledger-sweep`. Read the list. Run it again with --purge. Then
        make one purge delete fail (the operator makes a ledger file read-only in a read-only
        folder) and run it once more. Finally run `kirocrew ledger-sweep --purge-unreadable` on its
        own.
    """)
    tester.play("""
        Open the second conductor with 60 or more items. Ask it to read the ledger in full with
        work_ledger_read, then again with compact set to true.
    """)

    tester.check("""
        The Status and Usage folds open and show figures (not empty or an error). The footer shows a
        sequence number (seq).
    """)
    tester.check("""
        session_ledger_record works, the entry shows in the Crew log, and deleting the conversation
        removes its entries from the Crew log.
    """)
    tester.check("""
        After /compact the conductor's context contains a work-ledger snapshot: the conductor lists
        the three items with the right state without asking you for them again.
    """)
    tester.check("""
        ledger-sweep lists stale session and conductor ledgers; --purge removes them; the purge
        where a delete fails exits with a non-zero code and names the file; a lone
        --purge-unreadable is refused with a message.
    """)
    tester.check("""
        Both reads stay under the reply size budget. When the ledger is trimmed the reply says
        truncated is true and lists what was dropped or elided; nothing is cut without saying so.
    """)

    tester.look_for("""
        Whether a conductor that was compacted twice still lists items closed before the first
        compaction.
    """)
