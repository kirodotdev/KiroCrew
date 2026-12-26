"""Story settings-files-and-git-panel, for an AI tester. It has no gate, so it only reports. ../../README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic

from ...presets import linux_mac_and_windows


@agentic.story(
    priority="P1",
    sign_in="builder_id",
    operator_steps=[
        """
        Prepare a git project that has a .worktrees folder, a file larger than 512 KB, a modified
        .json file and a file with CRLF line endings. Prepare a second folder that holds only a
        symlink to a directory, an empty folder, and a project with about 12,000 files.
        """,
        """
        Prepare sample .docx, .pptx, .zip, .csv, .html, image and SVG files, a short video file, and
        a project that is not under git.
        """,
        """
        Run git lfs install --local in one repository, and make another repository that git refuses
        to read, for example one owned by a different user.
        """,
        "Enable the Files app, and mount a folder named workplace in it.",
    ],
    known_issues="""
        #16611 #17137 #16098 #16345 #18129 #19931 #20307 #20780 #12818 #12817 #30812 #27503 #9749
        #29563 #10366 #10756 #10746 #10738 #10733 #14916 #14142 #13361 #20523 #29579 #17310 #17575
        #11982 #12254 #10794 #12933 #18233
    """,
)
@linux_mac_and_windows
@agentic.budget(minutes=60)
@agentic.variant(
    "crlf-file-on-windows",
    change="""
        Make a one-line edit in a CRLF file, save it, and open the diff on Windows. Only that line
        should be marked as changed, and the file should still use CRLF line endings.
    """,
    machines=["windows-11"],
)
@agentic.variant(
    "libreoffice-missing",
    change="""
        Open the .pptx file on a machine that does not have LibreOffice. The preview must say
        plainly that slides cannot be shown here and still offer the download.
    """,
)
def test_settings_files_and_git_panel(tester):
    """Browse, preview, edit and diff my project files in the dashboard

    As someone who lets agents change my project, I want to browse the files, preview and edit them,
    and read the Git changes in the dashboard, so that I can review what the agent did without
    leaving the chat.
    """
    tester.play("Open the project picker, star one project, then press Browse.")
    tester.play("""
        Open Files for the project that has .worktrees. Close the last open file tab. Open the
        Changed list and open a changed file's diff.
    """)
    tester.play("""
        Open the file larger than 512 KB after editing it past that size, the modified .json file,
        and make a one-line edit in the CRLF file. Read the diff for each.
    """)
    tester.play("Edit a text file inline, press Return, then press Cmd/Ctrl and S.")
    tester.play("""
        Open a .json, a .csv and an .html file in the viewer, edit each one, save it, close it and
        open it again.
    """)
    tester.play("Open an image and an SVG in the file viewer and press the backdrop button.")
    tester.play("""
        In the Files panel, drag a file in. Use the upload picker to add another. Switch Show hidden
        files on, then off.
    """)
    tester.play("""
        Expand some folders and type in the filter. Switch to another tab and back, then reload the
        page. Use Content search for a word that appears in a file.
    """)
    tester.play("""
        Open a .docx, a .pptx with and without LibreOffice on the machine, and a .zip. Download the
        video file.
    """)
    tester.play("""
        Open the folder that holds only a symlink to a directory, the empty folder, and the
        12,000-file project. Search in the big project for a file far down the list.
    """)
    tester.play("""
        Open the Files tab of a chat in which the agent edited files, then open a folder in that
        list.
    """)
    tester.play("""
        Open the Files panel's overflow menu with the Files app enabled, and browse /workplace.
    """)
    tester.play("Open the Git panel in the repository where git lfs install --local was run.")
    tester.play("""
        Open the Git tab in the project that is not under git, then in the repository that git
        refuses to read.
    """)

    tester.check("""
        The Favorites tab is the default in the picker, and Browse opens at the current selection.
    """)
    tester.check("""
        The .worktrees folder is visible. After the last tab closes, a new tab opens at an allowed
        root and not on a 403 error. A changed file opens an editable tab and a read-only diff tab.
    """)
    tester.check("""
        The oversized file shows a real diff, the .json file shows a text diff, and the CRLF file
        shows one changed line only.
    """)
    tester.check("Return adds a newline with no error, and Cmd/Ctrl and S saves the file.")
    tester.check("""
        The .json, .csv and .html files can be edited in the viewer. They save, and opening them
        again shows the edit.
    """)
    tester.check("The backdrop button switches the image background between light and dark.")
    tester.check("""
        The dropped file and the picked file land in the folder you are in. Dotfiles show when Show
        hidden files is on and are hidden when it is off.
    """)
    tester.check("""
        Expanded folders and the filter are kept when you switch tabs and are cleared on reload.
        Content search lists results as path and line.
    """)
    tester.check("""
        The documents show a preview of their structure, and the slide file shows slides or says
        honestly that it cannot. The zip shows a download card, and the video downloads with its
        real file name.
    """)
    tester.check("""
        The symlink folder shows a link row, the empty folder shows an empty-state row, and the
        search reaches files beyond the list's cap.
    """)
    tester.check("""
        The chat's Files tab lists the files that chat edited first, and folders load when opened.
    """)
    tester.check("""
        The overflow menu offers Open in Files, and it is allowed when the mount exists.
    """)
    tester.check("The Git panel says that status is unavailable and shows no green pill.")
    tester.check("""
        The non-git project says that no Git repositories can be shown. The refused repository says
        the branch is unavailable and that changes and the log could not be read, with a Retry
        button.
    """)

    tester.look_for("A file that saves but shows the old text when opened again.")
    tester.look_for("A diff that shows every line as changed.")
    tester.look_for("A green status pill on a repository that cannot be read.")
