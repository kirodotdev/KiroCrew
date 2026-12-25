"""Story channels-files-and-media, for an AI tester. It has no gate, so it only reports. README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic

from .presets import linux


@agentic.story(
    priority="P1",
    sign_in="builder_id",
    operator_steps=[
        """
        Sign in to the test Slack workspace with its test member accounts (an owner and a second,
        non-owner member) when the story needs Slack's own pages.
        """,
        "Use the Telegram test bot and two Telegram test accounts on a phone or Telegram Desktop.",
        "Use the Discord test server, its test bot and two Discord test accounts.",
    ],
    known_issues="""
        #2201 #3754 #4310 #4832 #6044 #6500 #7605 #9136 #9348 #11220 #21565 #21814 #24792
    """,
)
@linux
@agentic.budget(minutes=45)
@agentic.variant(
    "feishu-attachments",
    change="""
        Open Settings → Messaging Channels → Feishu (the panel must exist), connect the Feishu test
        bot, and send it a photo, a PDF and a voice note. The agent must receive each one, with no
        "text only" reply.
    """,
    known_issues="#6169 #31103",
)
@agentic.variant(
    "wecom-group-media",
    change="""
        In a WeCom test group send @Kiro /new, then a PDF and an image, then a file over 20 MB. /new
        runs, the native media is decrypted for the agent, and the oversize file is refused.
    """,
    known_issues="#3787 #9604 #13505",
)
@agentic.variant(
    "weixin-screenshot-and-relogin",
    change="""
        Send a screenshot to the Weixin test bot: the agent receives it and each reply arrives once.
        Log the bot out, log in again by QR: messages flow again.
    """,
    known_issues="#2444 #5982 #22283",
)
@agentic.variant(
    "whatsapp-voice-reply",
    change="""
        Turn on whatsapp.auto_reply_to_voice and send the WhatsApp test number a voice note. The
        answer comes as text, then as a push-to-talk voice note; when the speech service is blocked,
        the text alone arrives.
    """,
    known_issues="#31108",
)
def test_channels_files_and_media(tester):
    """Send files, images, voice and forwarded messages through chat apps both ways

    As someone who talks to the agent from Slack, Telegram, Discord and other chat apps, I want the
    files, images, voice notes and forwarded messages I send to reach the agent, and the files it
    makes to arrive natively, so that chat apps are as capable as the dashboard.
    """
    tester.play("""
        In Slack, forward a message to the bot, send a Block Kit message, and forward an image-only
        message.
    """)
    tester.play("Send the Slack bot a video under 50 MB and a voice memo over the size cap.")
    tester.play("""
        Ask the agent in Slack and in Discord to reply with an image from its scratch folder as
        ![x](<scratch>/img.png), once with a > in the path; then in Slack with a path from /tmp.
    """)
    tester.play("In Telegram send a photo, a voice note and a PDF.")
    tester.play("""
        In a Telegram-linked session ask the agent to file_send a file; in Discord ask it to
        file_send report.pdf.
    """)
    tester.play("In Discord ask the agent for an image; then upload a file yourself.")
    tester.play("""
        In a channel-linked session, file_send a file whose native delivery the channel skips (for
        example over its size limit).
    """)

    tester.check("""
        The agent sees the real text of each forward in a fence with the provenance redacted, and
        the image-only forward works.
    """)
    tester.check("""
        The video reaches the agent as a file path; the over-cap memo gets a refusal note.
    """)
    tester.check("""
        Scratch images upload natively in Slack and Discord, the path with > arrives, and the /tmp
        path leaves no broken !<…> link.
    """)
    tester.check("The agent sees the image, a transcript of the voice note, and the document.")
    tester.check("The files arrive; the Discord one is named report.pdf.")
    tester.check("The agent's image is attached; user uploads are denied by default.")
    tester.check("The reply names the native delivery that was skipped.")

    tester.look_for("Any file that arrives renamed, empty, or as a raw local path.")
