"""Story teams-relay-teammate-sees-apps, for an AI tester. It has no gate, so it only reports. README.md says how to read it.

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
            relay as the team's Shared Crew, Shared Crew preview on, with no app turned on yet (a
            new install's built-in apps start off). The owner uses the dashboard in the host's own
            browser.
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
    known_issues="#38188 #38209",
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
        and opens its link in a browser. The app list must match the owner's. App pages over the SSM
        listener were left out of #38209, so an app that cannot open over this connection must say
        so in plain words, with no blank page and no raw error; record which apps open and which do
        not.
    """,
    machines=["ubuntu-24.04-desktop-ssm", "laptop-linux-teammate-aws"],
    also={"placement": "remote-ssm", "tier": "manual"},
)
@agentic.variant(
    "owner-adds-one-later",
    change="""
        After step 3, with the teammate's Crew still open, the owner turns on one more built-in app
        on the host. It shows in the teammate's sidebar and on Apps within a minute, without a
        reload, and opens.
    """,
)
def test_teams_relay_teammate_sees_apps(tester):
    """In our Shared Crew I see and use every app the Crew has installed, as its owner does

    As a teammate working in our team's Shared Crew, I want to see every app the Crew has installed
    and use it as the owner does, so that the Crew's tools are the team's tools, not only its
    owner's.
    """
    tester.play("""
        As the owner, on the host, open Apps from the rail and, in its Library, turn on the built-in
        Files app and one more built-in app of your choice. Note every app now listed on Apps and in
        the sidebar.
    """)
    tester.play("""
        As the teammate, open your team's Crew. Note every app in its sidebar, then open Apps from
        the rail and note every app it lists.
    """)
    tester.play("""
        As the teammate, open Files. Open the home folder it shows and open one text file in it.
        Read what the app shows.
    """)
    tester.play("As the owner, on the host, open Files and the same folder and file.")
    tester.play("""
        As the teammate, open the second app the owner turned on and do one ordinary thing it
        offers. Read what it shows.
    """)

    tester.check("""
        The teammate sees every app the owner sees, in the sidebar and on Apps, in the same order
        and by the same names: not only Task Runner.
    """)
    tester.check("""
        An app the teammate opens loads and works as it does for the owner: Files shows the teammate
        the same folder and file, with the same contents, as it shows the owner.
    """)
    tester.check("""
        No app page or list is blank, and none says that apps aren't available to teammates or that
        only the owner can use them.
    """)
    tester.check("""
        The teammate is never offered a control in an app that then fails with an owner-only
        refusal.
    """)

    tester.look_for("""
        Before #38209 the relay refused a teammate the whole app surface and an SSM invite guest got
        an empty app list, while Task Runner still showed (#38188): any app missing for the teammate
        is a regression of that fix.
    """)
    tester.look_for("""
        Task Runner is a page of the Crew itself, not an installed app, so it shows with no app
        turned on. Record which apps the owner and the teammate saw, by name, and any that showed
        for one side only.
    """)
    tester.look_for("""
        Whether an app's own notifications and live updates reach the teammate's window.
    """)
