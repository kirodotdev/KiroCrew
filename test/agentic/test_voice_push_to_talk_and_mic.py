"""Story voice-push-to-talk-and-mic, for an AI tester. It has no gate, so it only reports. README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic


@agentic.story(
    priority="P0",
    sign_in="idc",
    preconditions={"kiro_cli": "signed-in"},
    operator_steps=[
        """
        The test machine needs a working microphone. Speak into it yourself, or play a recorded
        phrase on a phone held next to it.
        """,
        """
        Plug in a second audio input (a headset or USB microphone) when the steps ask for a second
        device, and unplug it again at the end. If no second device is available, use a virtual
        input device such as a loopback cable.
        """,
        """
        Allow microphone access for the desktop app or the browser when the operating system asks.
        """,
    ],
    known_issues="#2281 #1283 #17609 #17994 #22012 #25915",
)
@agentic.machines("macos-arm64", "windows-11", "ubuntu-24.04-desktop")
@agentic.budget(minutes=40)
@agentic.variant(
    "shortcuts-survive-upgrade",
    change="""
        Rebind the dictation key and change another shortcut, then upgrade Kiro Crew to the next
        build (or reinstall over the current one) and open Settings → Voice again. Both shortcuts
        keep the values you set and are not reset to the defaults.
    """,
    known_issues="#21832",
)
@agentic.variant(
    "phone-hold-to-talk",
    change="""
        On the phone, open the chat, tap the mic once to switch to hold-to-talk mode, hold the bar
        and speak, and let go. The transcript goes into the message box as a draft and is sent only
        if `stt.submit_on_release` is on. Then hold the bar again, drag your finger off the bar
        upwards, and let go. The bar says "Release to cancel" while you are off it, the recording is
        thrown away, and the message box has its normal height afterwards.
    """,
    machines=["macos-arm64", "phone"],
    known_issues="#5700 #5936",
)
@agentic.variant(
    "phone-slide-to-send",
    change="""
        Turn on `stt.slide_to_send` and keep "Send when the key is released" off. On the phone, hold
        the bar, speak, slide up and to the right, and let go. The bar says "Up-right to send" while
        you are there (or "to steer" while a turn is running), and the transcript is sent as soon as
        it is ready, or steers the running turn. Repeat and slide straight up instead. This still
        cancels and sends nothing.
    """,
    machines=["macos-arm64", "phone"],
    known_issues="#29377",
)
def test_voice_push_to_talk_and_mic(tester):
    """I talk to my crew with a held key, pick my microphone, and use hold-to-talk on my phone

    As someone who dictates all day, I want to hold a key to talk, choose which microphone is used,
    and send what I said the moment I let go, so that I can talk to my crew without touching the
    mouse.
    """
    tester.play("""
        Open the desktop app. In Settings → Voice, find the key that starts dictation (right Option
        on a Mac, Alt+Shift+Space on Windows and Linux). Hover over the mic button in the chat box
        and read the tip. Rebind the key to another combination, then hover over the mic button
        again.
    """)
    tester.play("""
        In the chat box, hold the key, say "Rename the notes file to meeting-notes dot md and tell
        me when it is done.", and release. Then tap the key quickly once, say a short sentence, and
        tap it again.
    """)
    tester.play("""
        In Settings → Voice, open the microphone list. Note which device is the default and read the
        level test. Choose the second device, say a sentence, and watch the level bar. Then start
        recording from the chat box and change the microphone from the chat box's own list while it
        is still recording, and say another sentence.
    """)
    tester.play("""
        In Settings → Voice, turn off "Start dictation with a key". Press the key in the chat box,
        then click the mic button.
    """)
    tester.play("""
        Turn the key back on. Check that "Send when the key is released" (`stt.submit_on_release`)
        is off, then turn it on. Hold the key, say "What time is it?", and release without touching
        anything else.
    """)

    tester.check("""
        The tip over the mic button reads "Voice input (<key>)" with the key you have set, and it
        shows your new key after the rebind without a reload.
    """)
    tester.check("""
        Holding the key records. When you let go, the text lands in the message box with the last
        words you said still in it. A quick tap latches recording on until you tap again.
    """)
    tester.check("""
        The microphone list shows the name of the default input and a level test. After you pick the
        second device, that device captures your voice and is the one marked as live, including when
        you change it in the middle of a recording.
    """)
    tester.check("""
        With the key setting off, pressing the key records nothing and the mic button still works.
    """)
    tester.check("""
        "Send when the key is released" is off by default. With it on, the message is sent once,
        after the final transcript and the text clean-up have finished, and never twice and never
        with the last words missing.
    """)

    tester.look_for("""
        Whether right Option on a Mac also types or beeps in the focused field while it is held.
    """)
    tester.look_for("""
        Whether the key still works when the app is in the background or another window is focused.
    """)
    tester.look_for("Whether the level test keeps running after the settings page is closed.")
