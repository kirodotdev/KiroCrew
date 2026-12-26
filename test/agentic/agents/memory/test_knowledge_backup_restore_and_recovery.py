"""Story knowledge-backup-restore-and-recovery, for an AI tester. It has no gate, so it only reports. ../../README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic

from ...presets import linux_and_mac


@agentic.story(
    priority="P1",
    sign_in="builder_id",
    operator_steps=[
        """
        Keep the library from the other knowledge stories (a few folder sources and some artifacts)
        and make a copy of knowledge.db first, so it can be put back.
        """,
        """
        For step 3, hold the library database locked from a terminal (open it with sqlite3 and run
        BEGIN EXCLUSIVE) while the tester imports.
        """,
        "For step 4, prepare a bundle with more items than the cost ceiling allows.",
        """
        For step 7, make a watched folder source, and have a 50 MB and a 105 MB markdown file ready.
        """,
        """
        For step 8, use a slow host (a small VM or a CPU-limited container) and keep several
        folder-watch sources.
        """,
        "Step 9 is the last one, because it damages the database.",
    ],
    known_issues="""
        #18435 #3748 #5575 #13448 #5600 #9222 #17983 #19113 #18461 #8068 #8331 #10187 #10374 #10212
    """,
)
@linux_and_mac
@agentic.budget(minutes=50)
def test_knowledge_backup_restore_and_recovery(tester):
    """Export and restore my library, and recover after a crash or a damaged database

    As someone whose library took months to build, I want to export and restore it, and to get a
    working crew back after a crash, a stop in the middle of a sync or a damaged database, so that I
    never lose the library or get stuck on a stale state.
    """
    tester.play("""
        Open one item in the library and export it. Save the bundle. Then import the bundle again.
    """)
    tester.play("""
        Send a JSON list (not an object) as the body of the import request, using the command the
        operator gives you.
    """)
    tester.play("With the database held locked by the operator, import the bundle.")
    tester.play("Import a bundle whose item count goes past the cost ceiling.")
    tester.play("""
        Delete the local folder file that one exported item came from. Then restore the bundle that
        holds that item, and read the import account.
    """)
    tester.play("""
        Start a sync of a large folder and, when it is running, stop the gateway from a terminal.
        Start it again and press Sync on the same source.
    """)
    tester.play("""
        With the gateway stopped, put the 50 MB and the 105 MB markdown files in the watched folder.
        Start the gateway and open the source.
    """)
    tester.play("""
        Restart the gateway on the slow host that has several folder-watch sources. Watch the first
        minutes of the log and the dashboard.
    """)
    tester.play("""
        Stop the gateway, overwrite knowledge.db with random bytes, and start the gateway.
    """)

    tester.check("""
        The re-import succeeds and does not ingest the same item again. Nothing is duplicated in the
        library.
    """)
    tester.check("The list body is refused with a 400, and the library is unchanged.")
    tester.check("""
        The import fails as a server error and not as a bad bundle, and no driver text is shown to
        the user.
    """)
    tester.check("The import is refused with a clear message about the cost ceiling.")
    tester.check("""
        The item whose local file was deleted is withheld, with an accurate reason, and the skip is
        reported in the import account.
    """)
    tester.check("""
        The sync runs again. The source does not stay on syncing and the request does not answer
        409.
    """)
    tester.check("""
        The gateway starts normally. The 50 MB file is ingested whole (its chunks merged under the
        50-chunk cap). The 105 MB file is skipped, over knowledge.max_ingest_file_mb at 100, with a
        WARNING and a knowledge.ingest_denied log event.
    """)
    tester.check("""
        The log has no on-loop warning and the watchdog does not restart the gateway in a loop.
    """)
    tester.check("""
        The gateway starts with an empty library, and the old database file is moved aside, not
        deleted.
    """)

    tester.look_for("Any text from the database driver in an error shown to the user.")
    tester.look_for("A source that reads syncing for ever after a restart.")
    tester.look_for("Items that vanish from the import account without a reason.")
