"""Story teams-relay-window-over-time, for an AI tester. It has no gate, so it only reports. README.md says how to read it.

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
        "Approve the teammate's sign-in code again when step 5 asks for it.",
    ],
    known_issues="#34111 #34119 #34267 #38754",
    also={"persona": "new-user", "placement": "desktop-client"},
)
@agentic.machines("ubuntu-24.04-desktop", "laptop-linux")
@agentic.budget(minutes=50)
@agentic.variant(
    "cli-sign-out",
    change="""
        At step 4 the teammate signs out with `kirocrew kas logout` in a terminal on their own
        machine instead of the dashboard. The Crew's window closes at its next token renewal, within
        about four minutes, by design, and the switcher then says to sign in to Kiro to see your
        Shared Crews ("Sign in to Kiro to see your Team Crews." today). Record the seconds, and
        whether the window let the teammate send anything in between.
    """,
)
@agentic.variant(
    "long-history",
    change="""
        Before the story the owner runs a chat on the host with at least 60 turns, one of them
        reading a file of a few megabytes into the chat. At step 1 the teammate opens that chat
        instead. It loads within 10 s, scrolls to its first message with every turn there, and a new
        message in it gets a reply as usual; nothing is cut off or shown twice.
    """,
)
@agentic.variant(
    "sign-in-expires-mid-work",
    change="""
        Instead of the teammate signing out at step 4, their Kiro sign-in on their own machine
        lapses while the Crew's window is open: before step 3, the operator makes the renewal of
        that sign-in fail (refused by the issuer), and the teammate keeps the window open and sends
        "Still there?" every five minutes until either window says the sign-in ended. The teammate's
        main window and the Crew's window each say it in one short line that names the cause and
        what to do, in words like "Sign-in expired. Sign in again to resume sessions and agent
        work.", with one Sign in action that opens the sign-in in place: no stack of notices,
        nothing about tokens or renewals, no red error on every panel, and no window that closes
        with no word. A task the teammate started before the lapse keeps running on the host, on the
        host's own sign-in, and after the teammate signs in again (step 5) the Crew opens with one
        choice of its row and the chat has that task's whole reply. Today the dashboard's notice
        reads "Kiro sign-in expired" with "Agents cannot run until you sign in again. The stored
        sign-in expired and cannot be renewed." and Open sign-in settings, and the help page says
        every relay Crew window closes at the next renewal once the sign-in has ended (both read in
        this build); record what each window showed, its words and the seconds.
    """,
    known_issues="#29756",
)
def test_teams_relay_window_over_time(tester):
    """I keep our Shared Crew's window open through a long task and a break, and it just keeps
    working

    As a teammate who keeps our team's Crew open all afternoon, I want a long task to finish in
    front of me, the window to work again the moment I come back to it, and every Crew window to
    close when I sign out, so that I never reopen a Crew that was fine or leave one open that should
    have closed.
    """
    tester.play("""
        As the teammate, open your team's Crew, start a chat and send "Run a shell command that
        waits six minutes (for example sleep 360), then tell me it finished and the time." Approve
        the command when asked.
    """)
    tester.play("""
        Watch the Crew's window without touching it until the reply arrives, at least seven minutes,
        and note everything the top bar and the chat show.
    """)
    tester.play("""
        Minimize the Crew's window for twelve minutes. Restore it, note how long it takes to be
        usable, and send "Are you still there?"
    """)
    tester.play("""
        In the app's main window (not the Crew's), open Settings → Kiro sign-in and choose Sign out.
        Watch the Crew's window.
    """)
    tester.play("""
        Sign in again with company SSO, open the Crew from the switcher, and open the chat from step
        1.
    """)

    tester.check("""
        The long task's reply arrives in place without a reload. Across the relay's routine token
        turnovers (about every five minutes) the window shows nothing at all: no reconnecting view,
        no "Relay session ended — reopen this Crew", no "Relay refused the connection — retrying".
    """)
    tester.check("""
        After twelve minutes minimized, the window is usable within 10 s of being restored, with no
        reopen, no reload and no new sign-in, and the next reply arrives within 60 s.
    """)
    tester.check("""
        Sign out closes every Crew window within 2 s, and nothing of the Crew stays on screen.
    """)
    tester.check("""
        After signing in again, the Crew opens with one choice of its row, and the chat from step 1
        has its whole reply.
    """)
    tester.check("""
        The chat from step 1 keeps showing its whole conversation for as long as it is open, before
        and after the break and after signing in again: it never goes blank, is never replaced by a
        notice that it could not be opened, and never shows a bare server error.
    """)

    tester.look_for("""
        The desktop app renews the Crew's access token before it runs out and pauses renewal while a
        window is hidden after one renewal; the relay closes an open connection about 30 seconds
        after the token it opened with runs out, and the page reconnects with the newest token.
        Record any moment the window showed a state change.
    """)
    tester.look_for("""
        #34111 is fixed in this build by #34119 (quiet reconnect on a token turnover) and Sign out
        closing windows at once by #34267: an offline flash on a turnover, or a window that outlives
        Sign out, is a regression.
    """)
    tester.look_for("""
        Whether the long command was stopped by any time limit on the host, and what the chat said.
    """)
