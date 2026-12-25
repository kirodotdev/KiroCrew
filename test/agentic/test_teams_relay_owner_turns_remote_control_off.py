"""Story teams-relay-owner-turns-remote-control-off, for an AI tester. It has no gate, so it only reports. README.md says how to read it.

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
            Kiro relay as the team's Shared Crew, Shared Crew preview on.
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
    known_issues="#38100 #38095 #38096",
    also={"tier": "rc", "persona": "admin", "placement": "desktop-client"},
)
@agentic.machines("ubuntu-24.04-desktop", "laptop-linux")
@agentic.budget(minutes=35)
@agentic.variant(
    "cli-off",
    change="""
        The owner turns Remote Control off with `kirocrew remote-control off` in a terminal on the
        host instead of the card. The command says it is off and that a running gateway stops the
        relay within a few seconds, the card shows it off at its next read without a reload, and the
        teammate's side behaves as above.
    """,
    also={"tier": "manual"},
)
@agentic.variant(
    "host-stopped",
    change="""
        Instead of turning Remote Control off, the owner stops Kiro Crew on the host (`kirocrew
        stop`) and starts it again after five minutes. The teammate's window shows one calm state
        that says the Crew is unavailable or reconnecting, never stacks of red errors, and, once the
        host's Tunnel tile says Connected, opens the Crew again with one try-again or by itself,
        with no new sign-in. On the host, while the gateway is stopped, the owner's own browser tab
        shows one calm offline state, not an error on every panel (#38100).
    """,
    also={"tier": "manual"},
)
def test_teams_relay_owner_turns_remote_control_off(tester):
    """The owner turns Remote Control off while a teammate is in our Shared Crew, then back on

    As the owner of our team's Crew, I want to stop sharing it from the host in one click and know
    my teammates are cut off, and as the teammate I want to be told calmly that the Crew is
    unavailable and get back in once it returns, so that neither of us has to guess what happened.
    """
    tester.play("""
        As the teammate, open your team's Crew from the switcher's Shared Crews group, start a chat
        and send "Say hello and tell me the name of the machine you are running on." Keep the window
        open.
    """)
    tester.play("""
        As the owner, on the host, open Settings → Remote Crew and read the Remote Control card.
        Before pressing anything, read what it says turning off will do. Then press Turn off.
    """)
    tester.play("""
        As the owner, read the card again, and open the Home page and read its Tunnel tile.
    """)
    tester.play("""
        As the teammate, watch the Crew's window for up to five minutes without touching it, and
        note each thing it shows. Then open the switcher in the app's main window and read the
        Crew's row.
    """)
    tester.play("As the teammate, use whatever the Crew's window offers to try again, once.")
    tester.play("""
        As the owner, turn Remote Control back on the way the card says, and wait until the Home
        page's Tunnel tile says Connected.
    """)
    tester.play("""
        As the teammate, use what the window offers to try again, or open the Crew from its row, and
        open the chat from step 1.
    """)

    tester.check("""
        Before the owner presses Turn off, the card says it disconnects other devices within a few
        seconds. Turning off needs no restart, and afterwards the card says Remote Control is off,
        that it stays off, and exactly how to turn it back on.
    """)
    tester.check("""
        Within a minute of Turn off, the teammate's window replaces the Crew with one calm state
        that names the Crew and says it is unavailable, with a way to check again and a way to close
        the window. It does not fill the page with red per-panel errors or say the relay refused the
        connection.
    """)
    tester.check("""
        Within about a minute, the teammate's row in the switcher shows the Crew offline, and
        choosing it does nothing or says it is offline.
    """)
    tester.check("""
        Trying again while Remote Control is off leaves the same calm state, with no error that
        blames the teammate.
    """)
    tester.check("""
        Once the host is connected again, trying again opens the Crew in the same window with no new
        sign-in, and the chat from step 1 is there with its reply.
    """)

    tester.look_for("""
        Today's card copy: "Turning it off disconnects your other devices within a few seconds."
        before, and "Remote Control is off. It stays off until you turn it back on. To turn it on
        again, run `kirocrew remote-control on` in a terminal on the machine running Kiro Crew, then
        restart Kiro Crew." after; the dashboard cannot turn it on by design.
    """)
    tester.look_for("""
        Today the window's notice reads "<Crew> is currently unavailable" with Check again and Close
        window; #38100 records the red "Relay refused the connection — retrying" and per-panel "The
        Crew is not connected to the relay." errors that can come first. Record which the teammate
        saw and for how long.
    """)
    tester.look_for("""
        #38095: the row can stay offline for up to a minute after the host reconnects (open PR
        #38096). Record the seconds from Connected on the host to online on the teammate's row.
    """)
    tester.look_for("Seconds from Turn off to the teammate's first sign that the Crew is gone.")
