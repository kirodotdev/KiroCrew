"""Story chat-attachments-and-paste, for an AI tester. It has no gate, so it only reports. README.md says how to read it.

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
        Before the story, set the dashboard upload limit (dashboard.upload_max_mb) to 20 and prepare
        these files on the tester's machine: a 9 MB .png, a 25 MB file, a small .exe, a 15 MB file,
        a second 15 MB file, a screenshot 6000 px wide, one small file of each type .txt, .xwiki,
        .tsv, .jsonl, .drawio, .toml, .kt, .vue, .mp3 and .mov.
        """,
        """
        Also prepare: a WebP picture saved with the name photo.jpeg, a normal HEIC photo, an
        unreadable HEIC file (a few random bytes named broken.heic), an oversized HEIC (over the
        limit), three SVG files that have only a viewBox and no width or height, two different files
        both named logo.png in folders a/ and b/, a phone photo in MPO format, a text file of 200
        lines, and a text file of 40,000 characters.
        """,
        """
        Put a 200 MB file in the test project so it shows in the Files panel, and make uploads slow
        on request (for example with browser network throttling) for the slow-upload steps.
        """,
        """
        For the DeepSeek, iOS Safari and desktop app variants prepare the model, the iPhone and the
        desktop app named in the variant.
        """,
    ],
    known_issues="""
        #18617 #17348 #1488 #12915 #17382 #17961 #23153 #2520 #3265 #240 #1941 #22381 #21134 #13039
        #9994 #8572 #11365 #25213 #12450 #5704 #8041 #23701 #10294 #3439 #16583 #14347
    """,
)
@linux
@agentic.budget(minutes=60)
@agentic.variant(
    "deepseek-image-paste",
    change="""
        Use a real backend and choose the DeepSeek model. Copy an image from a web page and paste it
        in the composer. The chat must show a "not attached" note that says that model cannot take
        images, and no image must be sent.
    """,
    known_issues="#21317",
)
@agentic.variant(
    "ios-safari-paste",
    change="""
        On the test iPhone in Safari, paste a block of text that ends with blank lines. The text
        must appear. Then paste again using the keyboard's suggestion bar: it must paste once, not
        twice.
    """,
    machines=["macos-arm64", "phone"],
    known_issues="#6657 #19671",
    also={"placement": "phone"},
)
@agentic.variant(
    "desktop-app-drag",
    change="""
        In the desktop app, drag a folder from the file manager onto the chat: its path is inserted
        in the composer. Drag a session row from the sidebar into the composer: a reference chip
        appears. Do the same with an incognito session row: it must be refused with a message.
    """,
    machines=["macos-arm64"],
    known_issues="#3205 #2186",
)
def test_chat_attachments_and_paste(tester):
    """Attaching files and pasting into chat: uploads, size limits, big pastes, images, sketches and
    drops

    As someone who shows my agent screenshots, documents and long logs, I want attaching, pasting
    and dropping to work for every normal file type, to tell me clearly when a file is refused, and
    to keep my message while an upload runs, so that I can give the agent what it needs without
    retrying or losing my text.
    """
    tester.play("""
        Open a new chat. Click the attach button and add the 9 MB .png, then the 25 MB file (over
        the 20 MB limit), then the small .exe. Read what shows after each.
    """)
    tester.play("""
        Ask the operator to make uploads slow. Attach the first 15 MB file and, while its progress
        shows, type "here it is" and press Send. Then ask the operator to restore the network speed.
    """)
    tester.play("""
        Copy the 200-line text file and paste it in the main chat composer. Open a split view and
        paste it there too, then open the side chat panel and paste it a third time. In the main
        composer also press Ctrl+Shift+V (Cmd+Shift+V on macOS) with the same text on the clipboard.
    """)
    tester.play("""
        Clear the composer and paste two different big blocks one after the other (the 200-line
        file, then 100 lines of any other text), send, press Up, then send again. Double-click one
        of the chips.
    """)
    tester.play("""
        In a web page, copy an image and paste it in the composer. Then drag any file from your file
        manager over the chat pane and drop it. Finally drag a session row from the sidebar over the
        chat pane.
    """)
    tester.play('Attach the screenshot that is 6000 px wide and send "describe this image".')
    tester.play("""
        Ask the operator to make uploads slow. Attach the two 15 MB files and paste a screenshot,
        then click the cancel button for the uploads. Ask the operator to restore the speed.
    """)
    tester.play("""
        Attach the small files of each type: .txt, .xwiki, .tsv, .jsonl, .drawio, .toml, .kt, .vue,
        .mp3 and .mov. Look at how each is shown.
    """)
    tester.play("Click +, choose Sketch, draw a house and click Attach to message.")
    tester.play("Open the Files panel and download the 200 MB file.")
    tester.play("""
        Attach photo.jpeg (the WebP). Then paste, pick with the attach button and drop the HEIC
        photo, one after the other, and then try broken.heic and the oversized HEIC with typed text
        still in the composer.
    """)
    tester.play("Attach the phone photo saved as MPO and send it.")
    tester.play("""
        Attach the three viewBox-only SVG files. Then attach the two logo.png files from folders a/
        and b/ and open each attachment.
    """)
    tester.play("Open the side chat panel and paste the 40,000-character text, then press Send.")
    tester.play("""
        Type and send "please look at the file called
        really-long-name-of-the-screenshot-that-goes-on.png" as plain prose, with nothing attached.
    """)

    tester.check("""
        The 9 MB .png attaches with a thumbnail. The 25 MB file and the .exe are refused with a
        message that names the file and the limit (20 MB, or the unsupported type), and nothing else
        is lost.
    """)
    tester.check("""
        Send is held while the file uploads and the message goes out together with the file when the
        upload ends, and the typed text is kept.
    """)
    tester.check("""
        Each big paste becomes a chip "[ Paste #N · M lines ]" with a preview in the main chat,
        split view and side chat, and Ctrl+Shift+V pastes the raw text inline.
    """)
    tester.check("""
        Each chip expands to its own text in the sent message, Up recalls the message with both
        chips, and a double-click on a chip expands it.
    """)
    tester.check("""
        The pasted image attaches with a file name, the dropped file gives a full-pane overlay and
        attaches, and dragging a session row shows no overlay and attaches nothing.
    """)
    tester.check("""
        A "Resized" badge appears on the large screenshot, the agent describes it, and the chat can
        still be used afterwards.
    """)
    tester.check("""
        The cancel button reads "Cancel 3 uploads", cancelling stops all of them, and the attach
        button is back.
    """)
    tester.check("""
        All the file types are accepted and the code files (.kt, .vue, .toml and similar) are shown
        as code.
    """)
    tester.check("""
        Two files are attached, sketch-<timestamp>.png and sketch-<timestamp>.excalidraw.
    """)
    tester.check("The 200 MB download completes with the full file size.")
    tester.check("""
        The WebP is stored with a .webp extension. The HEIC photo is converted to JPEG in the
        browser and attached each way. The unreadable and the oversized HEIC each give their own
        message, and the typed draft stays in the composer.
    """)
    tester.check("The MPO photo stays a JPEG and is not converted to another format.")
    tester.check("""
        All three SVGs are visible in the chat, and each of the two logo.png attachments opens its
        own file.
    """)
    tester.check("""
        The refusal for the 40,000-character text names a realistic character limit, not an
        unrelated size.
    """)
    tester.check("""
        The prose message sends, and the long ".png" word is not treated as an attachment.
    """)

    tester.look_for("A progress indicator that stays after the upload ends or is cancelled.")
    tester.look_for("A message sent without its file, or a file that arrives twice.")
    tester.look_for("A refusal that does not name the file or the limit.")
