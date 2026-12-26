"""Story knowledge-first-folder-library, for an AI tester. It has no gate, so it only reports. ../../README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic

from ...presets import linux_and_mac


@agentic.story(
    priority="P0",
    sign_in="builder_id",
    operator_steps=[
        """
        Before the story, prepare a folder named kb-docs with these files: notes.md, a .docx with a
        distinctive heading, a PDF with a phrase found nowhere else, a README with no extension, a
        ._notes.md file, a package-lock.json, a cdk.out folder with a file inside, a .kiroignore
        that ignores drafts/, a corrupt.pdf that is only random bytes, and an exact copy of notes.md
        named notes-copy.md.
        """,
        """
        Prepare two more files that differ only by an ISO year, for example the same short report
        with 2024-03-01 in one and 2025-03-01 in the other.
        """,
        """
        Set the dashboard upload limit (dashboard.upload_max_mb) to 1 and keep a 3 MB file ready for
        the upload check.
        """,
        """
        Make twelve small folders for the many-sources check, one of them under a very long path,
        and a second folder kb-later with a single note.
        """,
    ],
    known_issues="""
        #2098 #12925 #16806 #6687 #2448 #8296 #2043 #2100 #2042 #3839 #3948 #3708 #3735 #14629 #363
        #18617 #18736 #24587 #24696 #26905
    """,
)
@linux_and_mac
@agentic.budget(minutes=45)
@agentic.variant(
    "macos-desktop-app-picker",
    change="""
        In the macOS desktop app, add a single PDF and a README with no extension through Choose
        folder, picking the folder that holds them. Both files must be accepted and searchable, and
        the picked path must be checked (a folder that does not exist or cannot be read is refused
        with a message).
    """,
    machines=["macos-arm64"],
)
@agentic.variant(
    "tunnel-no-native-picker",
    change="""
        Open the dashboard from another machine through a tunnel, go to Knowledge → Choose folder,
        then use Add folder by path. The native picker must be refused with a message such as Type
        the folder's path instead, and a typed path must work.
    """,
    machines=["macos-arm64"],
)
@agentic.variant(
    "last-synced-across-midnight",
    change="""
        Sync a source at about 23:00 local time, leave the dashboard open, and look at the source
        row again after 00:30. Last synced must read yesterday, not today.
    """,
)
def test_knowledge_first_folder_library(tester):
    """Add my first folder to the knowledge library and find what is in it

    As someone who keeps notes, Word files and PDFs in a folder, I want to add that folder to the
    Knowledge library and search it, so that my agent can answer from my own documents and I can see
    what was read, what was skipped and what failed.
    """
    tester.play("""
        Start from a crew that was just installed and signed in, with nothing added to the library.
        Open Customize → Knowledge before you add anything, and read the library and the list of
        sources.
    """)
    tester.play("""
        Open Files and folders → Choose folder (or Add folder by path) and pick kb-docs. Read the
        cost prompt before you confirm, and note what it counts. Then confirm.
    """)
    tester.play("""
        Watch the source while it ingests. When it settles, open its file list and look at which
        files were read, which were skipped and which failed.
    """)
    tester.play("""
        Search for the heading text from the .docx, then for the phrase that only the PDF holds.
        Open one hit and read its citation.
    """)
    tester.play("Press Sync all, then look at the file list and the source's badge again.")
    tester.play("""
        Add the second folder kb-later as a new source. Before you press Sync (or before the first
        scan ends), read its status badge and the buttons on its row.
    """)
    tester.play("""
        Click Files and folders and drag a folder from your file manager onto the add area.
    """)
    tester.play("Use the add area's file upload to upload the 3 MB file.")
    tester.play("""
        Copy the two ISO-year files into kb-docs and press Sync. Open the file list. Then press Sync
        again to rescan the folder.
    """)
    tester.play("""
        In chat, ask the agent to save a short note as an artifact. Copy the same text into a file
        in kb-docs and press Sync. Open the Artifacts source in the library.
    """)
    tester.play("Rename one folder source from its row, then open its details.")
    tester.play("""
        Add the twelve small folders as sources (one under the very long path). Narrow the browser
        window to phone width, about 390 px, and scroll the sources list and use its pager.
    """)

    tester.check("""
        On a fresh install the library is empty. No artifacts, no drop folder and no project docs
        were added by themselves.
    """)
    tester.check("""
        The cost is shown before any ingest starts. cdk.out, the lock file, the ._ file and what
        .kiroignore lists are skipped and are not counted.
    """)
    tester.check("""
        The files ingest, the badge reads Active and then Up to date, and a search finds the .docx
        heading and the PDF phrase and cites the file.
    """)
    tester.check("""
        corrupt.pdf is marked failed and listed as failed. The source does not stay on scanning, and
        Sync all does not retry the errored source again and again.
    """)
    tester.check("""
        A new folder source shows a readable status badge in words, and it has no Pause button
        before its first sync.
    """)
    tester.check("""
        Dropping a folder does not add it. The add area tells the user to enter the folder's full
        path, because a drop cannot read it.
    """)
    tester.check("""
        The upload is stopped before it starts, and the message names the file and the limit.
    """)
    tester.check("""
        Both ISO-year files stay in the library, the exact copy is treated as a duplicate, and the
        rescan keeps that verdict instead of ingesting the copy again.
    """)
    tester.check("The artifact stays in the library after the identical folder file is synced.")
    tester.check("Renaming changes the display name only. The source's uri is unchanged.")
    tester.check("""
        At phone width all sources are on page 1 with their own pager, long paths are cut short, and
        Pause and delete can still be reached.
    """)

    tester.look_for("Any ingest that begins before the cost prompt is answered.")
    tester.look_for("Spinners or badges that never settle after a failed file.")
    tester.look_for("Text that overflows at phone width.")
