"""Story sessions-restart-restore, for an AI tester. It has no gate, so it only reports. README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic

from .presets import linux_mac_and_windows


@agentic.story(
    priority="P0",
    sign_in="builder_id",
    operator_steps=[
        "Do the hard power-off yourself on a disposable machine and boot it again.",
        """
        For the account switch, sign in with a second test identity that has Kiro access, and sign
        back in afterwards.
        """,
    ],
    known_issues="""
        #885 #2052 #15735 #18262 #207 #262 #5404 #16042 #12168 #8071 #8982 #11677 #20020 #23325
        #17896 #12757 #17268 #18358
    """,
)
@linux_mac_and_windows
@agentic.budget(minutes=60)
@agentic.variant(
    "windows-three-tabs",
    change="""
        Run the first step on Windows with the desktop app, closing and reopening the app instead of
        reloading a tab. The same three tabs and the colour should come back.
    """,
    machines=["windows-11"],
)
@agentic.variant(
    "service-install",
    change="""
        The gateway runs as a service. Restart the service from a terminal while a reply streams,
        then reopen the dashboard. The chat should resume and the next reply should not be empty.
    """,
    machines=["ubuntu-24.04-desktop"],
)
def test_sessions_restart_restore(tester):
    """Restart the gateway or the computer and find my chats as I left them

    As someone who restarts the gateway, updates or loses power with a dozen chats open, I want
    every tab, queued message and unread dot restored, so that a restart never costs me my place.
    """
    tester.play("""
        Open three chat tabs, each with a short exchange, and give one of them a colour. Restart the
        gateway from Settings or with `kirocrew restart`, then reload the dashboard.
    """)
    tester.play("""
        Set that colour on a brand-new empty tab (send nothing), restart the gateway again and
        reload.
    """)
    tester.play("""
        Open 30 or more tabs (use New repeatedly, one short message each). Restart the gateway and
        reload. Open the Older sessions list and look for your tabs.
    """)
    tester.play("""
        With tabs still open, power the machine off hard (pull the power or use the VM's power-off,
        no clean shutdown). Boot it, start Kiro Crew and open the dashboard.
    """)
    tester.play("""
        Ask for a long reply ("Write a 500 word story"). While it is streaming, restart the gateway.
        Reopen the dashboard and open that session, then send "Continue".
    """)
    tester.play("""
        Start a long turn. While it runs, type a note into the box and send it as a note for the
        running turn. Restart the gateway before the turn ends and look at the session again.
    """)
    tester.play("""
        Start another long turn and queue a second prompt behind it. Restart the gateway and open
        the session.
    """)
    tester.play("""
        Leave two chats unread (let the agent answer while you look at another chat). Restart the
        gateway and watch the sidebar while the dashboard reconnects.
    """)
    tester.play("""
        Chat 250 or more short messages in one session (a script or a pasted loop is fine), restart
        the gateway twice, then open that very long session from the sidebar and scroll up.
    """)
    tester.play("""
        Pick a different model and a different effort level in a chat, close it, then reopen it from
        History and read the model and effort pickers.
    """)
    tester.play("""
        Leave a chat idle for longer than the idle timeout in Settings (set the timeout to a short
        value first). Send "What did we talk about?" and compare the context meter before and after.
    """)
    tester.play("""
        Sign out of the dashboard, sign in with a different account (see the operator step), and
        open an old chat from the sidebar. Send "Hello".
    """)
    tester.play("""
        Ask the agent to start a worker session through a conductor and restart the gateway before
        the worker answers its first turn. Look at the sidebar after the reconnect.
    """)

    tester.check("""
        The same three tabs are open, they sit in the sidebar and not under Older sessions, and the
        tab colour is unchanged.
    """)
    tester.check("The colour of the empty tab is still set after the restart.")
    tester.check("""
        All 30 or more tabs are still open in the sidebar after the restart and none of them has
        moved to Older sessions.
    """)
    tester.check("The same tabs reopen after the power loss.")
    tester.check("""
        The interrupted chat resumes, shows a continue option, and the next reply is not empty.
    """)
    tester.check("The note is delivered at the start of the next turn.")
    tester.check("The queued prompt comes back as a queue card and is not lost.")
    tester.check("""
        The unread dots stay on the two chats during the reconnect, while the slot list is still
        partial.
    """)
    tester.check("""
        The whole history is there, the session opens quickly, and older messages load as you scroll
        up.
    """)
    tester.check("The model and effort are unchanged after the reopen from History.")
    tester.check("""
        The chat resumes with its full context, and the token count does not jump by about 45K after
        the idle gap.
    """)
    tester.check("""
        The old chat starts a new native session with the new account and answers without an error.
    """)
    tester.check("""
        The worker sessions are nested under the conductor at once, and still nested after the
        restart.
    """)

    tester.look_for("Tabs that move to Older sessions after a restart.")
    tester.look_for("A tab that opens empty or with the wrong title.")
    tester.look_for("Time from reload to the first usable sidebar.")
