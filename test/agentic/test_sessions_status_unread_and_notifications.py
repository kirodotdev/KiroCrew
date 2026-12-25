"""Story sessions-status-unread-and-notifications, for an AI tester. It has no gate, so it only reports. README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic

from .presets import linux_mac_and_windows


@agentic.story(
    priority="P1",
    sign_in="builder_id",
    operator_steps=[
        """
        Connect a Slack test channel so a chat can be started from Slack, and have a test pull
        request with a conflict and another with pending checks.
        """,
    ],
    known_issues="#3416 #11143 #3760 #2757 #10004 #14751 #15014 #18853 #10873",
)
@linux_mac_and_windows
@agentic.budget(minutes=40)
@agentic.variant(
    "mac-notifications",
    change="""
        Run the unread and mute steps on macOS with the desktop app in the background. Notifications
        from other chats should follow the same settings, and the muted session should stay silent.
    """,
    machines=["macos-arm64"],
)
def test_sessions_status_unread_and_notifications(tester):
    """Know which chats need me without being pestered

    As someone who keeps many agents working, I want the sidebar to tell me which chats wait on me,
    which are unread and which are quiet, so that I only look at a chat when it needs me.
    """
    tester.play("""
        Ask the agent "Ask me a question with the ask_question tool and wait for my answer." Look at
        the sidebar, the grid view, the tab and the command palette. Then ask it to end a turn with
        plain text "OPTIONS: yes / no" and no brackets and look again.
    """)
    tester.play("""
        Arm a loop ("/loop 3" with a short task) whose newest reply ends with an [OPTIONS:] line.
        Read the sidebar status text.
    """)
    tester.play("""
        Open a session whose pull request has a merge conflict, and one whose checks are still
        pending. Read the chip and the dot next to it.
    """)
    tester.play("""
        Open the dashboard in two windows. Let a reply finish in a session, then read that session
        in the first window and look at the second.
    """)
    tester.play("""
        Open Settings → Notifications and turn on "Mark sessions unread only when they need you".
        Start a background turn that asks no question and watch its badge. Then start a turn that
        needs an approval. Restart the gateway.
    """)
    tester.play("""
        Open a session's menu and choose Mute. Make that session finish a reply and ask for an
        approval while another tab is in front.
    """)
    tester.play("""
        Open a chat that came from Slack and disconnect Slack from it in the session menu.
    """)

    tester.check("""
        A blocking question shows as waiting in the sidebar, the grid, the tab and the palette.
        Plain "OPTIONS:" text does not mark the session as waiting.
    """)
    tester.check('The sidebar says "Waiting on you", not "Loop N/M".')
    tester.check("""
        The chip shows the conflict, and the pending checks show a static amber dot rather than an
        animated one.
    """)
    tester.check("""
        The unread mark clears in the second window as soon as the session is read in the first.
    """)
    tester.check("""
        No badge appears while the quiet background turn runs, and one appears when it finishes. The
        approval lights the badge. No phantom unread mark appears after the restart.
    """)
    tester.check("The muted session plays no sound and shows no toast for either event.")
    tester.check("The Slack mark is gone from the chat once Slack is disconnected.")

    tester.look_for("A status text that does not match the chat.")
    tester.look_for("Sounds or toasts from a muted session.")
    tester.look_for("Unread marks that come back after a restart.")
