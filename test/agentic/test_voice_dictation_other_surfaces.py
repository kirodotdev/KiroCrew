"""Story voice-dictation-other-surfaces, for an AI tester. It has no gate, so it only reports. README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic

from .presets import linux_and_mac


@agentic.story(
    priority="P1",
    sign_in="idc",
    preconditions={"kiro_cli": "signed-in"},
    operator_steps=[
        """
        The test machine needs a working microphone. Speak into it yourself, or play a recorded
        phrase on a phone held next to it. Allow microphone access when the operating system asks.
        """,
        """
        Slack is already connected to a test workspace, and speech-to-text is turned on in Settings
        → Voice. Sign in to the test Slack workspace with its test member account.
        """,
        """
        Make an audio file that is larger than the upload limit of voice clips, for example with
        `ffmpeg -f lavfi -i anullsrc=r=16000:cl=mono -t 7200 -c:a libmp3lame ~/too-long.mp3` (adjust
        the length until it is over the limit shown in Settings → Voice or the guide).
        """,
    ],
    known_issues="#9787 #25024 #26452 #23931 #25756 #25819 #9347 #9348",
)
@linux_and_mac
@agentic.budget(minutes=45)
@agentic.variant(
    "abort-upload-closes-tab",
    change="""
        Start a batch dictation that uploads an audio file (stop a long dictation, so the clip is
        sent as one upload), and close the browser tab at once while the upload or the transcription
        is running. After a minute the gateway has cancelled the decode, no speech process is left
        running, and the uploaded clip is gone from the temp folder.
    """,
    known_issues="#30579",
)
def test_voice_dictation_other_surfaces(tester):
    """I use my voice in bot chats, split panes, comment boxes and Slack voice memos

    As someone who uses my crew in many places, I want dictation to work the same way in a bot's
    chat, in each pane, in comment boxes and in Slack voice memos, and to say clearly when an audio
    file is too big, so that I can speak wherever I would otherwise type.
    """
    tester.play("""
        Open the Bots page and open one bot's chat. Press the dictation key, say "Ask the team what
        changed this week.", and release. Then click the mic in the message box. Then open the crew
        window from the same bot and click its mic. Send what you dictated.
    """)
    tester.play("""
        Open a second pane next to the first so two chats are side by side. Click into the left
        pane, hold the dictation key and start speaking, and halfway through click into the right
        pane while the key is still down. Release the key.
    """)
    tester.play("""
        Open a document, select a line, and add a comment to the selection. Click the mic in the
        comment box and dictate a sentence. Then open a thread reply box in another place and click
        its mic while the first one is still recording. Last, turn voice off in Settings → Voice and
        look at both boxes again.
    """)
    tester.play("""
        Upload the over-long audio file (drag it onto the chat, or use the audio attach button) and
        read what comes back.
    """)
    tester.play("""
        In the test Slack workspace, send the app a voice memo that says "What is on my schedule
        today?" and watch the message while it is being transcribed. Then send the over-long audio
        file as a memo.
    """)

    tester.check("""
        In a bot's chat, the dictation key, the mic and the crew-window mic all work as in a normal
        chat, and what is sent to the bot is text only.
    """)
    tester.check("""
        With two panes, the words go into the pane that has the focus. If the binding is lost in the
        middle of the hold, what you have said so far is put into the box and is not sent.
    """)
    tester.check("""
        The comment and the thread reply get the dictated text in the box and do not post it. Only
        one mic records at a time, and with voice turned off the mic is not shown in either box.
    """)
    tester.check("""
        The over-long file is refused with a clear message that names the limit. No partial
        transcript is added anywhere.
    """)
    tester.check("""
        A Slack voice memo gets a :studio_microphone: reaction while it is being transcribed, and
        the transcript is answered. The over-long memo is refused with a note in Slack and no
        partial transcript.
    """)

    tester.look_for("""
        Whether the :studio_microphone: reaction is removed when the transcription ends.
    """)
    tester.look_for("""
        Whether an older transcript of the same memo appears twice after a gateway restart.
    """)
    tester.look_for("""
        Whether the mic in the crew window shows the same state as the one in the chat box.
    """)
