"""Story teams-relay-personal-crew-other-device, for an AI tester. It has no gate, so it only reports. README.md says how to read it.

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
        "connection": "Kiro Relay, as a personal Crew",
        "host": """
            The person's own desktop. Kiro Crew running and signed in to Kiro with the person's
            Identity Center user, first run finished, a chat the person started there, and Remote
            Control on, leasing with its own Kiro sign-in.
        """,
        "viewer": """
            The person's laptop. The Kiro Crew desktop app installed, signed in to Kiro as the same
            Identity Center user.
        """,
        "owner_login": """
            the person's Identity Center user, with a Kiro profile, signed in on both machines
        """,
        "teammate_login": "none; the same person is on both machines",
    },
    operator_steps=[
        """
        Before the story, on the host: install Kiro Crew, sign in with company SSO as a user with a
        Kiro profile and finish the first run. Turn Remote Control on (`kirocrew remote-control on`,
        then restart) and start one chat there ("Say hello.").
        """,
        """
        Before the story, on the laptop: install the desktop app and sign it in with company SSO as
        the same user.
        """,
    ],
    known_issues="#36274 #36251",
    also={"placement": "desktop-client"},
)
@agentic.machines("ubuntu-24.04-desktop", "laptop-linux")
@agentic.budget(minutes=40)
@agentic.variant(
    "builder-id-host",
    change="""
        The desktop is signed in to Kiro with an AWS Builder ID test account instead of the Identity
        Center user. It cannot host a personal Crew, and must say so where the owner looks for
        Remote Control, with what to do (sign in with IAM Identity Center or the organization's
        identity provider), not only "Remote Control is set to on but not connected. Restart Kiro
        Crew to connect." Today's reason, on the Tunnel tile, is "the credential
        tunnel.relay_lease_credential names could not be read: the Crew's Kiro sign-in can't host a
        personal Crew; sign in with IAM Identity Center or your organization's identity provider,
        and sign out of Builder ID or any social sign-in on this Crew". The laptop lists the Crew
        offline or not at all.
    """,
)
@agentic.variant(
    "other-account-on-laptop",
    change="""
        The laptop signs in as a different Identity Center user (a teammate's) instead of the same
        person. The desktop's Personal Crew is not listed for them at all, and nothing on the laptop
        says it exists.
    """,
)
def test_teams_relay_personal_crew_other_device(tester):
    """I open my own Crew from my other computer with my Kiro sign-in, as a Personal Crew

    As someone whose Crew runs on my desktop, I want to open it from the desktop app on my laptop
    with my own Kiro sign-in, so that I carry on in my own chats from anywhere with no tunnel, port
    or token, and I am never treated as a teammate in my own Crew.
    """
    tester.play("""
        On the desktop, open Settings → Remote Crew and read the Remote Control card, and the Home
        page's Tunnel tile.
    """)
    tester.play("""
        On the laptop, open the Crew switcher's Shared Crews group and read the row for your
        desktop's Crew.
    """)
    tester.play("Choose the row, and read the first thing its window shows.")
    tester.play("""
        In the Crew's window, open the chat you started on the desktop and send "What did I say
        first in this chat?"
    """)
    tester.play("""
        On the desktop, open the same chat in its own dashboard and start typing a message without
        sending. On the laptop, type in the same chat at the same time and send.
    """)
    tester.play("On the laptop, in the Crew's window, open Settings → Secrets and read it.")

    tester.check("""
        The desktop's card and tile say Remote Control is on and connected, with no error.
    """)
    tester.check("""
        The laptop lists the desktop's Crew once, marked Personal and online, by the name the
        desktop gives it, and it opens in the app's main window within 10 s.
    """)
    tester.check("""
        The window opens on the Crew's dashboard with the person's own chats, never on a first-run
        screen, and the chat from the desktop is there.
    """)
    tester.check("""
        The person is one person on both machines: nothing labels them a teammate, names their
        messages as someone else's, or locks one machine's message box while the other types.
    """)
    tester.check("""
        Anything the relay does not carry (secrets) says so in plain words, never a blank page or a
        raw error.
    """)

    tester.look_for("""
        A personal Crew leases with its owner's sign-in (#36274) and the viewer sends the profile
        when it opens one (#36251).
    """)
    tester.look_for("""
        What the row shows for a Personal Crew compared with a Team one, and whether the window's
        title names it.
    """)
