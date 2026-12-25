"""Story voice-settings-and-config, for an AI tester. It has no gate, so it only reports. README.md says how to read it.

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
        phrase on a phone held next to it.
        """,
        "Allow microphone access for the browser or desktop app when the operating system asks.",
        """
        Have a Whisper model file in ggml format and its sha256 ready for the custom-model step (any
        small model file that works with Whisper).
        """,
        """
        Stage two AWS CLI profiles for a disposable AWS account. The first profile may use
        Transcribe and Polly. The second profile exists but is not allowed to call Transcribe (the
        third variant uses it). Never use a personal, shared or production account.
        """,
        """
        Create one Transcribe custom vocabulary in the test account that holds a word you will say
        (for example "Zephyrine").
        """,
        """
        The test machine needs a working microphone. Speak into it yourself, or play a recorded
        phrase on a phone held next to it. Allow microphone access when the operating system asks.
        """,
        """
        For the bilingual step, say one sentence in English and one in a second language you can
        speak (Spanish is fine).
        """,
    ],
    known_issues="""
        #352 #1180 #2192 #2597 #3018 #3559 #4938 #8937 #11360 #11584 #13315 #14918 #16384 #17680
        #19126 #29029
    """,
)
@linux_and_mac
@agentic.budget(minutes=85)
@agentic.variant(
    "dashboard-only-gateway",
    change="""
        Use a gateway that was started for the dashboard only (no desktop app, no messaging
        channels). Change the speech provider, language and push-to-talk key in Settings → Voice,
        restart the gateway, and open Settings → Voice again. Every value you changed is still
        there.
    """,
    machines=["ubuntu-24.04-server"],
    known_issues="#1891",
)
@agentic.variant(
    "broken-edition-provider",
    change="""
        Install or enable a speech-to-text provider that cannot start (for an edition that ships its
        own provider, remove one of the files it needs). Click the mic in a chat. The voice-disabled
        window shows the reason the provider itself gives, in its own words, and not a generic
        "voice is off".
    """,
    known_issues="#23571",
)
@agentic.variant(
    "concurrent-decoders-after-upgrade",
    change="""
        Right after upgrading Kiro Crew to a newer build, start two dictations at the same moment
        (two browser tabs, or the app and a phone). Both are transcribed. No message says "decoder
        missing" and the second one does not need a restart.
    """,
    known_issues="#23381",
)
@agentic.variant(
    "profile-lacks-transcribe",
    change="""
        Choose the second profile, which is not allowed to call Transcribe, and dictate a sentence.
        The mic reports "AWS denied Transcribe" (`stt_aws_access_denied`) and the words you said are
        not silently dropped.
    """,
    known_issues="#15968",
)
@agentic.variant(
    "stream-cap-and-network-drop",
    change="""
        Dictate for longer than 5 minutes (read a long text aloud without stopping). Then, in a
        second recording, switch Wi-Fi off for a few seconds in the middle of a sentence and on
        again. At the cap and at the drop a sound plays, the last sentence you said is kept in the
        message box and not lost, and you are not asked to sign in to AWS again.
    """,
    known_issues="#17923 #18199 #19550",
)
@agentic.variant(
    "polly-voice-list-without-aws-cli",
    change="""
        On a machine with no `aws` command (or with AWS CLI v1 only), open the Polly voice picker in
        Settings → Voice. The voice list still shows, and the gateway log does not fill up with
        repeated errors on every open.
    """,
    known_issues="#1799 #13962",
)
@agentic.variant(
    "edition-voice-language",
    change="""
        Use a build whose text-to-speech comes from an edition provider. Pick a Language in Settings
        → Voice, then read a reply aloud, and it is spoken in that language. Then set
        `voice_reply.language_code` to "bad tag!" in the config. Saving it through the API answers
        400 `voice_language_invalid`. Switch the provider to Polly, and the Language select is no
        longer shown.
    """,
    known_issues="#23583",
)
@agentic.variant(
    "polly-engine-not-in-region",
    change="""
        Pick a Polly engine that the region of your profile does not offer (for example a neural
        voice in a region that has none), then click Read aloud. A notice names the Polly rejection
        (`voice_polly_rejected`) and points at the engine and region, and no audio plays.
    """,
    known_issues="#22545",
)
def test_voice_settings_and_config(tester):
    """I tune the speech-to-text settings and the voice API, and Kiro Crew tells me when a value is
    wrong; i switch dictation and read-aloud to my AWS account and know what I am agreeing to

    As someone who sets Kiro Crew up by editing its config and calling its API, I want the Voice
    settings page, `kirocrew doctor` and the voice API to agree with the config and to refuse bad
    values in plain words, so that a typo or an old setting never leaves me with a silent mic. As
    someone whose team already pays for AWS, I want to use Amazon Transcribe for dictation and
    Amazon Polly for read-aloud, to be asked before anything that costs money is called, and to get
    clear messages when my profile cannot do it, so that I can use better voices and languages
    without a surprise bill or a silent failure.
    """
    tester.play("""
        On a machine that has no ffmpeg installed, run `kirocrew doctor` and read the Speech-to-Text
        section.
    """)
    tester.play("""
        Edit the Kiro Crew config so that `stt.provider` is "faster", restart the gateway, open
        Settings → Voice, and dictate one sentence. Then read the gateway log.
    """)
    tester.play("""
        Go back to the `kirocrew doctor` output and follow the ffmpeg hint it gave, then run
        `kirocrew doctor` again.
    """)
    tester.play("""
        Set `stt.provider` to off and click the mic in a chat. Then set `stt.provider` to a value
        that does not exist (for example "wibble") and click the mic again. Put it back to a real
        provider afterwards.
    """)
    tester.play("""
        In Settings → Voice, open the speech language list and look for Korean and Vietnamese
        (vi-VN). Switch the provider to Amazon Transcribe and look at the fields that appear.
    """)
    tester.play("""
        Set `stt.model` to "custom" with the path of your ggml file and its sha256, and dictate a
        sentence.
    """)
    tester.play("""
        In the dashboard open the browser developer console and run `fetch('/api/voice/config',
        {method: 'PUT', headers: {'content-type': 'application/json'}, body: JSON.stringify({engine:
        123})}).then(r => r.json().then(j => console.log(r.status, j)))`. Then reload Settings →
        Voice.
    """)
    tester.play("""
        In Settings → Voice choose Amazon Transcribe and pick the first AWS profile, but do not
        confirm any consent yet. Click the Read aloud button on a reply and read what comes back.
        Then click the mic and read what comes up.
    """)
    tester.play("""
        Confirm the consent the page shows. Open the vocabulary list in Settings → Voice, pick your
        custom vocabulary, and dictate "Please ask Zephyrine to review the plan."
    """)
    tester.play("""
        Set `stt.transcribe_languages` to two languages (for example "en-US" and "es-US"). Dictate
        one sentence in each language in one go.
    """)
    tester.play("""
        Turn on `stt.endpointing` (it is off by default) and dictate one sentence, then stop talking
        and wait without touching the keyboard.
    """)
    tester.play("""
        Change the speech profile in Settings → Voice to the second profile (or another account's
        profile) and open the consent again. Confirm it.
    """)

    tester.check("""
        `kirocrew doctor` has a Speech-to-Text section that reports each dependency as found or
        missing, and the ffmpeg hint it prints is enough to install ffmpeg. The second run reports
        ffmpeg as found.
    """)
    tester.check("""
        With provider "faster" (retired) the gateway serves `local` instead, writes one log line
        saying "faster" is retired, and streaming dictation works without any system ffmpeg.
    """)
    tester.check("""
        With the provider off, the mic says speech-to-text is disabled. With a made-up provider,
        dictation also fails closed with a clear message and does not fall back to some other
        provider.
    """)
    tester.check("""
        The language list has Korean and vi-VN. Choosing Transcribe shows the Transcribe fields
        (region, language, vocabulary) and no leftover local-model fields.
    """)
    tester.check("A custom model with a matching sha256 is used and nothing is downloaded.")
    tester.check("""
        The PUT answers 200 with a warning code `voice_engine_unknown`, no HTTP 500. After the
        reload, the engine setting still shows its old value and not 123.
    """)
    tester.check("""
        Before the first paid AWS call, a consent prompt appears. Read aloud without consent returns
        `voice_consent_required` with a fixed notice that names neither the profile nor the region.
    """)
    tester.check("""
        The vocabulary list shows the vocabularies in the test account
        (`stt.transcribe_vocabulary`), and the one you chose is used: "Zephyrine" comes out spelled
        right.
    """)
    tester.check("""
        Both languages are transcribed in one dictation, each sentence in its own language.
    """)
    tester.check("""
        With `stt.endpointing` on, the message is sent by itself after you finish the sentence, as
        if you had pressed Enter. With it off (the default) it is not.
    """)
    tester.check("""
        After the profile change, the consent shows the new account and confirming it works. There
        is no 409 error.
    """)

    tester.look_for("Whether the doctor hint names the right package manager for this machine.")
    tester.look_for("""
        Whether the gateway log repeats the "retired" line on every request or only once.
    """)
    tester.look_for("""
        Whether a wrong sha256 on the custom model gives a message that says which value did not
        match.
    """)
    tester.look_for("""
        Whether anything spoken or sent to AWS before consent appears in the gateway log.
    """)
    tester.look_for("How long after the last word the endpointing waits before sending.")
    tester.look_for("Whether the consent text says that it costs money.")
