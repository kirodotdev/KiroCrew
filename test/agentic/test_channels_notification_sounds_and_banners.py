"""Story channels-notification-sounds-and-banners, for an AI tester. It has no gate, so it only reports. README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic

from .presets import linux_mac_and_windows


@agentic.story(
    priority="P1",
    sign_in="builder_id",
    operator_steps=["Allow the browser's notification permission when it asks."],
    known_issues="#2015 #4731 #8355 #10734 #12317 #12969 #14035 #18228 #18501 #23333 #25498",
)
@linux_mac_and_windows
@agentic.budget(minutes=30)
@agentic.variant(
    "phone-gestures",
    change="""
        Open the dashboard on a phone browser. Swipe a banner long (dismissed, stays unread), short
        (snaps back) and up (dismissed); tap the empty bell sheet (it closes).
    """,
    machines=["ubuntu-24.04-desktop"],
    known_issues="#13424 #24674 #25151",
)
@agentic.variant(
    "android-chrome-approval",
    change="""
        On Android Chrome, trigger an approval notification. It reaches the feed and the page's live
        connection stays alive.
    """,
    machines=["ubuntu-24.04-desktop"],
    known_issues="#1889",
)
@agentic.variant(
    "desktop-app-toast",
    change="""
        In the desktop app, with the window unfocused, trigger an approval. An OS toast appears.
    """,
    machines=["macos-arm64", "windows-11"],
    known_issues="#8312",
)
def test_channels_notification_sounds_and_banners(tester):
    """Sounds, OS banners and push reach me when I am away and stay quiet when I am not

    As someone who leaves the dashboard in the background, I want a sound or an OS banner when
    something needs me, and silence when I am looking, so that I can trust the dashboard to call me
    back.
    """
    tester.play("""
        Hide the dashboard window and trigger an approval; then trigger one with the window focused.
    """)
    tester.play("""
        In Settings → Notifications add a named custom sound, press Test, assign it, and reload.
    """)
    tester.play("""
        Set Sound = None and trigger a note; press Test on a sound; upload a 6-s MP3, then a 3-s
        one.
    """)
    tester.play("""
        Finish a turn with the tab focused, then in the background; run multi-turn automatic work;
        reconnect the page.
    """)
    tester.play("Install the dashboard as a PWA, close it, and trigger a notification.")

    tester.check("One plain-text OS banner when away; none when focused.")
    tester.check("The custom sound plays and stays assigned after reload.")
    tester.check("""
        None is silent, Test plays at the set volume, the 6-s file is refused and the 3-s file
        assigns.
    """)
    tester.check("""
        The chime plays only when control returns to you, the approval chime plays, and the replay
        after reconnect is silent.
    """)
    tester.check("The Web Push notification arrives.")

    tester.look_for("Chimes during automatic work that did not need the user.")
