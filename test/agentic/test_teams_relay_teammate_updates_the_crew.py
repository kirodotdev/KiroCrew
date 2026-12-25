"""Story teams-relay-teammate-updates-the-crew, for an AI tester. It has no gate, so it only reports. README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic


@agentic.story(
    priority="P2",
    sign_in="idc",
    preconditions={
        "build": """
            The viewer on the newest 0.14.0 nightly. The host on an older 0.14.0 nightly that still
            carries #38209 (built on 2026-11-18 or later), so that the host's Settings → About says
            an update is available.
        """,
        "connection": "Kiro Relay",
        "host": """
            The Shared Crew's host. Kiro Crew running, signed in to Kiro with a test identity whose
            Kiro profile can run chats, first run finished, Remote Control on and connected to the
            relay as the team's Shared Crew, Shared Crew preview on, an update offered and nothing
            armed. The owner uses the dashboard in the host's own browser.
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
        https://kiro.dev/docs/crew/shared-crews/ says, with its host online on an older version than
        the teammate's app (see build) and its first run finished.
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
    known_issues="#38209",
    also={"persona": "new-user", "placement": "desktop-client"},
)
@agentic.machines("ubuntu-24.04-desktop", "laptop-linux")
@agentic.budget(minutes=35)
@agentic.variant(
    "ssm-invite",
    change="""
        The teammate reaches the Crew over an AWS SSM Shared Crew invite on port 5477 instead of the
        relay, opened in a browser as in teams-ssm-invite-join. The same expectations hold, and
        after the restart the teammate's page comes back by itself, or after one reload, with no new
        invite.
    """,
    machines=["ubuntu-24.04-desktop-ssm", "laptop-linux-teammate-aws"],
    also={"placement": "remote-ssm"},
)
def test_teams_relay_teammate_updates_the_crew(tester):
    """As a teammate in our Shared Crew I can take the update it offers, as its owner can

    As a teammate working in our team's Shared Crew, I want to take the update the Crew offers me
    the way its owner would, or be told plainly how it gets updated, so that I am not offered a
    button that then fails.
    """
    tester.play("""
        As the owner, on the host, open Settings → About and read what it says about updates. Do not
        act on it.
    """)
    tester.play("""
        As the teammate, open your team's Crew. In it, look for anything that says an update is
        available (the top bar, or Settings → About). Open it and read every choice it offers.
    """)
    tester.play("""
        Choose "Update when I restart", or the choice that would update the Crew if that one is not
        offered. Read what it says.
    """)
    tester.play("""
        As the owner, on the host, reload Settings → About and read what it says about the update
        now.
    """)
    tester.play("""
        As the owner, on the host, restart Kiro Crew (`kirocrew restart`). As the teammate, watch
        the Crew until it is back, then open its Settings → About.
    """)

    tester.check("""
        The teammate sees the same update notice and the same choices in the Crew that the owner
        sees on the host.
    """)
    tester.check("""
        The teammate's choice works as the owner's would: the update is set for the next restart,
        the Crew says so in plain words, and the owner's About shows it set, naming the version.
        Nothing says "owner authorization required" or shows a red notice after the choice.
    """)
    tester.check("""
        If this install cannot be updated from the dashboard at all, the teammate is told so before
        choosing, in the same plain words the owner gets, with how it is updated instead, and is
        never offered a choice that then fails.
    """)
    tester.check("""
        After the restart the host runs the new version, the teammate's Crew reconnects by itself
        within a minute with no new sign-in and no lost chat, and its About shows the new version.
    """)

    tester.look_for("""
        Today's copy: "Update available", "Update when I restart", "Restart to update", and once set
        "The update is set. It installs the next time you restart Kiro Crew; nothing restarts now.";
        an owner-only refusal reads "owner authorization required" (all read in the code). Record
        which the teammate saw, and where.
    """)
    tester.look_for("""
        #38209 lets a Shared Crew teammate act as the owner everywhere but the Terminal, updates
        among the rest. A refusal here is a finding against that fix.
    """)
    tester.look_for("Whether the host's About says who set the update.")
