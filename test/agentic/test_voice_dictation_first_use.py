"""Story voice-dictation-first-use, for an AI tester. It has no gate, so it only reports. README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic

from .presets import linux_mac_and_windows


@agentic.story(
    priority="P0",
    sign_in="idc",
    preconditions={"kiro_cli": "signed-in"},
    operator_steps=[
        """
        The test machine needs a working microphone. Speak into it yourself, or play a recorded
        phrase on a phone held next to it, or route a virtual audio cable into its default input.
        """,
        """
        Allow microphone access for the browser or the desktop app when the operating system asks.
        """,
    ],
    known_issues="#16857 #984 #15340 #16112 #5495 #12444",
    also={"persona": "new-user"},
)
@linux_mac_and_windows
@agentic.budget(minutes=45)
@agentic.variant(
    "release-during-model-load",
    change="""
        Use a machine whose speech model has not been downloaded. Press the mic, say one short
        sentence, and stop before the model has finished loading. "Loading model" must show, the
        sentence must still be transcribed once loading ends, and a cancel control you can press
        must be visible during the load. Repeat, and this time press Esc during the load. The
        pending audio is discarded, the message box unlocks, and you can type in it again.
    """,
    known_issues="#9867 #13397 #13919 #17427",
)
@agentic.variant(
    "record-silence",
    change="""
        Press the mic and stay silent for 10 seconds, then stop. The message box stays empty and no
        error is shown.
    """,
    known_issues="#13133",
)
@agentic.variant(
    "navigate-away-before-result",
    change="""
        Dictate a sentence, stop, and at once switch to another page (for example Settings) before
        the transcript appears. Return to the chat. The transcript must be in the message box of the
        chat you dictated in.
    """,
    known_issues="#4288",
)
@agentic.variant(
    "switch-session-while-transcribing",
    change="""
        Start dictation in chat A, stop, and while its transcription is still running open chat B.
        The mic in chat B must be disabled and say "Transcribing..." until A's transcription ends.
        After that, type half a sentence in B, put the caret in the middle, and dictate. The words
        go in at the caret and not at the end. Press Esc during a dictation in B and it is
        cancelled. A's late transcript lands in A, never in B.
    """,
    known_issues="#1120 #1129 #1371",
)
@agentic.variant(
    "switch-mode-mid-dictation",
    change="""
        While the mic is recording, switch the chat to another mode from the mode selector.
        Recording continues, and after you stop, the words you said are in the message box.
    """,
    known_issues="#22603",
)
@agentic.variant(
    "toggle-streaming-mid-utterance",
    change="""
        While dictating, open Settings → Voice in a second tab and switch the streaming preference
        off (or on), then stop dictation in the first tab. Dictation stops cleanly with no stuck
        recording indicator and no error.
    """,
    known_issues="#14165",
)
@agentic.variant(
    "cancel-leaves-no-processes",
    change="""
        Start dictation, speak for 5 seconds, then cancel. In a terminal run `ps aux | grep -E
        "ffmpeg|whisper"`. No ffmpeg or whisper process owned by Kiro Crew is left running, and the
        temporary audio files it created are gone from the temp folder.
    """,
    machines=["ubuntu-24.04-desktop"],
    known_issues="#5809",
)
@agentic.variant(
    "local-decode-failure",
    change="""
        Make the local speech model fail to decode (for example point `stt.model` at a file that is
        not a model, or delete the model file between loading and use), then dictate a sentence. A
        visible error says that transcription failed and why. The mic does not just go quiet.
    """,
    known_issues="#8425",
)
@agentic.variant(
    "stt-server-error",
    change="""
        Make the speech-to-text service answer with a server error (5xx), for example with a cloud
        provider whose endpoint is blocked or a test stub that returns 503. Dictate a sentence. An
        error strip appears with Retry, Save recording and Discard. The audio is kept until you
        choose. Retry works once the service is back.
    """,
    known_issues="#19187",
)
def test_voice_dictation_first_use(tester):
    """I try dictation for the first time, from the disabled mic to my first spoken message

    As someone who would rather talk than type, I want the mic button in the chat box to tell me why
    it does not work, then to catch my first words on the first try once I turn voice on, so that I
    can dictate a message without learning how speech-to-text is set up.
    """
    tester.play("""
        On a fresh install where speech-to-text has never been turned on, open a chat and click the
        mic button in the message box. Read the window that opens and click the link in it.
    """)
    tester.play("""
        In Settings → Voice, read the Whisper model picker and the line under it, turn voice on
        (accept the extra install it offers), and open the dictation panel from the chat to see
        which backend it says it uses.
    """)
    tester.play("""
        Go back to the chat, press the mic once and start speaking straight away ("Please list the
        three newest files in my project folder.") without waiting for any sign that it is
        listening. Stop and read the live transcript.
    """)
    tester.play("""
        Dictate a long passage of at least 12 sentences (read a paragraph aloud). While it is still
        recording, scroll the transcript preview up with the mouse wheel, read the early part, then
        scroll back down.
    """)
    tester.play("Stop dictation, check that the text is in the message box, and send it.")

    tester.check("""
        The disabled mic opens a window that gives the exact reason voice is off and a link that
        lands on Settings → Voice.
    """)
    tester.check("""
        The first click on the mic captures the first words you say. The transcript never starts
        with a made-up "Thank you." and the dictation panel shows the live transcript while you
        speak.
    """)
    tester.check("""
        The Whisper model picker says that the first use downloads the model, before any download
        starts.
    """)
    tester.check("""
        The dictation panel names the real backend in use (for example CPU), not a placeholder or an
        empty field.
    """)
    tester.check("""
        While you scroll up in the preview, earlier text stays readable and the preview does not
        jump to the bottom. It follows the newest words only when it is already at the bottom, and
        the mouse wheel does not scroll the chat behind it.
    """)

    tester.look_for("""
        Time from the first click on the mic to the first words showing in the preview, on a machine
        that has never run speech-to-text.
    """)
    tester.look_for("""
        Whether the link in the disabled-mic window works when the dashboard is opened from a phone
        browser.
    """)
    tester.look_for("""
        Whether a second click on the mic, after the first dictation, behaves the same as the first.
    """)
