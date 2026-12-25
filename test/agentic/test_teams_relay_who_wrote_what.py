"""Story teams-relay-who-wrote-what, for an AI tester. It has no gate, so it only reports. README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic


@agentic.story(
    priority="P1",
    sign_in="idc",
    preconditions={
        "build": """
            The same 0.14.0 nightly on both machines, one built on 2026-11-18 or later (it carries
            #38209)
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
            the app as the teammate, and the team's Crew listed online in the Crew switcher. The
            teammate has not opened the Crew yet in this run.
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
    known_issues="#38458 #38227",
    also={"tier": "rc", "persona": "new-user", "placement": "desktop-client"},
)
@agentic.machines("ubuntu-24.04-desktop", "laptop-linux")
@agentic.budget(minutes=30)
@agentic.variant(
    "ssm-invite",
    change="""
        The teammate reaches the Crew over an AWS SSM Shared Crew invite on port 5477 instead of the
        relay: before step 2 the owner turns on "Let teammates join over AWS SSM" and makes an
        invite in Settings → People as in teams-ssm-invite-join, and the teammate runs its command
        and opens its link in a browser. Every step and expectation is the same, and each message is
        on the same side and named the same way as for a relay teammate.
    """,
    machines=["ubuntu-24.04-desktop-ssm", "laptop-linux-teammate-aws"],
    also={"placement": "remote-ssm", "tier": "manual"},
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
def test_teams_relay_who_wrote_what(tester):
    """In a Shared Crew chat I can tell at a glance which messages are mine, a teammate's or the
    agent's

    As a teammate reading a chat that the owner, the agent and I have all written in, I want only my
    own messages on my side, everyone else's named, and the Sessions filter to show each person's
    whole name, so that I always know who said what and whose sessions I am looking at.
    """
    tester.play("""
        As the owner, on the host, start a new chat and send "We're planning a team lunch. Suggest
        three kinds of food that suit a group of six." Wait for the reply.
    """)
    tester.play("""
        As the teammate, open your team's Crew from the Crew switcher and open the owner's chat from
        Sessions. Read its first message: who it says wrote it, which side of the chat it is on, and
        how it is drawn. Read the agent's reply the same way.
    """)
    tester.play("""
        As the teammate, in that chat, send "I vote for the second one. Write a short invite for
        it." Wait for the reply.
    """)
    tester.play("""
        As the owner, on the host, in the same chat, send "Make it Friday at noon." Wait for the
        reply.
    """)
    tester.play("""
        As the teammate, read the whole chat from the top. For every message note who it says wrote
        it, which side it is on, and whether it is drawn as yours, another person's or the agent's.
    """)
    tester.play("As the owner, on the host, read the whole chat the same way.")
    tester.play("""
        As the teammate, start a new chat of your own and send "Say hello." Wait for the reply.
    """)
    tester.play("""
        As the teammate, open the filter at the top of Sessions (it starts at "All sessions"). Read
        every entry in the open menu, and hover the longest one. Choose the owner's entry, then
        "Created by me", then "All sessions", and read the list each time.
    """)
    tester.play("""
        As the owner, on the host, do the same with the filter at the top of your Sessions, choosing
        the teammate's entry.
    """)

    tester.check("""
        In every view only the reader's own messages are on the right. The agent's replies and the
        other person's messages are on the left, and another person's message is still drawn as a
        person's (a bubble, set apart from the reader's own) with their name at the start of each
        run of their messages.
    """)
    tester.check("""
        The chat's first message, written by the owner before the teammate had opened the Crew,
        names the owner on the teammate's side. No message from another person is ever drawn as a
        plain, unnamed bubble that reads as the reader's own; likewise the teammate's first message
        names the teammate on the owner's side.
    """)
    tester.check("""
        Each person is named the same way everywhere they appear in the chat, by a name the reader
        would recognise, and nobody but the owner is ever shown as the Crew's owner.
    """)
    tester.check("""
        The filter's open menu lists All sessions, Created by me, each other person and
        Unattributed, each on one line. A name too long for the menu ends with an ellipsis and shows
        in full on hover; no entry wraps onto two lines or is cut off with no sign.
    """)
    tester.check("""
        Choosing a person shows only the sessions that person created, Created by me only the
        reader's, and All sessions every one again, on both sides.
    """)

    tester.look_for("""
        Today's design (#35163): another person's message is an outlined bubble with their name once
        per run, drawn on the right beside the reader's own; the reader's own is a filled bubble
        with no name. Record the side of every message, on each side.
    """)
    tester.look_for("""
        How each side names the other: the owner by the host machine's name today, the teammate by
        the name the relay passes, else their email. Never paste a real machine name or email into
        the report: say which kind it was and how many characters it had.
    """)
    tester.look_for("""
        The filter's labels read "All sessions", "Created by me" and "Unattributed" today, and the
        control's name is "Show sessions created by". #38227 (fixed) made long names end with an
        ellipsis and show in full on hover: a name that wraps or is cut with no sign is a regression
        of that fix.
    """)
    tester.look_for("""
        Whether the first message's name is missing only when its writer wrote it before anyone else
        had joined the Crew.
    """)
