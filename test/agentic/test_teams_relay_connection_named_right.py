"""Story teams-relay-connection-named-right, for an AI tester. It has no gate, so it only reports. README.md says how to read it.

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
        "connection": "Kiro Relay; no SSM invite exists on the host",
        "host": """
            The Shared Crew's host. Kiro Crew running, signed in to Kiro with a test identity whose
            Kiro profile can run chats, first run finished, Remote Control on and connected to the
            relay as the team's Shared Crew, Shared Crew preview on, "Let teammates join over AWS
            SSM" off. The owner uses the dashboard in the host's own browser.
        """,
        "viewer": """
            The teammate's own machine. The Kiro Crew desktop app installed, signed in to Kiro in
            the app as the teammate, and the team's Crew listed online in the Crew switcher. No AWS
            CLI profile for the host.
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
    also={"tier": "rc", "persona": "new-user", "placement": "desktop-client"},
)
@agentic.machines("ubuntu-24.04-desktop", "laptop-linux")
@agentic.budget(minutes=30)
@agentic.variant(
    "ssm-listener-on",
    change="""
        The host is also an SSM managed node. Before step 1 the owner, on the host, turns on "Let
        teammates join over AWS SSM" in Settings → People → Advanced and restarts as it says; no
        invite is made. The relay teammate's steps are the same, and every expectation above holds:
        with the SSM listener on, a relay teammate is still described and treated as a relay
        teammate.
    """,
    machines=["ubuntu-24.04-desktop-ssm", "laptop-linux"],
    also={"tier": "manual"},
)
def test_teams_relay_connection_named_right(tester):
    """When I open our Shared Crew over the Kiro relay, nothing says or acts as if I came in over
    AWS SSM

    As a teammate who opens our team's Shared Crew from my desktop app over the Kiro relay, I want
    the Crew and its owner to see me as a relay teammate, so that I get what a relay teammate gets
    and nobody is told I came in through an AWS SSM invite I never had.
    """
    tester.play("""
        As the teammate, open your team's Crew from the Crew switcher. Look at its top bar, its
        sidebar and its Settings → People for anything that says how you are connected to it.
    """)
    tester.play("In the Crew, open the Bots page and read what it lists.")
    tester.play("""
        In the Crew, start a chat and send "How am I connected to this Crew right now: through the
        Kiro relay, an AWS SSM invite, Tailscale, or on this machine? Tell me what you looked at to
        decide." Read the reply.
    """)
    tester.play("""
        As the owner, on the host, open Settings → People. Read the teammate's row (their name, how
        it says they came in, and every control beside it) and the list of invites.
    """)
    tester.play("""
        As the owner, on the host, open the teammate's chat from Sessions and read how it names its
        author.
    """)

    tester.check("""
        Wherever either side names how the teammate reaches the Crew, it says the Kiro relay. No
        screen says AWS SSM, Session Manager, port 5477 or an SSM invite about this teammate or this
        connection.
    """)
    tester.check("""
        The teammate gets what a relay teammate gets: the Bots page lists the Crew's Bots with no
        error, and nothing offers them steps that belong to an SSM connection (forwarding a port,
        running an AWS command).
    """)
    tester.check("""
        On the owner's People the teammate is listed once, by their own name, as someone who came in
        through the relay, with no SSM invite controls on their row; the invites list holds no
        invite for them.
    """)
    tester.check("The teammate's chat names them as its author by the same name People uses.")

    tester.look_for("""
        Record every place that names the connection, with its words and which side it was on, and
        anything that changed because of it (a control offered, hidden or refused).
    """)
    tester.look_for("""
        The agent's answer at step 3 and what it says it read (a log line, a setting). An answer
        that calls the teammate an SSM guest or names an SSM invite is a finding when what it read
        is the Crew's own record of the connection; record the record it named, never an id from it.
    """)
    tester.look_for("""
        Today a failed Bots list reads "Could not load your bots." (read in the code); before #38209
        an SSM invite guest saw it and a relay teammate did not, so that text on a relay teammate's
        Bots page points at this mix-up.
    """)
