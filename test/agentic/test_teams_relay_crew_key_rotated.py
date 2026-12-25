"""Story teams-relay-crew-key-rotated, for an AI tester. It has no gate, so it only reports. README.md says how to read it.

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
            Kiro relay as the team's Shared Crew with the key saved under Settings → Secrets, Shared
            Crew preview on.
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
        https://kiro.dev/docs/crew/shared-crews/ says, with one Crew API key, its host online and
        its first run finished.
        """,
        """
        Before the story, on the host: turn on Shared Crew in Settings → Developer → Feature
        previews if it is listed there, and restart Kiro Crew.
        """,
        """
        Before the story, on the teammate's machine: install the desktop app and sign it in with
        company SSO as the teammate.
        """,
        """
        When step 2 says, as the admin, create a second Crew API key in the Kiro console and hand it
        to the owner over a private channel. When step 5 says, delete the old key. Never paste a key
        into the story, a chat, a screenshot or the report.
        """,
    ],
    also={"persona": "admin", "placement": "desktop-client"},
)
@agentic.machines("ubuntu-24.04-desktop", "laptop-linux")
@agentic.budget(minutes=40)
@agentic.variant(
    "key-deleted-not-replaced",
    change="""
        The operator deletes the key the host is using and the owner does not replace it. Within
        about five minutes the host must say that the team's Shared Crew's key was refused, so
        teammates cannot reach this Crew, and that a current key must be saved in Settings →
        Secrets, on the Remote Control card as well as the Tunnel tile, never only "Restart Kiro
        Crew to connect." The teammate's window shows the calm "currently unavailable" state and the
        row goes offline, with nothing that blames the teammate. Then the operator makes a new key,
        the owner saves it as the host says, and the host connects again; record whether that needed
        a restart and whether the message said so. Today the tile can read "the lease service
        refused the Crew's credential (HTTP 401): check that tunnel.relay_lease_credential's
        credential is current and that tunnel.relay_lease_token_type matches its kind (...), then
        restart Remote Control"; record whether any page says how to restart Remote Control.
    """,
)
def test_teams_relay_crew_key_rotated(tester):
    """Our admin rotates the team's Shared Crew's API key and I swap it on the host without cutting
    anyone off

    As the owner of our team's Crew host, when our admin rotates the Crew's API key, I want to put
    the new key in place on the running host and have the old one removed with no restart and no
    teammate cut off, and when a key the host still uses is removed, I want the host to say exactly
    that and how to fix it.
    """
    tester.play("""
        As the teammate, open your team's Crew, start a chat and send "Say hello." Keep the window
        open for the whole story.
    """)
    tester.play("Ask the operator, as your admin, to rotate the Crew's API key.")
    tester.play("""
        As the owner, on the host, open Settings → Secrets, find the secret the Crew's key is saved
        in, and replace its value with the new key. Keep the same name. Do not restart anything.
    """)
    tester.play("""
        As the owner, watch the Home page's Tunnel tile for five minutes. As the teammate, send
        "Still there?" once a minute.
    """)
    tester.play("""
        Ask the operator to delete the old key. As the owner, watch the Tunnel tile and the Remote
        Control card in Settings → Remote Crew for another five minutes; as the teammate, keep
        sending once a minute.
    """)

    tester.check("""
        Replacing the saved key's value takes effect without a restart: the host stays connected, or
        reconnects by itself within a minute, and the Tunnel tile never shows an error for a key the
        owner has just put in place.
    """)
    tester.check("""
        Deleting the old key changes nothing for anyone: the host stays connected on the new key,
        and the teammate's window keeps answering with no reconnecting view, notice or new sign-in.
    """)
    tester.check("""
        No key value shows in the dashboard, the Tunnel tile, the host's log or the teammate's
        window at any point.
    """)

    tester.look_for("""
        Whether the host shows anything after the rotation and before the owner saved the new key
        (the old key may stay valid until it is deleted).
    """)
    tester.look_for("""
        Whether Settings → Secrets says where the secret is used (the lease setting), so the owner
        can find which secret to replace.
    """)
    tester.look_for("""
        Seconds from saving the new value to the next lease renewal using it, if the host shows it.
    """)
