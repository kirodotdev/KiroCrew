"""Story teams-relay-empty-list-wrong-portal, for an AI tester. It has no gate, so it only reports. README.md says how to read it.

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
            The shared Crew's host. Kiro Crew running and signed in, first run finished, Remote
            Control on and connected to the Kiro relay as the team's Shared Crew.
        """,
        "viewer": """
            The teammate's own machine. The Kiro Crew desktop app installed, not signed in to Kiro.
        """,
        "owner_login": "the owner's Identity Center user",
        "teammate_login": """
            the teammate's Identity Center user, a member of the Shared Crew, and the same
            teammate's user on a second Identity Center portal that is not a member
        """,
    },
    operator_steps=[
        """
        Before the story: a Shared Crew with two members, its owner and the teammate, set up as
        https://kiro.dev/docs/crew/shared-crews/ says, with its host online and its first run
        finished.
        """,
        "Before the story, on the teammate's machine: install the desktop app. Do not sign it in.",
        """
        Give the teammate a second user on another Identity Center portal that is not a member of
        the Shared Crew, and tell them both portals and their Regions, as an admin would.
        """,
        "Approve each sign-in code with the user of the portal the step names.",
    ],
    known_issues="#33787",
    also={"placement": "desktop-client"},
)
@agentic.machines("ubuntu-24.04-desktop", "laptop-linux")
@agentic.budget(minutes=30)
@agentic.variant(
    "builder-id-instead",
    change="""
        The teammate signs in with AWS Builder ID instead of company SSO. The list, empty or holding
        only a Personal Crew, must say it was read for a Builder ID sign-in, and Switch account to
        the right Identity Center portal must recover in place as above.
    """,
    sign_in="builder_id",
)
def test_teams_relay_empty_list_wrong_portal(tester):
    """Our Shared Crew is missing because I signed in through the wrong Identity Center portal

    As a teammate who has users on more than one Identity Center portal, I want the Shared Crews
    list to say which account it was read for, so that when I signed in through the wrong portal I
    can tell that apart from having no Crews, and switch account in place.
    """
    tester.play("""
        Open the desktop app and sign in with company SSO through the other portal, the one you use
        for other work, not the one your admin named for the team's Shared Crew. Approve the code.
    """)
    tester.play("""
        Open the Crew switcher in the top header and look for your team's Crew. Then open Settings →
        Remote Crew and read the Shared Crews card.
    """)
    tester.play("""
        From what the screens say, find out which account the list was read for and how to change
        it.
    """)
    tester.play("""
        Switch account to the portal your admin gave you for the team's Shared Crew, and approve the
        code. Do not restart the app.
    """)
    tester.play("Open the switcher again and open your team's Crew.")

    tester.check("""
        Wherever the app lists Shared Crews or Shared Crews, it says which account it read the list
        for (the sign-in type and, for Identity Center, the portal), so an empty list under the
        wrong account can be told apart from having no Crews (#33787).
    """)
    tester.check("""
        An empty list says what to check next: the account and portal, a way to switch account in
        place, and that an admin gives access to a Shared Crew.
    """)
    tester.check("""
        After Switch account, the team's Crew shows within a minute with no app restart and no
        settings file edit, and it opens.
    """)
    tester.check("Any Crew window opened under the first account closes when the account changes.")

    tester.look_for("""
        Today the switcher's Shared Crews group shows only once the account has at least one Shared
        Crew or a sign-in or load problem to show, so an empty list shows no group at all, and
        Settings → Remote Crew says "You don't have any Shared Crews to open yet."
    """)
    tester.look_for("Seconds from Switch account to the list changing.")
    tester.look_for("What the other portal's sign-in does to the teammate's Local chats.")
