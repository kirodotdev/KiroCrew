"""Story install-data-export-snapshot-import, for an AI tester. It has no gate, so it only reports. ../../README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic


@agentic.story(
    priority="P1",
    sign_in="builder_id",
    operator_steps=[
        "Approve the sign-in with the test identity, if a restore on a second machine needs one.",
        """
        For step 6, have three prepared test archives ready, made by someone who knows the import
        format: one with a file entry whose path climbs out of the target folder, one that declares
        a small size but holds far more, and one whose manifest is a list instead of an object. They
        hold no real data.
        """,
        "A second clean machine of the same kind is needed for the restore in step 4.",
    ],
    known_issues="#17549 #18505 #12426 #24318 #19966 #23202 #7273 #26040 #22393",
)
@agentic.machines("ubuntu-24.04-server")
@agentic.budget(minutes=50)
@agentic.variant(
    "behind-reverse-proxy-base-path",
    change="""
        Build Kiro Crew from a clone with `KIROCREW_BASE_PATH=/kc/` set (the README's build steps),
        put nginx in front that serves it under the `/kc/` prefix, and open `http://<host>/kc/`. The
        dashboard page and all of its files (scripts, styles, icons and fonts) must load from under
        `/kc/`. Open a chat, reload on a deep link, and check that no request goes to the site root.
    """,
    known_issues="#18377",
)
def test_install_data_export_snapshot_import(tester):
    """Export, snapshot, restore and import my data without losing or leaking any of it

    As someone who keeps real work in Kiro Crew, I want to export my chats and memory, take a
    snapshot of the whole data home, restore it on another machine, and refuse a bad import file, so
    that I can move or back up my crew and know what is and is not in the file.
    """
    tester.play("""
        Use Kiro Crew normally for a few minutes: two normal chats (say "Remember that my favourite
        colour is teal." in one), one temporary (incognito) chat with a message in it, an uploaded
        file, a scheduled job that runs a shell command, and a hook (Settings → Hooks). Note what
        you made.
    """)
    tester.play("""
        Settings → Export. Tick "Include chat history", export, and unzip the file on the machine.
        Read the screen text before and after, and list the chats inside the zip.
    """)
    tester.play("""
        In Settings, open the memory section and use the memory-only Export, then use the
        memory-only Import with the file you just got. Read the dialog before confirming. Unzip or
        open the exported file.
    """)
    tester.play("""
        Run `kirocrew snapshot` and note the file it writes. On the second clean machine install
        Kiro Crew, then restore with the restore command named in `kirocrew snapshot --help`. Open
        the dashboard there and look at the uploaded file, the scheduled job, the hook and the
        memory.
    """)
    tester.play("""
        Put a 5 GiB file in the data home (`fallocate -l 5G ~/.kiro/crew/uploads/big.bin`) and run
        `kirocrew snapshot` again. Read the message and check whether a bundle was written. Run it
        with `--max-archive-gib 12`. On the second machine try to restore the large bundle with and
        without that same flag.
    """)
    tester.play("""
        In Settings → Import choose each of the three prepared archives in turn and read what the
        dashboard says. Afterwards check that nothing new appeared outside the data home (`find ~
        -newer <a file you made before the import> -not -path "$HOME/.kiro/crew/*" | head`).
    """)
    tester.play("""
        Remove the 5 GiB file, then grow the state to about 500 MB (for example `fallocate -l 500M
        ~/.kiro/crew/uploads/mid.bin`). From a laptop, reach the gateway through an SSH tunnel and
        press Export in Settings. Watch how long it takes before the browser's download starts.
    """)

    tester.check("""
        The note on the Export screen matches what was created and the crew still works afterwards.
    """)
    tester.check("""
        With "Include chat history" the zip holds the two normal chats. The temporary chat is not in
        it, and the screen or the result says how many temporary chats were left out.
    """)
    tester.check("""
        The memory-only Import asks to confirm and says it replaces memory. The exported file holds
        memory and nothing else (no chats, settings or credentials).
    """)
    tester.check("""
        After the restore the uploaded file and the memory are back. The scheduled shell job is
        restored paused and the hook is restored disabled, each with a note saying so, and a
        read-only memory store is still readable.
    """)
    tester.check("""
        The snapshot of a data home over 4 GiB exits 1, writes no bundle, and names the largest
        entry. With `--max-archive-gib 12` it succeeds. A restore of that bundle asks for the same
        flag and works with it.
    """)
    tester.check("""
        Each of the three archives is refused before anything is unpacked, with a message that says
        the import file is not valid, and no file appears outside the data home.
    """)
    tester.check("""
        The browser's download of the 500 MB export starts within a few seconds (the file's size is
        not read into memory first) and finishes intact.
    """)

    tester.look_for("""
        Whether the exported zip holds anything that looks like a credential or token. Name the file
        and never the value.
    """)
    tester.look_for("Whether the snapshot names a bundle path and its size when it succeeds.")
    tester.look_for("Whether the restore reports each paused job and disabled hook by name.")
