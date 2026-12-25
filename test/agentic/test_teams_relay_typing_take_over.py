"""Story teams-relay-typing-take-over, for an AI tester. It has no gate, so it only reports. README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic


@agentic.story(
    priority="P1",
    sign_in="idc",
    preconditions={
        "build": """
            0.14.0 nightly on both machines: 0.14.0.dev20261116061021 (desktop app
            0.14.0-nightly.20261116t061021) or a later 0.14.0 nightly
        """,
        "connection": "Kiro Relay",
        "host": """
            The shared Crew's host. Kiro Crew running, signed in to Kiro with a test identity whose
            Kiro profile can run chats, first run finished, Remote Control on and connected to the
            Kiro relay as the team's Shared Crew, Shared Crew preview on. The owner uses the
            dashboard in the host's own browser.
        """,
        "viewer": """
            The teammate's own machine. The Kiro Crew desktop app installed, signed in to Kiro as
            the teammate, and the team's Shared Crew listed online under Shared Crews.
        """,
        "owner_login": "the owner's Identity Center user",
        "teammate_login": "the teammate's Identity Center user, a member of the Shared Crew",
    },
    operator_steps=[
        """
        Before the story: a Shared Crew with two members, its owner and the teammate, set up as
        https://kiro.dev/docs/crew/shared-crews/ says, with its host online and its first run
        finished.
        """,
        """
        Before the story, on the host: turn on Shared Crew in Settings → Developer → Feature
        previews if it is listed there, and restart Kiro Crew.
        """,
        """
        Before the story, on the teammate's machine: install the desktop app and sign it in with
        company SSO as the teammate.
        """,
    ],
    also={"persona": "new-user", "placement": "desktop-client"},
)
@agentic.machines("ubuntu-24.04-desktop", "laptop-linux")
@agentic.budget(minutes=30)
@agentic.variant(
    "preview-off",
    change="""
        Before the story the owner leaves the Shared Crew preview off on the host. The teammate
        still reaches the Crew. Record what each side shows: today the box still locks while the
        other types but offers no Take over, and the transcript names no sender. Expected: each
        person can still tell whose message is whose, or the owner's dashboard says that the Shared
        Crew preview shows who wrote what and where to turn it on; neither side is ever stuck locked
        with no way to type.
    """,
)
@agentic.variant(
    "in-a-bot-chat",
    change="""
        Steps 1 to 6 happen in a Bot's chat instead of a session: the owner makes a Bot named
        Planner before the story, and the teammate opens its chat from the Bots page. The same
        expectations hold. Today a Bot's chat has no typing lock or Take over, so both can type and
        send over each other (#35147); record what each side shows.
    """,
    known_issues="#35147",
)
def test_teams_relay_typing_take_over(tester):
    """The owner takes over typing from a teammate in a shared chat, and nobody's draft is lost

    As a teammate typing in a chat on our team's Crew, and as the owner who needs to step in, I want
    to see who is typing, take over when I must, and keep my own unsent words, so that two people in
    one chat never talk over each other or lose a draft.
    """
    tester.play("""
        As the teammate, open your team's Crew, start a chat, send "Let's plan the team offsite.
        List three things to decide." and wait for the reply.
    """)
    tester.play("""
        As the owner, on the host, open the same chat from the sessions list and read who started it
        and who wrote what.
    """)
    tester.play("""
        As the teammate, start typing a long reply, "First, the dates: I suggest the second week
        of", and stop without sending. Leave it there.
    """)
    tester.play("""
        As the owner, read your message box and everything around it. Press Take over, type "Hold
        on, the budget comes first." and send it.
    """)
    tester.play("""
        As the teammate, read your message box while the owner takes over and types, and after the
        owner sends. Then finish your draft and send it.
    """)
    tester.play("""
        Both of you, type "Agreed." and press Send at the same moment (count down over a call, or
        the operator calls it). Read what each side shows.
    """)

    tester.check("""
        The owner sees the chat as started by the teammate, each message named for the person who
        wrote it, the teammate's messages drawn apart from the owner's own. The teammate sees the
        owner's messages named too, by a name they would recognize.
    """)
    tester.check("""
        While the teammate types, the owner's box is read-only and says the teammate is typing, with
        Take over and a line that says the teammate's draft stays with them.
    """)
    tester.check("""
        Take over unlocks the owner's box within 2 s. The teammate's box locks and says the owner
        took over typing, and the teammate's unsent words stay in their box, untouched, the whole
        time.
    """)
    tester.check("""
        Within about 10 s of the owner sending, the teammate's box unlocks in place with their draft
        as they left it, and it sends normally.
    """)
    tester.check("""
        When both send at once, exactly one message goes. The other person is told in plain words
        that the other sent first and that their message was not sent, keeps their draft, and is
        offered to send it after the other's message. No message is sent twice and none is lost
        silently.
    """)

    tester.look_for("""
        Today's copy: "<name> is typing…", Take over, "Take over to type. <name>'s draft stays with
        them.", "<name> took over typing", and for the race "<name> sent first. Yours wasn't sent;
        the draft is kept." with "Send after <name>'s message" and Dismiss.
    """)
    tester.look_for("""
        How each side is named: a relay teammate by the name the relay sends, else their email; the
        owner's own messages by this host machine's name. Record both, and whether a cloud host's
        machine name reads like a person.
    """)
    tester.look_for("""
        The idle seconds before a lock lifts with no send (10 by default, People → Advanced → Typing
        lock idle).
    """)
