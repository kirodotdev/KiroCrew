"""Story other-files-and-changes, for an AI tester. It has no gate, so it only reports. ../../README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic

from ...presets import linux


@agentic.story(
    priority="P1",
    sign_in="idc",
    operator_steps=[
        """
        Before the story, prepare ~/files-project, a git repository with a tracked README.md and
        src/app.py, and a folder `big-untracked/` with 10,500 empty files that are not git-ignored
        (for example `mkdir big-untracked && cd big-untracked && seq 1 10500 | xargs touch`).
        """,
        """
        Prepare four small office files in ~/files-project/docs: report.docx, deck.pptx, sheet.xlsx
        and legacy.xls (any tiny documents with a few words or cells). Put a plain text file at
        ~/outside-git/plain.txt, a folder that is not inside any git repository.
        """,
        "Use the real agent backend. The variants say when the operator must change the setup.",
        """
        Before the story, give the test user a disposable git project at ~/demo-project (a README.md
        and one source file) and make sure the user's shell is Bash and the GitHub CLI (`gh`) is
        installed. The GitHub CLI does not need to be signed in.
        """,
        """
        Use the real agent backend for the chat step. Keep a scratch text field (for example a notes
        app) ready to paste into.
        """,
        "The variants change the setup where they need to.",
    ],
    known_issues="""
        #170 #548 #848 #1540 #1930 #2050 #2716 #3872 #5380 #5384 #5830 #6688 #7230 #7641 #7715 #7945
        #8347 #10390 #11331 #17714 #22673 #22674
    """,
)
@linux
@agentic.budget(minutes=65)
@agentic.variant(
    "pull-requests-in-changes-panel",
    change="""
        The operator gives the project a disposable GitHub test repository with three pull requests
        (one open, one merged, one closed), signs the test machine's `gh` in to a test account, and
        puts a wrapper script ahead of `gh` on PATH that appends one line to a log file for every
        call. For the open pull request the repository allows auto-merge and its required check is
        still pending. In the Changes panel press the auto-merge button on the open pull request.
        When the merge needs confirmation the panel must show a Confirm button and arm nothing until
        it is pressed. Then close and re-open the Changes panel three times with no change to the
        pull requests. Each re-open must show the list at once, the wrapper's log must gain no new
        lines, and the merged and closed chips must keep their state.
    """,
    known_issues="#7112 #8356 #7046",
)
@agentic.variant(
    "board-column-unknown-tag-id",
    change="""
        In the chats board create a column named test-lane. In the browser console of the signed-in
        dashboard tab read `/api/chat/tag-columns` to find its id, then send a PATCH to
        `/api/chat/tag-columns/<that id>` with the JSON body {"tag_ids": ["no-such-tag"]}. The
        answer must be a 4xx error with an "invalid column payload" message, not 200, and after a
        reload the column must still have its old tags.
    """,
    known_issues="#2568",
)
@agentic.variant(
    "macos-empty-trash-deep-path",
    change="""
        On macOS the operator creates a folder inside the project that holds a chain of nested
        directories deeper than the path length limit (50 nested folders with 30-letter names, about
        1,550 characters). Move that folder to the dashboard's Trash, then press Empty Trash. It
        must succeed with no error, the Trash list must be empty, the folder must be gone from disk,
        and the gateway must still answer afterwards.
    """,
    machines=["macos-arm64"],
    known_issues="#8726",
)
@agentic.variant(
    "pop-out-window",
    change="""
        Open three terminals (two in the dock, one in the side panel), then press Pop out terminal.
        A new window must open at `/popout/terminal` and show all three tabs with their scrollback,
        and the dock and side panel must no longer show those tabs. Type `echo popped` in the
        pop-out window: the command must run there. Close the pop-out window and check the terminals
        do not come back as dead tabs.
    """,
    known_issues="#2050",
)
@agentic.variant(
    "font-theme-and-colours",
    change=r"""
        In Settings change the terminal font family (pick another monospace family) and the font
        size (for example from 13 to 18). Run `for i in 31 32 33 34 35 36; do printf
        '\033[%sm%s\033[0m ' $i $i; done; echo` in the terminal. Then switch the dashboard theme
        from dark to light and back. The terminal must restyle at once with the new font and size,
        the colours must change with the theme (the terminal's `--term-*` colours, readable on both
        backgrounds), and after a reload the font, size and theme must still be set.
    """,
    known_issues="#1540 #7230 #22674",
)
def test_other_files_and_changes(tester):
    """Files and Changes: project tree, file viewer, diffs, Sketch pad, prompts and steering names;
    the dashboard terminal: Ctrl+C, reload, selection toolbar, completion, search and run from chat

    As someone who browses a project through the dashboard, I want the file tree, viewers, diffs and
    the small editors to cope with big folders, odd files and non-English names, so that I can read
    and change my project without errors or lost edits. As someone who keeps a shell open inside the
    dashboard, I want the terminal to stop commands, survive a reload, hand output to my chat and
    run chat code only after I confirm, so that I can work in it all day without losing my place or
    running something by accident.
    """
    tester.play("""
        Open the dashboard and open ~/files-project as the project. Open its file tree and look at
        what it lists. If a "Showing N of M" line appears in the folder panel, press Expand.
    """)
    tester.play("""
        Open README.md from the file tree in the file viewer. Type a new line at the end without
        saving. Open src/app.py from the tree, then open README.md from the tree again.
    """)
    tester.play("""
        In the file tree right-click src/app.py and choose Add to chat. Look at the chat composer.
    """)
    tester.play("""
        From the file tree open docs/report.docx, docs/deck.pptx, docs/sheet.xlsx and
        docs/legacy.xls one after another in the file viewer.
    """)
    tester.play("""
        Open ~/outside-git/plain.txt in the file viewer (open it by its path) and press DIFF.
    """)
    tester.play("""
        In the chat composer open the attach menu and open the Sketch pad. Draw a straight line from
        one corner of the canvas to the opposite corner, then a circle, watching where the pointer
        is. Zoom the browser to 125 % and draw another line.
    """)
    tester.play("""
        Open the Prompts tab, choose This project, create a prompt named project-hello with one line
        of text, save it, edit the text, save again and reload the page.
    """)
    tester.play("""
        Create a new steering file named 项目规则 with one line of content, and create another project
        prompt named 每日总结. Look at both in their lists and open each.
    """)
    tester.play("""
        Create a new steering file whose name is 300 letters `a` long (paste it into the name field)
        and try to save it.
    """)
    tester.play("""
        Ask the operator to change README.md on disk. Open the Changes panel for the project and
        read what it lists, then close the panel and open it again.
    """)
    tester.play("""
        Open the dashboard and open the terminal in the bottom dock. Double-click its tab title and
        rename the tab to build-shell. Run `echo scroll-marker-one`, then `sleep 100`. Wait 3 s and
        press Ctrl+C.
    """)
    tester.play("Reload the page. Look at the dock's tab list, the tab title and the scrollback.")
    tester.play("""
        Open a second terminal in the side panel. In the dock terminal run `echo bottom-marker` and
        in the side-panel terminal run `echo side-marker`. Look through both tab strips and their
        menus for any control that moves a terminal between the panel and the chat view. Reload the
        page.
    """)
    tester.play("In the dock terminal run `shopt login_shell` and read the answer.")
    tester.play("""
        In the dock terminal run `cd ~/demo-project && ls -la`. Select a few lines of the output
        with the mouse and look at the toolbar that appears. Press Send to chat and read what lands
        in the chat composer. Then run `cd /tmp`, select a line of output again and press Send to
        chat again. Finally select a line once more, press Copy and paste into the scratch text
        field.
    """)
    tester.play("""
        In the dock terminal type `ls ~/demo-pr` and press Tab. Then type `gh pr cre` and press Tab
        (twice if the first press shows nothing).
    """)
    tester.play("""
        In the dock terminal open the scrollback search and search for `scroll-marker-one`. Step
        through the matches, then close the search. Toggle the terminal's fullscreen button on, type
        `echo full`, and toggle it off.
    """)
    tester.play("""
        Open a chat in ~/demo-project and send "Show me a shell command that prints hello, in a code
        block." On the code block press its run-in-terminal action. Read the dialog that appears and
        cancel it, and look at the terminal. Press the run action again and confirm this time.
    """)

    tester.check("""
        The tree lists the tracked sources (README.md, src, docs) even though `big-untracked` holds
        more than 10,000 untracked files. A "Showing N of M" line, if shown, names real counts and
        Expand lists the rest of the folder.
    """)
    tester.check("""
        README.md reopens with the unsaved line still in it. Nothing is reloaded from disk over the
        user's edit, and switching files does not drop it.
    """)
    tester.check("""
        Add to chat inserts `@src/app.py` (the file's path) in the composer, and does not send the
        message.
    """)
    tester.check("""
        .docx and .pptx show their text inline. .xlsx renders as a sheet grid. Legacy .xls shows a
        download card, with "Open with default app" only where the host can open files.
    """)
    tester.check("""
        DIFF on the file outside git shows `not_git`, so there is no baseline. The file is not shown
        as entirely added.
    """)
    tester.check("""
        The pointer tip stays on the stroke it draws, at normal zoom and at 125 %. The line ends in
        the corners where the pointer was and the circle matches the pointer path.
    """)
    tester.check("""
        The project prompt can be created and edited in the This project tab, and the text is kept
        after the reload.
    """)
    tester.check("""
        Both Chinese-named items save without an error and appear in the list with their Chinese
        names. The file name on disk is a valid, non-empty slug (a hash-based name where the
        characters cannot be used) that opens again.
    """)
    tester.check("""
        The overlong steering name is refused with a 400-style "name too long" message the user can
        read, and no file is written.
    """)
    tester.check("""
        The Changes panel lists README.md as changed, opens at once, and reopening it shows the same
        list.
    """)
    tester.check("""
        Ctrl+C stops `sleep 100` at once and the prompt comes back without waiting the 100 s. After
        the reload the dock shows the same tab with the title build-shell and its scrollback
        (including `scroll-marker-one` and the line where the command was interrupted), not a fresh
        tab with a default name.
    """)
    tester.check("""
        Both the dock terminal and the side-panel terminal reconnect after the reload and show their
        scrollback (`bottom-marker` and `side-marker`). No control moves a tab between the panel and
        the chat view, and the user is not led to expect one.
    """)
    tester.check("`shopt login_shell` prints `login_shell` followed by `on`.")
    tester.check("""
        Selecting text shows a toolbar with Send to chat and Copy. Send to chat puts the selected
        text in the composer inside a code fence, together with the terminal's working directory at
        that moment (the demo project the first time, `/tmp` the second time). Copy puts the plain
        selected text on the clipboard, with no fence.
    """)
    tester.check("""
        Tab completes or lists the matching path (`~/demo-project`), and `gh pr cre` followed by Tab
        completes to `create` or shows the menu of `gh pr` subcommands.
    """)
    tester.check("""
        The search finds `scroll-marker-one`, highlights it and steps through the matches.
        Fullscreen makes the terminal fill the whole window and still takes typing, and toggling it
        off restores the previous layout.
    """)
    tester.check("""
        The chat asks for confirmation before it runs the code block, and the dialog shows the
        command. Cancel runs nothing, and the terminal stays as it was. Confirm runs the command in
        the terminal and `hello` appears there.
    """)

    tester.look_for("""
        A "Showing N of M" count that does not add up, or a tree that lists only untracked files.
    """)
    tester.look_for("""
        A pointer that drifts away from the stroke as the canvas is resized or zoomed.
    """)
    tester.look_for("A 500 or a blank message where a 400 refusal should be.")
    tester.look_for("""
        A tab that comes back with its default name or an empty scrollback after the reload.
    """)
    tester.look_for("A command that keeps running after Ctrl+C.")
    tester.look_for("A code block that runs in the terminal before any confirmation is shown.")
    tester.look_for("""
        A Send to chat block that shows the directory the terminal was in when it was opened, not
        the live one.
    """)
