"""Story teams-relay-which-kiro-account, for an AI tester. It has no gate, so it only reports. README.md says how to read it.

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
            relay as the team's Shared Crew.
        """,
        "viewer": """
            The teammate's own machine. The Kiro Crew desktop app installed, signed in to Kiro in
            the app as the teammate with company SSO (Identity Center), and the team's Crew listed
            online in the Crew switcher.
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
    known_issues="#38225",
    also={"tier": "rc", "persona": "new-user", "placement": "desktop-client"},
)
@agentic.machines("ubuntu-24.04-desktop", "laptop-linux")
@agentic.budget(minutes=25)
@agentic.variant(
    "kiro-cli-other-account",
    change="""
        Before the story the operator installs Kiro CLI on the teammate's machine and signs it in
        with a different account (AWS Builder ID), so two Kiro accounts are signed in on that
        machine: Kiro CLI's and the app's own. The sign-in place must name first, and plainly, the
        account the app's agents and Shared Crews use; the Kiro CLI account is shown only as Kiro
        CLI's, with a line saying it is not the one in use. It is never presented as the account the
        teammate is signed in to. Today's card can read "Two different accounts are signed in" with
        "Kiro Agent runs as the account you signed in with here: <account>. Kiro CLI is signed in to
        another account: <account>. Kiro Agent is not using it."
    """,
    preconditions={"kiro_cli": "signed-in"},
    also={"tier": "manual"},
)
@agentic.variant(
    "kiro-cli-only",
    change="""
        Before the story the teammate's app is signed out of Kiro, and Kiro CLI on the same machine
        is signed in as the teammate's Identity Center user. The Shared Crews list is read with the
        app's own sign-in, not Kiro CLI's. The sign-in place and the switcher must agree: either the
        app uses that account for the Shared Crews too and they are listed, or both say plainly that
        the app itself needs a Kiro sign-in to list them, with a way to sign in there. Today the
        card can say "Using your Kiro CLI sign-in" and "You don't need to sign in here." while the
        switcher says "Sign in to Kiro to see your Team Crews."; record what each shows.
    """,
    preconditions={"kiro_cli": "signed-in"},
    also={"tier": "manual"},
)
def test_teams_relay_which_kiro_account(tester):
    """I can see which Kiro account my app is signed in to, apart from the agent harness, and it is
    the one my Shared Crews use

    As a teammate whose app lists our Shared Crew through my Kiro sign-in, I want one plain place
    that says which Kiro account I am signed in to and lets me switch or sign out, whatever agent
    harness I use, so that I never wonder which account my Crews and chats run as.
    """
    tester.play("""
        As the teammate, in your own app's main window, find out from Settings which Kiro account
        you are signed in to. Note each place you looked, in order, and where you found it.
    """)
    tester.play("""
        Read what you found in full: the account it names, what it says your agents run as, any
        other account it mentions, and the controls it offers.
    """)
    tester.play("""
        Open the Crew switcher and read the line in its group of Crews shared with you that says
        which account the list was read for.
    """)
    tester.play("""
        In Settings → Agent Harness, choose another harness if one can be chosen. Look again for
        your Kiro account in Settings, and open the Crew switcher again. Then choose Kiro Agent
        again.
    """)
    tester.play("""
        Using only what the app shows, find how you would switch to another Kiro account and how you
        would sign out. Do neither.
    """)

    tester.check("""
        The Kiro account has a place of its own in Settings, found in one or two clicks, that is not
        inside a harness choice. It says who is signed in and offers Switch account and Sign out.
    """)
    tester.check("""
        That place names the account the app's agents run as, and it is the same account the
        switcher's line names for the Shared Crews list (the sign-in kind and, for Identity Center,
        the portal), so the two never disagree.
    """)
    tester.check("""
        Choosing another harness leaves the Kiro account where it was, still named, and the Shared
        Crews still listed in the switcher.
    """)
    tester.check("""
        The account is named in words a person reads (an email, or the sign-in kind and portal),
        never an internal id.
    """)

    tester.look_for("""
        Today the sign-in lives under Settings → Agent Harness → Kiro Agent → Kiro sign-in (the
        chat's signed-out notice gives that path), on a card titled "Kiro sign-in" that says "Agents
        run as this Kiro account."; the switcher's line reads "Signed in with <kind>". #38304 (open)
        moves the sign-in to a Kiro account tab of its own. Record the path the teammate took and
        how long it took.
    """)
    tester.look_for("""
        Which harnesses step 4 could choose, and whether choosing one hid the Kiro sign-in or the
        Shared Crews.
    """)
