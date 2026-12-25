"""Story teams-relay-chat-stays-readable, for an AI tester. It has no gate, so it only reports. README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic


@agentic.story(
    priority="P1",
    sign_in="idc",
    preconditions={
        "build": """
            The same 0.14.0 nightly on both machines: 0.14.0.dev20261116061021 (desktop app
            0.14.0-nightly.20261116t061021) or a later 0.14.0 nightly
        """,
        "connection": "Kiro Relay",
        "host": """
            The Shared Crew's host. Kiro Crew running, signed in to Kiro with a test identity whose
            Kiro profile can run chats, first run finished, Remote Control on and connected to the
            relay as the team's Shared Crew, Shared Crew preview on. The owner uses the dashboard in
            the host's own browser.
        """,
        "viewer": """
            The teammate's own machine. The Kiro Crew desktop app installed, signed in to Kiro in
            the app as the teammate, and the team's Crew listed online in the Crew switcher.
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
    known_issues="#38754",
    also={"tier": "rc", "persona": "new-user", "placement": "desktop-client"},
)
@agentic.machines("ubuntu-24.04-desktop", "laptop-linux")
@agentic.budget(minutes=45)
@agentic.variant(
    "rich-content",
    change="""
        At step 1 the owner's first chat instead asks "Show me a short Python example in a code
        block, a three-row table, a link to the Python docs and a line with emoji and accented
        letters (café, naïve, 🙂), then run the shell command date and tell me what it says." The
        owner approves the command. Every expectation above holds for that chat on the teammate's
        side: every part of it is drawn as it is for the owner.
    """,
)
@agentic.variant(
    "macos-viewer",
    change="""
        The teammate's machine is a Mac with the desktop app from the same nightly. Every
        expectation above holds.
    """,
    machines=["ubuntu-24.04-desktop", "laptop-macos"],
    also={"tier": "manual"},
)
def test_teams_relay_chat_stays_readable(tester):
    """The chats I open in our Shared Crew stay readable while I work in them

    As a teammate working in our team's Shared Crew from my own app, I want every chat I open to
    show its whole conversation and keep showing it while I read, switch away and come back, so that
    I can rely on the Crew for real work.
    """
    tester.play("""
        As the owner, on the host, start a chat and send "Write a 300-word note on how to brew good
        coffee at the office." Then start a second chat and send "List ten ideas for a team offsite,
        one line each." Wait for both replies.
    """)
    tester.play("""
        As the teammate, open your team's Crew and open the owner's first chat from Sessions. Scroll
        through it to the end.
    """)
    tester.play("""
        Open the second chat, then the first again, then the second again, staying about a minute on
        each, for ten minutes in all. Each time a chat opens, check that its whole conversation is
        there.
    """)
    tester.play("""
        Start a chat of your own and send "Count from 1 to 30, one number per line." Wait for the
        reply. Then leave that chat on screen, untouched, for ten minutes, and look at it every two
        minutes.
    """)
    tester.play("""
        Close the Crew and open it again from the Crew switcher. Open each of the three chats once
        more.
    """)
    tester.play("As the owner, on the host, open the same three chats.")

    tester.check("""
        Each chat opens with its whole conversation within 5 s of being chosen and keeps showing it.
        A chat's content never disappears while the chat is still listed in Sessions.
    """)
    tester.check("""
        No chat is ever replaced by a red notice that it could not be opened, and a chat that opened
        once opens every time after.
    """)
    tester.check("""
        If the host cannot read a chat's conversation, the chat says so in plain words, keeps what
        it already showed, and offers a retry that works. It never shows an empty conversation or a
        bare server error.
    """)
    tester.check("Reopening the Crew needs no new sign-in, and every chat is there, whole.")
    tester.check("""
        The owner's view of the same chats is whole and unchanged: nothing the teammate did made a
        chat unreadable for anyone.
    """)

    tester.look_for("""
        Today a chat that cannot be opened is replaced by "“<chat name>” could not be opened." (read
        in the code). Record each time it shows: which chat, the minute it showed, and whether the
        chat later opened again by itself.
    """)
    tester.look_for("""
        #38754: when the host fails to draw a chat's conversation it answers with a bare server
        error and the conversation goes blank; #38760 (open) makes that a retryable answer and logs
        why on the host. Record the clock time of each blank or failed chat, so the host's gateway
        log can be read for it.
    """)
    tester.look_for("""
        Whether a blank chat comes back after switching away, after reopening the Crew, or not at
        all.
    """)
