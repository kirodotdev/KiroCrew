"""Story artifacts-comments, for an AI tester. It has no gate, so it only reports. README.md says how to read it.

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
        Before the story, save three artifacts in the Library: review-me.md (a few paragraphs, a 3x3
        table and a small image), second.md (a short note) and sample.py (a code file of at least 8
        lines).
        """,
        "Use the real model backend so that the agent receives and answers the comments.",
        """
        For the offline step, be ready to stop the gateway or cut the network on request, and to
        restore it. Variants name any other setup.
        """,
    ],
    known_issues="""
        #12998 #12255 #8360 #23144 #2529 #11817 #803 #10719 #9786 #21120 #8348 #22285 #25585 #25825
        #24442 #25908 #20493 #14075 #17920
    """,
)
@linux
@agentic.budget(minutes=40)
@agentic.variant(
    "file-panel-offline",
    change="""
        Do this in a chat's file panel instead of the artifact page: open a file in the panel, add
        comments to it, then stop the gateway (or cut the network). Submit All must be disabled and
        the comments must still be there. After the connection is back, Submit All must work.
    """,
    known_issues="#8348",
)
@agentic.variant(
    "refused-batch-send",
    change="""
        The operator makes the gateway refuse the batch comment send. Add two comments and press
        Submit All. The refusal must be shown next to the Submit button in plain words, and your
        comments must be handed back to you, not lost.
    """,
    known_issues="#22285",
)
@agentic.variant(
    "non-owner-user",
    change="""
        The operator signs in a second dashboard user who does not own review-me.md. That user tries
        to delete the artifact and to save a change to it. Both must fail with a 403 error with the
        code `owner_only`, and the artifact must stay unchanged.
    """,
    known_issues="#17920",
)
@agentic.variant(
    "symlinked-artifact-path",
    change="""
        The operator replaces the stored file of second.md with a symlink to a test file outside the
        artifacts folder that contains only the made-up line `not-a-real-secret`. Open second.md in
        the dashboard and try to save an edit to it. Both the read and the write must be refused,
        the made-up line must not show anywhere on the page, and the file the symlink points at must
        be unchanged.
    """,
)
@agentic.variant(
    "corrupt-comments-json",
    change="""
        The operator overwrites the `comments.json` file of review-me.md with text that is not valid
        JSON (for example `{oops`). Open the artifact. It must still open, its comments list must be
        empty, and adding a new comment must still work.
    """,
    known_issues="#24442",
)
@agentic.variant(
    "removed-activity-routes",
    change="""
        While signed in to the dashboard, open `/api/activities` and then `/api/comments` on the
        gateway's address in the browser address bar (or request them with curl using the
        dashboard's session). Both must answer 404 Not Found.
    """,
    known_issues="#25908",
)
@agentic.variant(
    "touch-image-box",
    change="""
        Open review-me.md in the phone's browser (or on a touch screen). Drag a finger over the
        image. It must only scroll the page, and no comment box may be drawn. A tap on the image
        must still open the lightbox.
    """,
    machines=["macos-arm64", "phone"],
    known_issues="#20493",
    also={"placement": "phone"},
)
def test_artifacts_comments(tester):
    """Commenting on artifacts: select text, code, tables and images, then send them to the agent

    As someone reviewing an artifact the agent wrote, I want to select any part of it, leave
    comments and send them all to the agent in one go, so that I can give precise feedback without
    copying text into the chat.
    """
    tester.play("""
        Open review-me.md from the Library. Select one sentence of text and look at what appears.
        Press Copy there and paste into a scratch text field.
    """)
    tester.play("""
        Select another sentence and type a comment straight away, without clicking anything first.
        Add three comments in total on different sentences. Then press Submit All twice in a row.
    """)
    tester.play("""
        Open sample.py. Select lines 3-5 and read the tooltip, then type a comment and save it.
        Click that comment in the sidebar.
    """)
    tester.play("""
        Back in review-me.md, select text that runs across table cells, from the first cell of row 1
        to the last cell of row 2, and add a comment.
    """)
    tester.play("""
        In review-me.md drag a box over the image and look at the comment composer. Cancel it, then
        click the image once without dragging.
    """)
    tester.play("""
        Open second.md. Add two comments, mark one of them resolved, then send the other to the
        agent for the first time with its send-to-agent button. Look at the composer, send it, then
        close and reopen the artifact's companion panel.
    """)
    tester.play("""
        In review-me.md add one more comment and press Submit All again. Compare the badge counts on
        the artifact with the number of comments you submitted.
    """)
    tester.play("""
        Press the sparkle button on the artifact page. In the embedded chat that opens, select text
        on the page and add a comment, then reload the page.
    """)
    tester.play("""
        Open review-me.md in two browser tabs, A and B. Edit it and save in tab B. Then edit it and
        save in tab A, which still shows the older version.
    """)
    tester.play("""
        Add a comment in review-me.md so one is waiting to be submitted. Ask the operator to stop
        the gateway (or cut the network). Look at Submit All and the waiting comment. Ask the
        operator to restore the connection.
    """)

    tester.check("""
        Selecting text opens a popover or composer that offers Copy, and Copy puts exactly the
        selected text on the clipboard.
    """)
    tester.check("""
        The comment box takes the first keystroke after a selection with no extra click. Three
        comments are listed. The first Submit All sends one message to the agent with all three. The
        second press sends nothing.
    """)
    tester.check("""
        The tooltip says "Comment on lines 3-5". After saving, a chip sits on lines 3-5 and the
        selection clears. Clicking the comment in the sidebar scrolls to those lines.
    """)
    tester.check("""
        The highlight covers exactly the selected cell range, with no extra cells or rows.
    """)
    tester.check("""
        Dragging a box opens a comment composer that names the image and gives the box as fractions
        of the image. A plain click opens the image in a lightbox.
    """)
    tester.check("""
        The composer is pre-filled with the comment. After reopening, the resolved comment is shown
        as resolved and is not in anything forwarded to the agent.
    """)
    tester.check("""
        The second Submit All sends only the new comment, and the badge counts match the number
        Submit All reports.
    """)
    tester.check("""
        The embedded chat opens beside the artifact. The anchored comment is still attached to the
        selected text after the reload.
    """)
    tester.check("""
        The save from the older tab fails with a 409 conflict message and does not overwrite what
        tab B saved.
    """)
    tester.check("""
        While offline, Submit All is disabled and the waiting comment is kept. After the connection
        is back, Submit All works and sends that comment.
    """)

    tester.look_for("""
        A second Submit All that resends comments, or a count badge that disagrees with what was
        sent.
    """)
    tester.look_for("A comment that ends up on the wrong lines, cells or text after a reload.")
    tester.look_for("""
        Comments lost when the connection drops or an artifact is saved by another tab.
    """)
