"""Story artifacts-library-and-pages, for an AI tester. It has no gate, so it only reports. README.md says how to read it.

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
        Before the story, prepare test files on the machine: notes.md (about 30 lines with five
        headings), tiny.png (any small PNG) and tiny-png.txt (a copy of tiny.png renamed to .txt).
        """,
        """
        Make sure the Library already holds at least three artifacts, two of them in different
        folders, and that one chat folder with a nested folder inside holds chats that have saved
        artifacts.
        """,
        """
        Use the real model backend, because the agent must emit a widget and save artifacts. Only
        the variants say when the operator must change the setup.
        """,
    ],
    known_issues="""
        #599 #607 #1343 #20355 #2880 #884 #910 #1244 #7259 #19413 #19409 #9427 #11826 #16581 #11646
        #15902 #20989 #25791 #15632 #12892 #28786 #26663 #20828 #6798 #7178
    """,
)
@linux
@agentic.budget(minutes=45)
@agentic.variant(
    "dashboard-kind-json",
    change="""
        The operator saves an artifact with kind="dashboard" whose JSON holds a string value
        `<script>alert(1)</script>`. Open it in the Library. It must show as JSON text, the
        `<script>` tag must appear as visible text, and no alert may run.
    """,
    known_issues="#19413",
)
@agentic.variant(
    "many-artifacts-no-side-scroll",
    change="""
        The operator seeds the Library with at least 30 artifacts, some with long names, in several
        folders. Open the Library and look at the folder region. There must be no sideways scrollbar
        in the folder region.
    """,
    known_issues="#9427",
)
@agentic.variant(
    "offline-library-actions",
    change="""
        Stop the gateway (or cut the network) while the Library is open, then look at the star and
        delete buttons. They must be dimmed with a reason you can read (for example in a tooltip),
        and pressing them must do nothing. After the gateway is back they must work again.
    """,
    known_issues="#20989",
)
@agentic.variant(
    "json-viewer-long-string",
    change="""
        The operator saves a JSON artifact with one string value of about 20,000 characters. Open it
        in the JSON viewer. The long string must be cut off with a "Show all (N characters)"
        control, where N is its real length, and pressing it must show the full string.
    """,
    known_issues="#20828",
)
@agentic.variant(
    "tag-unicode-and-newline",
    change="""
        Open an artifact's tag field and add the tags `売上` and `café`. Then try to add a tag whose
        last character is a newline (paste text that ends with a line break, or set it through the
        CLI or API if the field strips it). Both Unicode tags must be accepted and shown unchanged,
        including after a reload. The tag with the trailing newline must be refused.
    """,
    known_issues="#15632 #12892",
)
@agentic.variant(
    "taken-name-and-cli-version",
    change="""
        In a chat, ask the agent to save an artifact under a name that already exists in the
        Library. The agent must be told the new, suffixed slug it was saved under. Then run
        `kirocrew artifact save --slug <slug>` with a slug that is already taken: it must be
        refused, not suffixed. Last, run `kirocrew artifact show x --version 0` with the slug of any
        artifact in place of x: it must exit with status 2 (check with `echo $?`).
    """,
    known_issues="#6798 #7178 #25791",
)
def test_artifacts_library_and_pages(tester):
    """Library and artifact pages: find, sort, import, organise, open and edit my artifacts

    As someone whose agent saves widgets, notes and images as artifacts, I want the chat's Artifacts
    tab and the Library to list the right things, open each kind properly and never lose my edits,
    so that I can find, sort, import and organise my work without surprises.
    """
    tester.play("""
        Open the dashboard and start two chats, A and B. In chat B send "Create a small widget that
        shows today's date and call it Other Widget." Wait for the turn to finish, then switch to
        chat A.
    """)
    tester.play("""
        In chat A send "Create a small widget with a counter button and call it Counter Widget."
        Open chat A's Artifacts tab and read the list. Star Counter Widget in that tab, then look at
        the list again.
    """)
    tester.play("""
        Click Counter Widget in chat A's Artifacts panel. Look at where it opens, whether the chat
        is still usable, and everything the panel lists.
    """)
    tester.play("""
        Open the Library. In the artifacts table click the Name header three times, then the Ver
        header three times, then the Updated header three times, and write down the row order after
        each click. Reload the page and look at the order. Open any artifact's detail page, press
        Copy and paste into a scratch text field.
    """)
    tester.play("""
        Press Add Artifact and choose notes.md. Press Add Artifact again and choose tiny-png.txt
        (the PNG renamed to .txt).
    """)
    tester.play("""
        Press New Artifact and type a name into the title inline. Press New Artifact again and leave
        the name empty, then click elsewhere. Then star one artifact from its tile in the gallery
        and star another from its detail page.
    """)
    tester.play("""
        Open notes.md in the Library. Look at the heading rail, then click the third heading in it.
    """)
    tester.play("""
        Open an image artifact (if the Library has none, send "Save tiny.png as an image artifact"
        in a chat first). Try zooming in and out.
    """)
    tester.play("""
        Open notes.md again, change a line in the editor and do not save. Click another artifact in
        the sidebar. Read the prompt, choose Stay, and check your edit. Click the sidebar item again
        and choose Leave.
    """)
    tester.play("""
        In the Library gallery drag one artifact tile into a folder. Press Undo in the bar that
        appears.
    """)
    tester.play("""
        In the Library use the chat-folder filter and pick the chat folder that holds a nested
        folder. Then filter by a folder name that none of your chats ever used (type it in the
        filter, or load the Library link with that folder name).
    """)
    tester.play("""
        Move the pointer well outside the gallery and look at a tile without hovering it.
    """)
    tester.play("""
        Press Cmd+K (Ctrl+K on Linux), choose Search Artifacts, and type the name of one of your
        artifacts.
    """)
    tester.play("""
        In the Library click a row in the "From your chats" section. Then delete that row's file on
        disk (the operator can do it in a terminal) and open the same row again.
    """)

    tester.check("""
        Counter Widget is listed in chat A's Artifacts tab as unpinned. Starring it pins it once,
        with no second copy in the list. Other Widget from chat B is not shown in chat A's tab.
    """)
    tester.check("""
        Clicking an artifact in the chat Artifacts panel opens it in the side panel, the chat stays
        visible and usable, and the panel lists only real artifacts, nothing else.
    """)
    tester.check("""
        Each header sorts ascending on the first click, descending on the second and back to the
        default order on the third. The sort is the same after a reload. Copy puts the raw source of
        the artifact, not the rendered view, on the clipboard.
    """)
    tester.check("""
        notes.md is imported and listed. tiny-png.txt is refused with a message that the file is not
        valid UTF-8 text, and no artifact is created from it.
    """)
    tester.check("""
        New Artifact puts the cursor in the inline name field. A blank left empty is discarded and
        does not stay in the Library. Starring works from the gallery tile and from the detail page,
        and both show the same star state.
    """)
    tester.check("""
        The heading rail lists all five headings, and clicking a heading scrolls the page to it.
    """)
    tester.check("The image opens in the zoomable image viewer, and zoom in and out work.")
    tester.check("""
        Clicking another sidebar item with unsaved edits shows a leave prompt first. Stay keeps the
        edit; Leave drops it and opens the other artifact.
    """)
    tester.check("""
        The tile moves into the folder, a Move-Undo bar appears, and pressing Undo puts the tile
        back where it was.
    """)
    tester.check("""
        The chat-folder filter shows only artifacts that sessions in that folder (and its nested
        folders) touched. A folder no chat used shows an empty list, not every artifact.
    """)
    tester.check("The Open button and the overflow menu are visible on a tile with no hover.")
    tester.check("Search Artifacts finds the artifact by its name, and choosing it opens it.")
    tester.check("""
        The first click opens a read-only preview of the file with a star. After the file is
        deleted, opening the row again shows the standard missing-file state, not a blank page or an
        error.
    """)

    tester.look_for("""
        Any list that shows chat messages, files or other sessions' items as if they were artifacts.
    """)
    tester.look_for("Edits lost without a prompt, or a prompt that stays after you chose Leave.")
    tester.look_for("A blank frame or a page flash when an artifact opens in the side panel.")
