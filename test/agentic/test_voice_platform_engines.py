"""Story voice-platform-engines, for an AI tester. It has no gate, so it only reports. README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic


@agentic.story(
    priority="P1",
    sign_in="idc",
    preconditions={"kiro_cli": "signed-in"},
    operator_steps=[
        """
        The test machine needs a working microphone. Speak into it yourself, or play a recorded
        phrase on a phone held next to it.
        """,
        "Allow microphone access for the Kiro Crew app when macOS asks.",
    ],
    known_issues="#6746 #5907 #7331 #1024 #8969 #2597 #7402 #7407",
)
@agentic.machines("macos-arm64")
@agentic.budget(minutes=40)
@agentic.variant(
    "apple-engine-macos-26",
    change="""
        Use a Mac that runs macOS 26 (the operator provides one; the default test Mac may be older).
        Choose the `apple` engine in Settings → Voice and dictate a sentence. It works straight away
        with no model download, and the download progress never appears.
    """,
    known_issues="#1284",
)
@agentic.variant(
    "engines-hidden-elsewhere",
    change="""
        Open the speech-to-text engine list on an Intel Mac, then on an Ubuntu desktop. `mlx` and
        `parakeet` are not in the list on either machine, and the engines that are listed work.
    """,
    machines=["macos-x64", "ubuntu-24.04-desktop"],
    known_issues="#2597",
)
@agentic.variant(
    "intel-mac-no-system-ffmpeg",
    change="""
        On an Intel Mac that has no system FFmpeg, start dictation in the desktop app. The message
        that comes up says that a system FFmpeg is required, and it tells you how to install one. It
        does not say "unknown error".
    """,
    machines=["macos-x64"],
    known_issues="#18044",
)
@agentic.variant(
    "enable-voice-on-linux",
    change="""
        On a Linux machine with no GPU, open Settings → Voice and click Enable voice. Whisper
        installs without compiling numpy and without asking for CUDA, and the page offers a gateway
        restart right there instead of sending you to a terminal. After the restart, voice shows as
        ready.
    """,
    machines=["al2023", "ubuntu-22.04"],
    known_issues="#2071 #5531",
)
@agentic.variant(
    "remote-instance-mic",
    change="""
        Connect the desktop app on the laptop to the crew on the remote box as a remote instance,
        open a chat there, and click the mic. No "voice is disabled" banner or window appears, and
        the mic works through the gateway host: the engine and model in Settings → Voice are the
        ones set on the remote box, and the transcript comes back into the laptop's message box.
    """,
    machines=["remote-linux-ssh", "laptop-macos"],
    known_issues="#7360",
)
def test_voice_platform_engines(tester):
    """I dictate with the speech engine that fits my Mac, Linux box or remote crew

    As someone who uses Kiro Crew's desktop app on a Mac or reaches a crew on a Linux box, I want
    each machine to offer the speech engines that really work on it and to say plainly when
    something is missing, so that dictation works without my installing tools by hand.
    """
    tester.play("""
        Install the packaged macOS app from the download page and open it. Without turning anything
        on in Settings, click the mic in a chat. Read what it says before it records, accept what it
        offers, and then dictate "Open the release notes file." Watch the transcript while you talk
        and after you stop.
    """)
    tester.play("""
        Open Settings → Voice and open the speech-to-text engine list. Choose `mlx`, dictate one
        sentence, then choose `parakeet` and dictate one sentence. Then run `kirocrew doctor` in a
        terminal and read the Speech-to-Text section.
    """)
    tester.play("""
        In Settings → Voice find the folder used for the voice runtime (the workspace the speech
        tools are installed in). Choose your home folder (`~`) and save. Then choose `~/.kiro` and
        save.
    """)

    tester.check("""
        In the packaged app the mic works, final transcripts arrive, and a missing speech-to-text
        provider is reported in a message before the recording starts. The same warning does not
        repeat on every click.
    """)
    tester.check("""
        On Apple Silicon both `mlx` and `parakeet` are listed and both transcribe your sentence.
        `kirocrew doctor` has a line that checks Parakeet.
    """)
    tester.check("""
        On macOS, choosing `~` or `~/.kiro` as the voice runtime folder is refused, and the message
        names both paths. Nothing is changed by the refused save.
    """)

    tester.look_for("""
        On Linux the same two folders are accepted by design. Say what Settings tells a Linux user
        about that, if anything.
    """)
    tester.look_for("""
        Time from the first click to the first words on a Mac that has never run dictation.
    """)
    tester.look_for("""
        Whether the engine list keeps the engine you chose after the app is quit and reopened.
    """)
