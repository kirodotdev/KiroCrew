"""Story conductor-reports-wake-and-patrol, for an AI tester. It has no gate, so it only reports. README.md says how to read it.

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
        Before the story, sign Kiro Crew in with default settings and give the user a folder
        ~/projects/demo. Use the default Conductor session for every step unless a step says
        otherwise.
        """,
    ],
    known_issues="""
        #18854 #19348 #19742 #17583 #18109 #19338 #19352 #19355 #19823 #23852 #22411 #19715 #17700
        #18570 #19135
    """,
)
@linux
@agentic.budget(minutes=60)
@agentic.variant(
    "kas-worker-reports",
    change="""
        Use a worker running on the KAS engine (pick the KAS engine for the worker agent). The
        worker must reach work_report through the qualified name mcp_kirocrew_work_work_report and
        its done report must reach the board. Then the operator makes the next report delivery fail
        once; the board must show report_undelivered on that item and the conductor must be pulled
        forward to look at it, not left idle.
    """,
    known_issues="#22611",
)
def test_conductor_reports_wake_and_patrol(tester):
    """My conductor wakes only when it should, and stops spending turns when only I can move things

    As a user running a conductor with several workers, I want the conductor to wake once per real
    event, hold still when only I can answer, and refuse work beyond its caps, so that a goal does
    not burn turns or run away.
    """
    tester.play("""
        Ask the conductor: "Make one item called 'write notes.txt' and give it to a worker." Tell
        the worker to report progress first, then wait a minute, then report done with notes.txt as
        the artifact. Watch the conductor's chat while the worker waits and after it reports.
    """)
    tester.play("""
        Ask the conductor to create five items and five workers, and tell each worker to report done
        at the same moment ("report done now with a one-line summary and the artifact
        ~/projects/demo/n.txt"). Count the conductor's new turns after the five reports.
    """)
    tester.play("""
        Ask the conductor to create 7 open items with default settings, without giving any worker a
        report. Try for an 8th item as well, then look at what the board says about the item count.
    """)
    tester.play("""
        Ask two workers to report blocked or question with reason needs_human ("I need a credential
        only a person can give"), so that every open item is waiting on you. Leave the dashboard
        alone for 10 minutes and read the board and the conductor's turn count.
    """)
    tester.play("""
        Tell the conductor to start a fresh goal in a session that has no repeating loop yet, and
        bind one worker. Read the reply line that begins with patrol=. Then stop the loop yourself
        from its own control, and bind another worker.
    """)
    tester.play("Let one worker report done and do not answer for 2 hours. Read the board.")
    tester.play("""
        Answer a blocked item by sending the worker a plain message from the conductor chat (without
        choosing a decision), then read what the board says about that item.
    """)
    tester.play("""
        Close one item on the board while its worker is still alive. Then ask the conductor to bind
        that same live worker to a new item, and have the worker report done.
    """)
    tester.play("""
        Tell a worker to end a turn normally, and tell another to fail its turn with an error (ask
        it to call a tool that does not exist until it gives up). Listen for the chime and read the
        sidebar's unread dots.
    """)
    tester.play("""
        Open the conductor's Config and set work_ledger.max_depth to 11, then restart the gateway
        and ask the conductor to start a worker that starts its own worker which starts another
        worker.
    """)
    tester.play("""
        Ask the conductor to dispatch a team-lead worker for a three-part goal. Watch the lead's
        workers and the conductor's board while the lead hands its workers over.
    """)

    tester.check("""
        The worker's progress report does not wake the conductor; there is no new conductor turn
        until the done report arrives, and then the conductor wakes exactly once.
    """)
    tester.check("""
        Five done reports at once produce one conductor wake turn that handles all five items, not
        five turns.
    """)
    tester.check("""
        The 7th open item is refused with goal_concurrency_cap_reached. Asking for more items than
        the item cap only marks the board with cap_exceeded; it does not refuse or delete anything.
    """)
    tester.check("""
        When every open item is blocked or asking with needs_human, the conductor's patrol is held,
        uses no turns, and the board says it is waiting on you.
    """)
    tester.check("""
        Binding a worker where no loop exists says patrol=armed (no-loop); where a loop was stopped
        by the system it says patrol=armed (replaced-system-stopped); where you stopped the loop
        yourself it keeps your stop and says patrol=refused (user-stopped). When the conductor
        dispatched through work_dispatch, the loop is armed while the session is created and the
        later bind says patrol=existing (active-work-ledger).
    """)
    tester.check("""
        An item that is done and waiting for the conductor is not flagged stale, however long it
        waits.
    """)
    tester.check("""
        A plain answer to a blocked item, sent without a decision, is stamped on the item as a
        hand-back so the board shows the worker was answered.
    """)
    tester.check("""
        After the first item is closed and the live worker is bound to a new item, the worker's next
        reports land on the new item and not on the closed one.
    """)
    tester.check("""
        A turn that ends normally makes no chime and no unread dot; a turn that ends with an error
        makes a chime and an unread dot.
    """)
    tester.check("""
        With max_depth 11 the dashboard shows a warning, the default depth of 2 is used, and the
        depth-3 dispatch is refused with a message that names the depth limit.
    """)
    tester.check("""
        The team lead's workers are handed over to the conductor (session_handoff), the board shows
        them under the conductor, and the lead's report goes to the parent item.
    """)

    tester.look_for("""
        Whether the conductor's token or turn usage in the Crew log Usage fold stays flat while
        patrol is held.
    """)
    tester.look_for('Whether the "waiting on you" text tells the user which item to open.')
    tester.look_for("Whether a refused cap says what to do next (close an item, raise the cap).")
