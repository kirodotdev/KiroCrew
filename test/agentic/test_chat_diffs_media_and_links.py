"""Story chat-diffs-media-and-links, for an AI tester. It has no gate, so it only reports. README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic

from .presets import linux


@agentic.story(
    priority="P1",
    sign_in="idc",
    operator_steps=[
        """
        Before the story, set up a replay fixture: a fake model service that answers a message of
        the form `replay <name>` with the text of the prepared file of that name, word for word, in
        one streamed reply, and otherwise says "ok". Use it only where a step says "replay".
        """,
        """
        Prepare a test project at ~/projects/demo that is a git repository with a remote branch
        origin/main, with src/x.py (500 lines), src/f.py (30 lines), a folder pkgdir/ with two
        files, a PNG image at /tmp/demo/pic.png, a 10 s video clip.mp4, and sample.docx, report.xlsx
        (two sheets) and data.json files. Also prepare a second PNG at /tmp/demo/gone.png that you
        delete during the story.
        """,
        r"""
        Prepare these replay files: img (the image ![x](/tmp/demo/pic.png)), media (![d](clip.mp4)
        and a file_send of pic.png), gone (![g](/tmp/demo/gone.png)), paths (C:\Users\x\file.txt,
        /tmp/文档/résumé.txt and /tmp/📁/a.txt, each in backticks), files (links to sample.docx,
        clip.mp4, report.xlsx and data.json, the last holding a JSON string with \n and \" escapes),
        refs (`src/x.py:447`, `src/f.py:10-20`, `./pkgdir/`, `origin/main`,
        [t](/abs/path/to/src/f.py), and bare `f.py:10-20`), openfile (the comment <!--
        kirocrew:open-file path="/abs/path/to/src/f.py" -->), sid (a link to /chat?sid= of a closed
        session, a link with a made-up id, and a link /chat?new=1&prefill=hello), issue (a GitHub
        new-issue link on a disposable test repo with title and body prefilled), links (a link to
        /chat?sid= of a closed session and the plain text chat-1380).
        """,
        """
        For the long diff step, have the fixture stream a unified diff of about 200 lines slowly
        (2-3 s total) so it can be watched while streaming.
        """,
        r"""
        Prepare these replay files, each as the exact reply text: 1 (a diff fenced block closed on
        the same line as the word **Summary**, and a sentence that says use ``` for code in the
        middle), 2 (an untagged fence holding one table row, one holding a link, one holding only
        headings and a list, and a line [x](#日本語)), 3 (a mermaid flowchart A-->B-->C), 4 (a fenced
        code block with one 400-character line), 5 (math written as \[ x^2 \] and \(a\)), 6 (a line
        of 5000 > characters, an error-report fence, and a text fence holding one long paragraph), 7
        (a paragraph with a <div> and a <details> tag in it, and the word <your-name>), 8 (four
        lines: **中文（括号）。**继续 / 见（https://example.com/b，`code`） / （https://example.com/a，后文 /
        **https://example.com**), 9 (a numbered list of three items, each followed by an indented
        bash fence with a different command), 10 (a code block of 300 lines), 11 (a bash fence
        holding pwd).
        """,
        """
        Prepare a test project at ~/projects/demo so that the terminal Run button has a shell to
        use.
        """,
    ],
    known_issues="""
        #84 #117 #848 #1204 #1213 #1337 #1424 #1715 #2019 #2615 #2683 #2876 #3092 #3214 #3519 #3636
        #3875 #3999 #4027 #4156 #6499 #7349 #7728 #7806 #7824 #7969 #8509 #8771 #8784 #8996 #9927
        #10202 #10246 #10424 #10430 #10648 #10753 #11009 #11167 #12671 #16121 #16600 #17316 #17539
        #18303 #18405 #18637 #18808 #19296 #19411 #20981 #22762 #23601 #25158 #25682 #29516 #30926
    """,
)
@linux
@agentic.budget(minutes=80)
@agentic.variant(
    "provider-link-chips",
    change="""
        Connect a GitHub account that is different from the account that owns a disposable test pull
        request, and have the replay fixture answer with: the pull request link, the same link
        inside **bold** followed by a full stop 。, an example.com Jira issue link, and a GitLab
        merge request link. Each link must show as a provider chip, the bold one without stray **
        characters and with the 。 outside the link, and clicking the pull request chip must open the
        Changes tab with the diff and the checks.
    """,
    sign_in="github",
    known_issues="#84 #117 #2019 #2683",
)
@agentic.variant(
    "windows-image-after-restart",
    change=r"""
        On Windows, use an image path in the Windows style (C:\Users\Test\Pictures\pic.png) in the
        message. After restarting the gateway and reopening the chat, the image must still show.
    """,
    machines=["windows-11"],
    known_issues="#10424 #11009",
)
@agentic.variant(
    "mermaid-in-inactive-remote-tab",
    change="""
        Start a second gateway as a test remote instance, open its chat in its own tab, and in that
        chat have the replay fixture answer with the mermaid flowchart. Switch to the first
        instance's tab, wait 10 s, switch back. The diagram must show as a real diagram and not as
        an empty box about 16 px high.
    """,
    known_issues="#10430",
)
@agentic.variant(
    "plantuml-diagram",
    change="""
        On a host where the plantuml command is on the PATH, have the replay fixture answer with a
        plantuml fence holding a small sequence diagram (Alice to Bob, one message). The gateway
        must draw it as a diagram. Then remove plantuml from the PATH, restart the gateway, and send
        the same reply again: the fence must stay a plain code block, with no error card.
    """,
    known_issues="#30926",
)
def test_chat_diffs_media_and_links(tester):
    """Diffs, images, video, file paths and links in chat: they render, open and navigate correctly;
    markdown and code in chat: fences, diagrams, math, wrapping and odd characters

    As someone who reviews the agent's work through the chat, I want diffs, pictures, videos, file
    paths and links in its replies to show up and open the right thing, so that I can check a change
    or follow a reference with one click and never end up on a dead link. As someone who reads long
    answers full of code, tables, diagrams and mixed-language text, I want every block to render the
    way it was meant, and the odd cases to stay readable instead of breaking the page, so that I can
    trust what I read and copy code without cleaning it up.
    """
    tester.play("""
        Open a new chat in ~/projects/demo and send "Show me a unified diff of 200 lines that
        changes src/x.py." Watch the diff while it streams and again when the reply has finished.
    """)
    tester.play("""
        Open Settings, find "Plain diffs" (use the settings search) and turn it on. Go back to the
        diff and read it.
    """)
    tester.play("""
        Turn Plain diffs off again. Make the diff panel narrow (drag the chat pane to about 500 px
        wide) and click the diff split toggle.
    """)
    tester.play("""
        Send "replay img". Read the image, then restart the gateway from the dashboard, reload and
        reopen the chat.
    """)
    tester.play("Right-click the loaded image in the message and read the menu.")
    tester.play("""
        Send "replay media". Play the video and seek to the middle with the progress bar. Then open
        the image card, view it full screen, and use Download.
    """)
    tester.play("""
        Send "replay gone", delete /tmp/demo/gone.png, reload the page, and read the chip.
    """)
    tester.play('Send "replay paths" and look at the three path chips.')
    tester.play("""
        Send "replay files" and click each link: the .docx, the .mp4, the .xlsx (click the second
        sheet tab), then the JSON string.
    """)
    tester.play("""
        Send "replay refs" and click each reference in turn: src/x.py:447, src/f.py:10-20,
        ./pkgdir/, origin/main, the [t] link and the bare f.py:10-20.
    """)
    tester.play('Send "replay openfile". Read the chip it makes, wait 10 s, then click the chip.')
    tester.play("""
        Send "replay sid". Click the closed-session link, then the link with the made-up id (wait up
        to 30 s), then the prefill link.
    """)
    tester.play("""
        Send "replay issue" and read the new-issue link, then click it (do not submit anything on
        GitHub).
    """)
    tester.play("""
        Send "replay links". Click the closed-session link normally, then Ctrl-click it (Cmd-click
        on macOS) and read the chat-1380 text.
    """)
    tester.play("""
        Open a new chat in ~/projects/demo and send "replay 1". Read the diff-fenced block and the
        sentence after it.
    """)
    tester.play("""
        Send "replay 2". Look at each of the three untagged fences, then click the [x](#日本語) link.
    """)
    tester.play("""
        Send "replay 3". Click the diagram, open View source and Copy source, then use Download as
        PNG and Download as SVG.
    """)
    tester.play("""
        Send "replay 4". Turn on the wrap toggle of the code block with the long line, then turn it
        off again, and with wrap off scroll the block sideways. Read the toggle's pressed state each
        time (use the browser accessibility inspector).
    """)
    tester.play('Send "replay 5" and look at both math expressions.')
    tester.play('Send "replay 6" and shrink the browser window to about 500 px wide, then back.')
    tester.play("""
        Send "replay 7" and read the paragraph with the HTML tags and the word in angle brackets.
    """)
    tester.play('Send "replay 8" and read each of the four lines, then hover each link.')
    tester.play('Send "replay 9" and read the list.')
    tester.play("""
        Send "replay 10" and scroll down until the end of the long code block is in view.
    """)
    tester.play("""
        Send "replay 11". On the bash block press the Run in terminal button, read the confirm
        dialog, and confirm.
    """)

    tester.check("""
        The diff is plain monospace text while it streams and gets syntax highlighting once the
        reply has finished.
    """)
    tester.check("""
        With Plain diffs on, the diffs show as plain monospace, without the highlighted view.
    """)
    tester.check("In a narrow panel the split toggle shows the diff in two columns.")
    tester.check("""
        The image shows before and after the gateway restart and the reload, not a broken-image
        icon.
    """)
    tester.check("""
        The menu lists Copy image above the usual bubble menu items, and choosing it puts a PNG on
        the clipboard (paste it into an image tool to check).
    """)
    tester.check("""
        The video plays and seeks to the point chosen. The image card opens a full-screen viewer and
        Download saves the file under its real name, pic.png.
    """)
    tester.check("""
        The chip for the deleted image says the file is missing, and it does not show a broken image
        or an endless spinner.
    """)
    tester.check("""
        All three paths, including the Windows style, the Unicode name and the emoji name, show as
        path chips with the full text.
    """)
    tester.check(r"""
        The .docx gives a download card, the .mp4 plays and seeks, the .xlsx shows its sheets as
        tabs, and the JSON string shows its escapes as written (\n and \" visible), not decoded.
    """)
    tester.check("""
        src/x.py:447 opens the file at line 447; src/f.py:10-20 opens it with lines 10 to 20 lit and
        then fading; ./pkgdir/ opens the directory browser; origin/main stays plain text; the [t]
        link opens the file panel; the bare f.py:10-20 without a folder shows as a Copy chip, not a
        link.
    """)
    tester.check("""
        The reply shows an Open file chip, nothing opens by itself during the 10 s wait, and the
        file opens only on the click.
    """)
    tester.check("""
        The closed-session link opens that chat; the made-up id shows a not-found message within
        about 30 s; the prefill link opens a new chat with "hello" in the composer.
    """)
    tester.check("""
        The GitHub new-issue link is clickable, shows its full text and is not hidden by redaction.
    """)
    tester.check("""
        A plain click on the closed-session link does not navigate away from the current chat, the
        Ctrl-click (Cmd-click) opens a new tab, and chat-1380 shows as a working link.
    """)
    tester.check("""
        The diff-fenced block does not swallow the text after it: "Summary" shows as normal bold
        prose, and the sentence about using ``` for code stays plain prose and does not open a code
        block.
    """)
    tester.check("""
        The untagged fence with a table row and the one with a link each show a Formatted/Raw card,
        the fence with only headings and a list stays a plain code block, and the [x](#日本語) link
        scrolls to its anchor in place without leaving the chat.
    """)
    tester.check("""
        Clicking the diagram opens it in a lightbox; View source and Copy source work; Download PNG
        and Download SVG each save a file that opens as the same diagram.
    """)
    tester.check("""
        The wrap toggle wraps the long line, its pressed state flips to true and back to false, and
        with wrap off the block's right edge fades while it scrolls sideways.
    """)
    tester.check("Both math expressions render as formatted math, not as raw backslashes.")
    tester.check("""
        The page stays responsive with 5000 > characters, the error-report fence shows as a code
        block, and the long text fence wraps inside the window.
    """)
    tester.check("""
        The page does not crash on the HTML tags, and <your-name> shows verbatim in the text.
    """)
    tester.check("""
        The bold Chinese text renders as bold, the link in the second line stops before the
        full-width comma when a code span follows, the link in the third line keeps the text after
        the comma in its address, and the bold link has no stray ** around it.
    """)
    tester.check("""
        All three bash blocks show their full bodies, and the numbering of the list is kept (1, 2,
        3).
    """)
    tester.check("""
        A Copy button also shows at the bottom of the code block taller than the screen.
    """)
    tester.check("""
        The confirm dialog shows the command pwd, and after confirming the command runs in the shell
        of the test project.
    """)

    tester.look_for("""
        Any file that opens at the wrong line, in the wrong pane, or opens without a click.
    """)
    tester.look_for("Media that shows but cannot seek, or downloads under a generated name.")
    tester.look_for("Links that navigate the current tab away and lose the unsent composer text.")
    tester.look_for("Text that is masked as if it were a secret when it is only a link or a path.")
    tester.look_for("""
        Text after a code block that turns into code, or code that leaks into the paragraph around
        it.
    """)
    tester.look_for("""
        Anything that makes the page scroll sideways as a whole instead of inside the block.
    """)
    tester.look_for("Copy buttons that copy rendered text instead of the source.")
    tester.look_for("A blank or tiny box where a diagram or card should be.")
