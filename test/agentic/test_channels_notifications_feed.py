"""Story channels-notifications-feed, for an AI tester. It has no gate, so it only reports. README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic

from .presets import linux_and_mac


@agentic.story(
    priority="P1",
    sign_in="builder_id",
    known_issues="""
        #235 #273 #345 #399 #2518 #2561 #3370 #11304 #11670 #12670 #12756 #16243 #17700 #18521
        #18570 #19424 #21470 #21844 #22677 #22966 #27509
    """,
)
@linux_and_mac
@agentic.budget(minutes=45)
def test_channels_notifications_feed(tester):
    """The bell and Notifications feed tell me what needs me and take me there

    As someone running several chats and jobs at once, I want the bell and the Notifications feed to
    show what needs me, let me act from there, and stay quiet for what I muted, so that I can leave
    the dashboard and still not miss an approval or a failure.
    """
    tester.play("""
        Mute one source in Settings → Notifications → Sources and trigger a note from it; then
        trigger a critical note.
    """)
    tester.play("Trigger a default note and a critical note and wait 10 s.")
    tester.play("""
        From an approval notification press Approve; then try an approval whose action URL points
        outside the dashboard.
    """)
    tester.play("""
        Mute a session and have it call send_notification and send_message; mute sessions a worker
        opens and make a worker turn fail.
    """)
    tester.play("Ask the agent to send_notification and open the bell note.")
    tester.play('Open a notification error and press "Fix with Crew".')
    tester.play("""
        Let a chat approval time out, then open the bell; let an approval expire and open the feed.
    """)
    tester.play("Kill a dashboard chat turn's runtime mid-turn.")
    tester.play("""
        Clear all notifications in one tab with a second tab open; open /notifications?note=<ts>;
        acknowledge one during a refresh.
    """)
    tester.play("""
        Have an app post a notification with meta silenced and a microsecond epoch timestamp.
    """)
    tester.play("Mute a channel and receive passive notes while the tab is in the background.")
    tester.play("In the feed press Down several times.")
    tester.play("Get 7 sessions waiting for you and open the command bar.")
    tester.play('Stop the gateway and press "Continue in Chat" on a note.')

    tester.check("""
        The muted note is stored silenced with no banner and an unchanged badge; the critical one
        has a danger dot and red left edge in the inbox, with no "CRITICAL" label.
    """)
    tester.check("""
        The default note hides after 6 s into the bell as unread; the critical note stays.
    """)
    tester.check("Approve resolves the approval; external action URLs are refused.")
    tester.check("""
        The bell does not ring for the muted session, but the worker's failure still notifies.
    """)
    tester.check("The bell note has Go to chat to the sending session.")
    tester.check("A new chat opens with a pre-filled composer that is not sent.")
    tester.check("""
        The timeout note names the tool; the expired approval row is removed with no dead
        Approve/Reject buttons.
    """)
    tester.check("A bell note says the turn died and links the chat.")
    tester.check("""
        The badge is 0 in all tabs, the linked note is highlighted, and the acknowledgement stays
        after the refresh.
    """)
    tester.check("The app cannot silence or spoof the note, and the date is right.")
    tester.check("No OS banner and no change to the tab-title count for the muted channel.")
    tester.check("The selection and the detail move with each Down.")
    tester.check("A Needs You overflow row appears.")
    tester.check("A visible error shows.")

    tester.look_for("A note that links to the wrong chat.")
