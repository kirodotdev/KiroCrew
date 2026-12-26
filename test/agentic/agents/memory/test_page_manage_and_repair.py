"""Story memory-page-manage-and-repair, for an AI tester. It has no gate, so it only reports. ../../README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic

from ...presets import linux_and_mac


@agentic.story(
    priority="P1",
    sign_in="idc",
    known_issues="""
        #250 #295 #799 #3226 #3817 #8246 #9553 #10266 #11494 #11797 #13159 #16319 #16444 #16706
        #16821 #18084 #19780 #24296 #24584 #25775 #25852 #26012
    """,
)
@linux_and_mac
@agentic.budget(minutes=70)
@agentic.variant(
    "forget-not-owner",
    change="""
        Run `kirocrew memory forget <id>` as a different operating-system user, or with a token that
        is not the owner's. The command must refuse with a plain reason, the entry must remain, and
        nothing must be written to the memory folder.
    """,
    known_issues="#19780",
)
@agentic.variant(
    "restore-twice",
    change="""
        Restore the same memory to its older version, then immediately restore it again to the
        version before that. Each dialog must show the right Now and After restoring values, and the
        page must end on the second restored value.
    """,
    known_issues="#18084",
)
@agentic.variant(
    "heavy-contention-turn",
    change="""
        While another program keeps the memory database busy, send a chat message that needs memory.
        The chat must show a card saying memory is temporarily unavailable and that it can be
        retried, not a traceback, and the next message after the contention ends must work normally.
    """,
    known_issues="#24414",
)
@agentic.variant(
    "windows-corrupt-search-index",
    change="""
        On Windows, damage the memory search index file (cut it in half), start Kiro Crew, and
        search memory. Search must recover by rebuilding the index and return the facts, with no
        crash and no manual repair command.
    """,
    machines=["windows-11"],
    known_issues="#24026",
)
@agentic.variant(
    "windows-memory-db-permissions",
    change="""
        On Windows, open the memory database file's security properties (or run `icacls` on it).
        Only the signed-in owner (and the system) may have access; no group such as Everyone or
        Users may be listed.
    """,
    machines=["windows-11"],
    known_issues="#5206",
)
def test_memory_page_manage_and_repair(tester):
    """I tidy, restore and repair my agent's memory from the Memory page, and a broken store says so
    instead of failing quietly; i back up my agent's memory, move it to another crew, and keep it
    safe when two things write at once

    As someone who looks after my agent's memory, I want to browse it, undo a bad edit, remove an
    entry, and be told clearly when a file or a store is damaged, so that I can fix memory myself
    and never get a silent fallback to someone else's memory. As someone who runs Kiro Crew for real
    work, I want my agent's memory and its private member stores to be backed up, exported,
    snapshotted and restored on another machine without losing vectors or leaving files open to
    other users, so that I can move or recover my crew without starting memory from zero.
    """
    tester.play("""
        Before the story, give the crew a store with at least 1,000 memory facts (import them from a
        file) and a second agent member with its own private memory store. Open the dashboard, open
        the Memory page and click Graph.
    """)
    tester.play("""
        Edit one fact twice on the Memory page, then restore it to its older version. Read the
        dialog before you confirm.
    """)
    tester.play("""
        Copy a fact's id from the Memory page and run `kirocrew memory forget <that id>` in a
        terminal. Reload the Memory page.
    """)
    tester.play("""
        In a terminal send `DELETE /api/memory/episodic/<an id of a past chat entry>` with a made-up
        `X-Session-Key` header and the dashboard's token. Then check the entry is still on the
        Memory page.
    """)
    tester.play("""
        Stop the gateway and copy the memory folder, to put it back at the end. Put one invalid byte
        (0xFF) into preferences.md in the memory folder and another into a different memory file,
        then start the gateway, open the Memory page, try to save a change to preferences.md, and
        start a new chat.
    """)
    tester.play("""
        Stop the gateway. Break the second member's private memory store (rename its file) or remove
        its declaration from the member's settings, start the gateway, and open that member's chat.
    """)
    tester.play("""
        In Settings set the history keep-days value (`history_max_days`) to a negative number such
        as -5. Let the daily maintenance run (or wait for the next gateway heartbeat) and then look
        at the daily memory.
    """)
    tester.play("""
        Look for a "Dream" switch on the Settings page and in `kirocrew --help` and `kirocrew memory
        --help`.
    """)
    tester.play("""
        Before the story, give the crew two members: one with a private memory store that holds five
        facts, and one that has never been used (its memory store has not been created yet). Prepare
        a second, empty Kiro Crew data folder for the same user, started on another port, to restore
        into.
    """)
    tester.play("""
        Run `kirocrew memory backup` twice in a row. Read what each run prints, then list the
        backups folder in your Kiro Crew data folder.
    """)
    tester.play("""
        Run `kirocrew memory export --store <the first member's store name>` to a file, then
        `kirocrew memory import --store <that name>` into the second crew's data folder. Then run
        the same import with a store name that does not exist, and with a file that is not an
        export, and look at the exit code each time.
    """)
    tester.play("""
        Run `kirocrew snapshot` on the first crew. Restore the snapshot into the second data folder
        the way the command says, start the second crew, and open the first member's memory and then
        its chat history.
    """)
    tester.play("""
        While you run a long `kirocrew memory search` or import in one terminal, add facts through a
        chat in the dashboard and through `kirocrew memory add` (or the closest add command) in
        another terminal at the same time.
    """)
    tester.play("""
        Remove every member from the crew (or use a crew with none) and wait for the next daily
        backup, or trigger it if the Schedule page lists it. Look in the backups folder of your Kiro
        Crew data folder.
    """)

    tester.check("""
        The Graph opens within a few seconds on the large store, says in a notice that it shows only
        a limited number of the 1,000 facts (about 200 rows), and its nodes are connected to each
        other.
    """)
    tester.check("""
        The restore dialog shows the value Now and the value After restoring side by side, and after
        confirming the older value is back and shown on the page.
    """)
    tester.check("""
        `kirocrew memory forget` asks for the owner's confirmation, then removes the entry, and the
        page no longer lists it.
    """)
    tester.check("""
        The delete with a made-up session key is refused, and the entry is still there afterwards.
    """)
    tester.check("""
        The undecodable file is reported on the Memory page as "memory_document_undecodable" with a
        409 answer, and saving over it is refused; the new chat still starts and shows one warning,
        not a traceback.
    """)
    tester.check("""
        The member with the broken store shows a visible refusal that names the store and how to fix
        it, and its chat does not quietly use the shared memory instead.
    """)
    tester.check("""
        A negative keep-days value does not delete any daily memory; the daily memory is still there
        after the maintenance run.
    """)
    tester.check("There is no Dream switch and no Dream command anywhere.")
    tester.check("""
        Both backup runs copy the memory stores; stores that were skipped are listed by name, and
        the member whose store was never created is not reported as a failure.
    """)
    tester.check("""
        Export and import of one store work, the vectors arrive with the facts (the first search
        after the import is not slow and returns right away, with no re-embedding gap), and each
        refusal prints its reason on stderr and exits with code 1.
    """)
    tester.check("""
        The snapshot holds the first member's private memory, the second crew shows it after the
        restore, and the restore says that chat history is not part of the snapshot.
    """)
    tester.check("""
        With writers on both sides at once, the memory index is not wiped, every fact added is found
        afterwards, and no error says "transaction within a transaction".
    """)
    tester.check("""
        With no members, a backup of the default memory store is still written to the backups folder
        in the Kiro Crew data folder.
    """)

    tester.look_for("""
        How long the Memory page takes to open on the 1,000-fact store, and how long the Graph
        takes.
    """)
    tester.look_for("Whether the 409 message tells you which file and which byte position to fix.")
    tester.look_for("""
        Whether the refusal for the broken member's store is visible in the chat itself, not only on
        a settings page.
    """)
    tester.look_for("Size of the snapshot file and of each backup.")
    tester.look_for("""
        Whether the restore tells you which parts moved (memory, agents, skills) and which did not.
    """)
    tester.look_for("Whether any of the commands needs the gateway stopped, and says so.")
