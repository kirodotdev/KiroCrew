"""Story voice-read-aloud-and-auto-speak, for an AI tester. It has no gate, so it only reports. README.md says how to read it.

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
        The test machine needs a speaker or headphones that someone can listen to. On a cloud
        desktop, make sure audio is routed to the remote desktop client, or play the output back
        from a loopback recording.
        """,
        """
        On the Ubuntu machine, make sure `espeak-ng` is not installed before step 1, and install it
        when the story says so (`sudo apt install espeak-ng`).
        """,
    ],
    known_issues="#8957 #3415 #3602 #17810 #21177 #4430 #23496 #27551",
    also={"persona": "new-user"},
)
@agentic.machines("macos-arm64", "windows-11", "ubuntu-24.04-desktop")
@agentic.budget(minutes=40)
@agentic.variant(
    "configured-piper-provider-retired",
    change="""
        Edit the Kiro Crew config so that `voice_reply.provider` is "piper", restart the gateway,
        and open Settings → Voice. Read aloud works using the `system` voice, the gateway log has
        one warning about the retired provider, and Piper is not offered anywhere in Settings.
    """,
    known_issues="#23189",
)
@agentic.variant(
    "no-sandbox-host-refusal",
    change="""
        Use a Linux machine that runs as root with no OS sandbox available (the operator provides
        one, for example a container-like desktop with user namespaces off). Click Read aloud. A
        visible message states why speech was refused, and does not leave the reading bar spinning.
    """,
    machines=["ubuntu-24.04-desktop"],
    known_issues="#9274",
)
@agentic.variant(
    "remote-gateway-read-aloud",
    change="""
        Connect the desktop app on the laptop to a headless remote crew and click Read aloud on a
        reply. The sound comes out of the laptop speakers, not the remote box, and the reading bar
        shows on the laptop.
    """,
    machines=["remote-linux-ssh", "laptop-macos"],
    known_issues="#22765",
)
@agentic.variant(
    "bot-reply-read-aloud",
    change="""
        Open a Bot's chat from the Bots page, turn on auto-speak, and send the bot a message. Its
        reply is spoken. Then click Read aloud from the reply's More menu, and while it speaks,
        leave the thread by opening another page. The speech stops as soon as you leave the thread.
    """,
    known_issues="#30039",
)
def test_voice_read_aloud_and_auto_speak(tester):
    """I let my crew read its replies to me and stop it when I want

    As someone who works with my hands busy, I want my crew to read its replies out loud with the
    voice my computer already has, and to stop the moment I say stop, so that I can listen instead
    of reading.
    """
    tester.play("""
        On a machine where text-to-speech has never been set up, open Settings → Voice, turn on
        auto-speak, and leave the provider on its default. Ask the crew "Say hello in two short
        sentences." and listen. On Ubuntu, read what the page says when `espeak-ng` is missing,
        install the package it names, and ask again.
    """)
    tester.play("""
        Ask a question that needs several steps, for example "List the files in my project folder,
        tell me how many there are, then summarise what the biggest one is for." so the reply has
        more than one block of text with a tool call between them. Listen to the whole reply and
        wait 30 seconds after it ends.
    """)
    tester.play("""
        Ask "Reply with exactly this text: Meet me at 10:30, then run snake_case_word from
        ~/projects/demo." and click Read aloud on the reply.
    """)
    tester.play("""
        Click Read aloud on a long reply. While it speaks, click "Stop reading" in the reading bar.
        Read aloud again, and this time stop it from the "Stop reading" item in the reply's More
        menu.
    """)
    tester.play("""
        Send a request that takes the crew a minute to answer (for example "Count the lines of every
        file in my project folder and explain the result."). While it works, click Read aloud on an
        older reply and press Esc while that reply is being spoken.
    """)

    tester.check("""
        With the default provider the operating system's own voice speaks (`say` on macOS,
        System.Speech on Windows, `espeak-ng` on Linux). On Ubuntu without `espeak-ng` the page says
        text-to-speech is unavailable and names the package to install, and after installing it the
        reply is spoken.
    """)
    tester.check("""
        A multi-part reply is spoken once, each part to its end with nothing cut off, and nothing is
        read again after the turn finishes.
    """)
    tester.check("""
        The text that is spoken keeps "10:30", `snake_case_word` and `~/projects/demo` as written.
        The time is not split into two numbers, and the underscores and the tilde are not dropped or
        read as a different word.
    """)
    tester.check("""
        Stop reading from the bar and from the More menu both stop the audio at once and the reading
        bar goes away.
    """)
    tester.check("""
        Esc during speech stops the speech, and the turn that is still working is not cancelled and
        finishes its reply.
    """)

    tester.look_for("Delay between the end of a reply and the start of the speech.")
    tester.look_for("""
        Whether the voice list in Settings shows only voices that are installed on this machine.
    """)
    tester.look_for("Whether the reading bar stays after the reply is deleted from the page.")
