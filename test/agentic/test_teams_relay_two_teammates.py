"""Story teams-relay-two-teammates, for an AI tester. It has no gate, so it only reports. README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic


@agentic.story(
    priority="P1",
    sign_in="idc",
    preconditions={
        "build": """
            0.14.0 nightly on all three machines: 0.14.0.dev20261116061021 (desktop app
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
            Two teammates' machines, a Linux laptop (teammate A) and a Mac (teammate B), each with
            the desktop app, signed in to Kiro as that teammate, and the team's Shared Crew listed
            online under Shared Crews.
        """,
        "owner_login": "the owner's Identity Center user",
        "teammate_login": "two teammates' Identity Center users, each a member of the Shared Crew",
    },
    operator_steps=[
        """
        Before the story: a Shared Crew with an owner and two teammates, set up as
        https://kiro.dev/docs/crew/shared-crews/ says, with its host online and its first run
        finished.
        """,
        """
        Before the story, on the host: turn on Shared Crew in Settings → Developer → Feature
        previews if it is listed there, and restart Kiro Crew.
        """,
        """
        Before the story, on the machine of each teammate: install the desktop app and sign it in
        with company SSO as that teammate.
        """,
    ],
    also={"persona": "new-user", "placement": "desktop-client"},
)
@agentic.machines("ubuntu-24.04-desktop", "laptop-linux", "laptop-macos")
@agentic.budget(minutes=45)
@agentic.variant(
    "host-restarted",
    change="""
        After step 4 the owner restarts Kiro Crew on the host and, before any teammate reconnects,
        opens A's chat and the sessions list. The names on past messages and sessions must stay as
        they were. Today the list of people seen is kept in memory, so bylines and filters can
        vanish until a teammate connects again; record what the owner sees, and how long after a
        teammate reconnects they come back.
    """,
)
@agentic.variant(
    "handle-domain-set",
    change="""
        Before the story the owner sets tunnel.relay_handle_email_domains to the teammates' email
        domain and restarts. Where a teammate is named by email, both sides now show only the part
        before the @, and nothing else changes.
    """,
)
@agentic.variant(
    "fair-admission",
    change="""
        Before the story the owner turns on Fair admission in Settings → People → Advanced and sets
        Concurrent tasks per person to 1, restarting if it asks. At step 3 teammate A sends a second
        long task in another chat while the first runs. A's second task waits with a plain "Queued"
        line that says it waits on A's own limit, with a Cancel that works; teammate B's task is not
        held by A's. Stop pressed on a waiting task ends it (#36433).
    """,
    known_issues="#36433",
)
def test_teams_relay_two_teammates(tester):
    """Two teammates work in our Shared Crew at once, and the owner sees who is doing what

    As one of two teammates working in our team's Crew at the same time, I want to see who else is
    here, follow each other's chats and run my own work beside theirs, and as the owner I want to
    see who has used the Crew and what each person started, so that a shared Crew feels shared, not
    crowded.
    """
    tester.play("""
        As teammate A, open your team's Crew, start a chat and send "Draft a three-line welcome note
        for a new hire." As teammate B, open the Crew and find A's chat in the sessions list. Read
        how it is labelled, and open it.
    """)
    tester.play("""
        In that chat, both teammates look at who else is shown as here. Teammate A starts typing a
        reply without sending; teammate B reads their own message box. Then A sends.
    """)
    tester.play("""
        At the same moment, each teammate starts a new chat of their own and sends "Write a short
        poem about the sea, then count from 1 to 50." Watch both run.
    """)
    tester.play("""
        As the owner, on the host, open Settings → People and read each row. In the sessions list,
        show only the sessions created by teammate A, then by teammate B, then all.
    """)
    tester.play("As teammate B, open Settings → People in the Crew's window and read it.")

    tester.check("""
        A's chat shows in B's list as created by A, by a name B recognizes, and opens with each
        message named for its writer.
    """)
    tester.check("""
        Each teammate sees the other as here in the open chat, and while A types, B's box is
        read-only and says A is typing, then unlocks within about 10 s of A sending, with B's own
        draft untouched.
    """)
    tester.check("""
        Both teammates' new chats run at the same time; neither waits for the other to finish, and
        each reply arrives within 60 s of its start.
    """)
    tester.check("""
        The owner's People lists both teammates and the owner, each once, by name, with what they
        are doing now or when they were last seen. The sessions filter shows each teammate's chats
        and only theirs.
    """)
    tester.check("""
        A teammate's People shows the people of this Crew without owner-only controls, or says it is
        the owner's page; it never shows an error.
    """)
    tester.check("""
        Nobody is ever shown as the Crew's owner but the owner, and nobody's chat or draft is lost.
    """)
    tester.check("""
        On every People list, the owner's and each teammate's, the person at the host machine is
        shown as the Host, and each row says how that person is connected: on the host machine
        itself, or through the Kiro relay. No teammate is shown as the Host, and no row leaves the
        connection out.
    """)
    tester.check("""
        Any mark on a session row about people (initials, a count, a line about who is here) says in
        words, beside it or on hover, who it stands for and whether they are in the chat now or
        wrote in it earlier. Nothing on a row reads as if a shared session were private to one
        person or closed to the reader.
    """)

    tester.look_for("""
        How each person is named, on each side: the relay passes a name, else an email, else "Kiro
        user" and the last characters of an id; the owner shows as the host machine's name.
    """)
    tester.look_for("""
        Whether People shows a Tailscale share card or Invite… on a Crew whose teammates came in
        through the Kiro relay, and whether it says their access is managed by the admin.
    """)
    tester.look_for('The initials chips on session rows and in the chat, and what "+N" counts.')
