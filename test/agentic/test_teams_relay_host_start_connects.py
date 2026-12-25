"""Story teams-relay-host-start-connects, for an AI tester. It has no gate, so it only reports. README.md says how to read it.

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
            The shared Crew's host. Kiro Crew installed, signed in to Kiro with a test identity
            whose Kiro profile can run chats, first run finished, the team's Shared Crew's lease
            settings made and Remote Control turned on, and the gateway stopped.
        """,
        "viewer": """
            The teammate's own machine. The Kiro Crew desktop app installed, signed in to Kiro as
            the teammate, and the team's Shared Crew listed (offline) under Shared Crews.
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
        Then stop the host's gateway (`kirocrew stop`) and leave it stopped for at least five
        minutes.
        """,
        """
        Before the story, on the teammate's machine: install the desktop app and sign it in with
        company SSO as the teammate.
        """,
    ],
    known_issues="#38095 #38096",
    also={"persona": "admin", "placement": "desktop-client"},
)
@agentic.machines("ubuntu-24.04-desktop", "laptop-linux")
@agentic.budget(minutes=40)
@agentic.variant(
    "lease-token-type-missing",
    change="""
        Before the story the operator leaves tunnel.relay_lease_token_type empty on the host. The
        host must say, within a minute of starting, that the lease service refused the Crew's key
        and that the token type setting must say it is a crew API key, in words the owner acts on,
        on the Remote Control card as well as the Tunnel tile. Recover by setting it as the message
        says; record whether a restart is needed. Today the tile reads "the lease service refused
        the Crew's credential (HTTP 401): check that tunnel.relay_lease_credential's credential is
        current and that tunnel.relay_lease_token_type matches its kind (a Shared Crew on a crew API
        key needs API_KEY, a token from an outside identity provider needs EXTERNAL_IDP, and a Kiro
        sign-in leaves it empty), then restart Remote Control", while the card says only to restart.
    """,
)
@agentic.variant(
    "secret-name-wrong",
    change="""
        Before the story the operator sets tunnel.relay_lease_credential to secret://<a name one
        letter off from the saved secret's>. The host must say that no saved secret has that name
        and point at Settings → Secrets, and once the owner saves the key under the name the setting
        gives, it must connect within a minute with no restart, since the key is read again on each
        retry. Today's reason is "the credential tunnel.relay_lease_credential names could not be
        read: the secrets vault holds no secret by that name".
    """,
)
@agentic.variant(
    "lease-service-blip",
    change="""
        Once the teammate's window is open, the operator blocks the host's outbound connections to
        the address in tunnel.relay_lease_url for four minutes, then lifts the block. The teammate's
        window either keeps working or shows the calm reconnecting view, never a red error, and the
        host's tile says it is retrying the lease service, not that its key was refused. After the
        block is lifted, both sides recover by themselves within about a minute, with no restart and
        no new sign-in. Record how long the window kept working while the lease service was out of
        reach.
    """,
)
@agentic.variant(
    "follow-the-help-page",
    change="""
        Before the story none of the Shared Crew's hosting settings is made on the host, Remote
        Control is off and the gateway is running. The operator hands the owner the Crew's API key,
        as their admin would. At step 2, instead of starting the gateway, the owner opens the
        product's help page on remote Crews (remote-crew.md, its part "Hosting this Crew on the
        relay") and does exactly what it says, in its order, typing each command as printed and
        saving the key where and how it says; then steps 3 to 5. Every step works as written on this
        host: nothing the page leaves out (a restart, a value, where a name comes from) is needed to
        connect, and where a restart is needed the page says so at that step. Within three minutes
        of the page's last step the host says it is connected and the teammate's row is online.
        Today the page gives `kirocrew remote-control on` and `kirocrew restart` first, then saving
        the key under Settings → Secrets and two `kirocrew config set` commands with no restart
        after them, while both of those settings take effect at a restart (read in this build).
        Record every command, what it printed, and anything you had to do that the page did not say.
        Never write the key in the report.
    """,
)
def test_teams_relay_host_start_connects(tester):
    """I start our Shared Crew's host and can tell when teammates can reach it

    As the owner of our team's Crew, I want the host to say while it is connecting that it is
    connecting, and to say plainly when it cannot connect and why, so that I do not restart a host
    that is fine or wait on one that will never come up.
    """
    tester.play("""
        As the teammate, open the Crew switcher and read the team's Shared Crew's row. Keep the
        app's main window open.
    """)
    tester.play("""
        As the owner, on the host, start Kiro Crew the way it was installed (`kirocrew gateway` in a
        terminal), open the dashboard, and note the time.
    """)
    tester.play("""
        As the owner, every 30 seconds for up to four minutes, read the Home page's Tunnel tile and
        the Remote Control card in Settings → Remote Crew, and note each state and message.
    """)
    tester.play("""
        As the teammate, over the same four minutes, open the switcher every 30 seconds and read the
        row.
    """)
    tester.play('As soon as the row is online, choose it and send "Say hello." in a new chat.')

    tester.check("""
        While the host is connecting, the Tunnel tile and the Remote Control card say it is
        connecting, not that something failed and not that a restart is needed, and say roughly how
        long it usually takes.
    """)
    tester.check("""
        Within 15 s of the host's relay connection coming up, both the tile and the card say it is
        connected, and the teammate's row shows online within 15 s more, with no reload on either
        side.
    """)
    tester.check("""
        The whole wait, from start to a teammate's first reply, is under three minutes, and anything
        over 120 s is reported.
    """)
    tester.check("""
        Nothing on either side shows a red error or a raw service reason for a host that is only
        connecting.
    """)

    tester.look_for("""
        Today the card reads "Remote Control is set to on but not connected. Restart Kiro Crew to
        connect." until the relay connects, and the Tunnel tile can read Reconnecting… with the
        lease service's reason under it (for example that it "has not issued a host token yet").
    """)
    tester.look_for("""
        What the teammate's row shows while the host connects (offline, then reconnecting, then
        online), with the seconds for each; #38095 keeps it offline for up to a minute after the
        host connects (open PR #38096).
    """)
    tester.look_for("""
        Whether any page on the host says that teammates can reach the Crew now, or only that Remote
        Control is on.
    """)
