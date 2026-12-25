"""Story teams-relay-one-mac-two-folders, for an AI tester. It has no gate, so it only reports. README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic


@agentic.story(
    priority="P1",
    sign_in="idc",
    preconditions={
        "machine": "clean",
        "build": """
            0.14.0 nightly for both: the one-line install pinned to 0.14.0.dev20261116061021 and the
            desktop app 0.14.0-nightly.20261116t061021, or a later 0.14.0 nightly
        """,
        "connection": "Kiro Relay",
        "host": """
            A gateway in the folder $HOME/crew-host on port 6880, signed in to Kiro for its chats,
            hosting the team's Shared Crew with the Crew's API key.
        """,
        "viewer": """
            The desktop app's gateway in the folder $HOME/crew-viewer on port 6881, signed in as the
            teammate.
        """,
        "owner_login": "a Kiro user whose profile can run chats, for the host's chats",
        "teammate_login": "the teammate's Identity Center user, a member of the Shared Crew",
    },
    operator_steps=[
        """
        Before the story: a Shared Crew with the teammate as a member. Give the user its Crew API
        key over a private channel, and the lease address that the console shows.
        """,
        "Approve the host's sign-in and the desktop app's sign-in.",
    ],
    also={"placement": "desktop-client"},
)
@agentic.machines("macos-arm64")
@agentic.budget(minutes=60)
@agentic.variant(
    "same-folder-twice",
    change="""
        After step 3, start a second gateway from a new terminal with KIROCREW_HOME set to
        $HOME/crew-host again and KIROCREW_PORT 6881, as if you forgot which folder the viewer gets.
        It must refuse to start and say that another gateway already uses that folder, which one,
        and to stop it or choose another folder, and the first gateway and its Shared Crew must keep
        working. Today's refusal includes "another gateway already owns" and "set KIROCREW_HOME to
        an isolated directory"; record its whole text.
    """,
)
@agentic.variant(
    "same-key-second-folder",
    change="""
        After the team's Shared Crew opens, start a third gateway in $HOME/crew-host-2 on port 6882
        with the same Crew API key and lease settings, as if the user set up a second host by
        mistake. The second host must say that another machine or folder already hosts this Crew and
        that it is waiting, in plain words, not only the service's reason; the first host keeps
        serving the teammate's window with no interruption. Today the second host's tile can read
        "the lease service asked the Crew to wait (IdentityInUseException)"; record it, and what
        happens once the first host is stopped.
    """,
)
def test_teams_relay_one_mac_two_folders(tester):
    """I host our Shared Crew and open it as a teammate on one Mac, in two data folders

    As someone trying a Shared Crew before my team does, I want to run its host and a teammate's
    desktop app side by side on my one Mac, each in its own data folder and port, so that I can see
    both sides work without a second machine and without one side's settings or sign-in leaking into
    the other.
    """
    tester.play("""
        Read the install guide's part on choosing a data folder and port. In a terminal, set
        KIROCREW_HOME to $HOME/crew-host and KIROCREW_PORT to 6880 the way it says, run the one-line
        install pinned to the nightly, and start the gateway in that terminal.
    """)
    tester.play("""
        Open the host's dashboard, sign in to Kiro with the identity your Kiro subscription is on,
        finish the first run, and send "Say hello." in a chat.
    """)
    tester.play("""
        For the host: save the Crew's API key under Settings → Secrets; in a second terminal with
        the same two variables, set tunnel.relay_lease_url, tunnel.relay_lease_credential
        (secret://<the secret's name>) and tunnel.relay_lease_token_type (API_KEY) with `kirocrew
        config set`, run `kirocrew remote-control on` and `kirocrew restart`. Wait until the Home
        page's Tunnel tile says Connected.
    """)
    tester.play("""
        Install the desktop app from the same nightly. Start it from a third terminal with
        KIROCREW_HOME set to $HOME/crew-viewer and KIROCREW_PORT to 6881.
    """)
    tester.play("""
        In the desktop app, sign in with company SSO. Open the Crew switcher's Shared Crews group
        and open your team's Crew.
    """)
    tester.play("""
        In the Crew's window, send "Say hello and tell me the name of the machine you are running
        on." Then, in the host's dashboard, send "Say hello again." in a new chat.
    """)
    tester.play("""
        Quit the desktop app and stop the host's gateway. Start both again the way you did, and
        check each is still signed in and the Crew opens again.
    """)

    tester.check("""
        The two gateways run side by side with no lock or port refusal, and each `kirocrew` command
        reaches the folder and port its terminal names, saying which folder it changed or read.
    """)
    tester.check("""
        the team's Shared Crew opens in the app's main window, below its top bar, within 10 s of
        choosing it, and its reply comes from the host's gateway on this Mac.
    """)
    tester.check("""
        The host's own chats keep working before and after the desktop app signs in: nothing the
        viewer's folder holds changes the host's sign-in, its settings or its chats.
    """)
    tester.check("""
        Both stay signed in across the restart, and the Crew reopens with no new sign-in.
    """)
    tester.check("""
        Nothing from first install to the Crew's first reply shows a traceback or a red ❌ for
        something optional.
    """)

    tester.look_for("""
        Anything the two folders share under ~/.kiro; the install guide's "Folders beside the data
        home" lists ~/.kiro/crew-auth-staging, ~/.kiro/mates, ~/.kiro/agents and ~/.kiro/settings as
        kept there whatever KIROCREW_HOME is. Record whether either side's sign-in or agents changed
        when the other started.
    """)
    tester.look_for("""
        Whether any doc says how to give the desktop app its own data folder and port, and whether
        the app shows which folder and port it runs on.
    """)
    tester.look_for("""
        Seconds from `kirocrew restart` on the host to the Tunnel tile saying Connected.
    """)
