"""Story channels-other-chat-apps, for an AI tester. It has no gate, so it only reports. README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic

from .presets import linux_and_mac


@agentic.story(
    priority="P1",
    sign_in="builder_id",
    operator_steps=[
        "Use the test accounts or tenants for each chat app; scan QR codes with the test phone.",
    ],
    known_issues="""
        #163 #572 #627 #711 #1460 #1493 #5114 #5470 #5511 #7389 #18492 #20080 #21845 #24748 #25549
        #27102 #31283
    """,
    also={"persona": "admin"},
)
@linux_and_mac
@agentic.budget(minutes=50)
@agentic.variant(
    "imessage-on-mac",
    change="""
        On a Mac signed in to the iMessage test account, connect iMessage and message it, including
        a self-chat. Messages round-trip through imsg with one reply per message.
    """,
    machines=["macos-arm64"],
    known_issues="#4908 #5247",
)
def test_channels_other_chat_apps(tester):
    """Connect Teams, Webex, WhatsApp, Feishu, WeCom, Weixin and iMessage

    As someone whose team uses a chat app other than Slack, Discord or Telegram, I want to connect
    it from Settings, have only allowed people reach the agent, and get clear messages when
    something is missing, so that any of the supported apps works as well as Slack.
    """
    tester.play("Enable Feishu in Settings → Messaging Channels without credentials, and restart.")
    tester.play("""
        Enable WhatsApp, Feishu and Teams on a gateway that lacks their optional packages.
    """)
    tester.play("""
        Link WhatsApp by QR, then ask for something that needs an approval and answer by text.
    """)
    tester.play("""
        In a WhatsApp group clear the cooldown field and click away; set a per-group allowed_wa_ids
        list.
    """)
    tester.play("""
        In Teams 1:1 send /help; post an unsigned activity to the Teams webhook URL with curl.
    """)
    tester.play("Message the Webex bot from an allowed email, then from one not allowed.")
    tester.play("Open Settings → WeChat (Weixin), scan the QR; then kill the login poll.")
    tester.play("Post in a Feishu group without mentioning the bot.")
    tester.play("""
        Link Feishu as owner; trigger a cron result, a send_message owner DM and a subagent
        completion.
    """)
    tester.play("In Feishu send /stop while a reply runs; then /help.")

    tester.check("Boot shows a warning naming the missing Feishu credentials.")
    tester.check("A plain restart badge is shown, never a bare pip line.")
    tester.check("WhatsApp shows a typed approve/deny prompt, and the reply approves.")
    tester.check("""
        The old cooldown value is kept; the group list replaces the global list for that group.
    """)
    tester.check("/help is handled; the unsigned activity is rejected with 401 and audited.")
    tester.check("Only the allowed sender is answered.")
    tester.check("The QR renders and the scan connects; when the poll dies a red badge shows.")
    tester.check("The unmentioned group message is ignored.")
    tester.check("Each arrives as a new Feishu message to the allow-listed user.")
    tester.check("The reply stops; help text is shown and not sent to the model.")

    tester.look_for("""
        Any setup step that needs a terminal when the Settings page claims it does not.
    """)
