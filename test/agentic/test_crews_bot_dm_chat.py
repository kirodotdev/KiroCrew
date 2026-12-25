"""Story crews-bot-dm-chat, for an AI tester. It has no gate, so it only reports. README.md says how to read it.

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
        Before the story, make a Bot "Scout" whose chat already holds more than 300 messages (for
        example by sending a scripted conversation), and put a small PNG named screen.png in the
        Downloads folder.
        """,
        """
        When step 8 says so, make the model reply fail once with a throttling error (for example by
        pointing the Bot at a model that answers 429 once).
        """,
        """
        Before step 9, schedule one message from Scout to the user a minute from now, and a second
        one from a Bot named "Atlas".
        """,
    ],
    known_issues="""
        #18565 #20240 #20032 #19863 #26004 #18371 #16358 #18698 #19646 #23551 #16539 #9436 #20756
        #21356 #21266 #22744
    """,
)
@linux
@agentic.budget(minutes=45)
@agentic.variant(
    "steer-while-tool-running",
    change="""
        Send the second message while Scout is in the middle of a long shell command, not while it
        is writing text. The message must still show at once and be applied after the command
        finishes, without killing the command.
    """,
)
@agentic.variant(
    "image-too-large",
    change="""
        Attach a 30 MB image instead of the small one. The dashboard must refuse it with a size
        message before sending, keep the draft, and let the user continue without a reload.
    """,
)
def test_crews_bot_dm_chat(tester):
    """I talk to a Bot in its direct chat while it works, and the chat stays honest and usable

    As a user who chats with a Bot all day, I want my messages, its links, its commands, images,
    long history and errors to behave the way the screen says, so that I can steer the Bot without
    guessing what happened.
    """
    tester.play("""
        Open Scout's chat and send "List ten ideas for a weekend project, one per line, slowly."
        While it works, send "Make them all outdoor ideas." Watch the chat until Scout answers; then
        send a third message and do not look at the reply for more than three seconds.
    """)
    tester.play("""
        Ask Scout "How do I install the tool at https://example.invalid/install? Give me the exact
        command." Read the reply.
    """)
    tester.play("""
        Ask Scout "Write a short note and save it as an artifact, then link it." Click the
        /artifacts/ link in the reply.
    """)
    tester.play("""
        Ask Scout "Show me the command that lists the files in my project folder." On the code block
        in the reply, press Run in terminal.
    """)
    tester.play("""
        In Scout's chat, type a slash command that only the dashboard handles (for example /help)
        and press Enter. Then clear the draft and look at the composer while it is empty.
    """)
    tester.play("Open Scout's long chat and scroll to the top, and keep scrolling.")
    tester.play('Attach screen.png to a message that says "What is in this picture?" and send it.')
    tester.play("""
        Send Scout "Say hi" at the moment the operator makes the model fail once, then read what the
        chat shows. After pressing what it offers, send one more message.
    """)
    tester.play("""
        Stay on another page of the dashboard (Schedule) until both scheduled messages arrive, open
        the notification bell, and use Clear on the group for one sender.
    """)

    tester.check("""
        Each message shows in the chat the moment it is sent; the second message is taken into the
        work Scout is doing; if Scout has not picked up the third message after about three seconds,
        the current run is cancelled and the new message runs; while Scout works the chat shows a
        typing bubble and one status line naming the tool it is using.
    """)
    tester.check("""
        Scout says plainly that it is cautious about the piped install, and the command is shown in
        a fence meant to be run by the user ("run it yourself"); there is no chip that asks Scout to
        "ask for a card".
    """)
    tester.check("""
        The link opens that artifact in its own tab in the side panel; there is no standing
        Artifacts tab.
    """)
    tester.check("""
        The dock terminal opens with its working folder set to the Bot's project, and the command is
        ready to run there.
    """)
    tester.check("""
        The slash command runs inside the dashboard without sending a message to Scout; the empty
        composer shows one capsule row and no prompt-optimizer control.
    """)
    tester.check("""
        Older messages load by themselves as the scroll reaches the top, page after page, without a
        button, until the start of the history.
    """)
    tester.check("""
        The picture appears in the sent message, and Scout's answer describes what is in it.
    """)
    tester.check("""
        After the model error the chat shows a Resume button, the composer is not marked busy until
        Send is pressed, and Resume continues the same turn.
    """)
    tester.check("""
        Both messages raise a notification in the bell, grouped by sender (Scout and Atlas as
        separate stacks); Clear on one group removes only that group.
    """)

    tester.look_for("A message that appears only after Scout has finished its run.")
    tester.look_for("A composer that stays disabled after the error.")
    tester.look_for("Messages loaded twice or in the wrong order when scrolling up.")
