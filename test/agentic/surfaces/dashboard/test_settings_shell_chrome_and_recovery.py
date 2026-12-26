"""Story settings-shell-chrome-and-recovery, for an AI tester. It has no gate, so it only reports. ../../README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic

from ...presets import linux_mac_and_windows


@agentic.story(
    priority="P0",
    sign_in="builder_id",
    operator_steps=[
        """
        Before the narrow-window step, arrange for the dashboard to show a pending update, for
        example by installing a build one release behind.
        """,
        "Before the long-turn step, make sure the optional tips have not been turned off.",
        "At the gateway step, stop the gateway on request and start it again when asked.",
        """
        For the memory step, fill the machine's memory with a test program until the dashboard
        reports it as tight, and release it when asked.
        """,
    ],
    known_issues="""
        #25631 #25773 #9002 #8989 #4590 #13265 #19536 #6476 #8135 #24786 #47 #237 #3518 #3555 #29324
        #20223 #2401 #4452 #13734 #5242 #4677 #7006 #24753 #24728
    """,
)
@linux_mac_and_windows
@agentic.budget(minutes=45)
@agentic.variant(
    "partial-system-frame",
    change="""
        While memory is tight, use the browser developer tools to replace the answer of the system
        status request with one that has fields missing. The page must stay intact and show a dash
        in place of each missing value.
    """,
)
@agentic.variant(
    "remote-crew-tab-title",
    change="""
        With a second crew set up, switch the dashboard to the remote crew, or open its pane in the
        hub. The browser tab title must name the remote crew, and go back to the local name when you
        switch back.
    """,
    machines=["macos-arm64", "ubuntu-24.04-desktop"],
)
@agentic.variant(
    "narrow-without-update",
    change="""
        Repeat the narrow window step with no update pending. The search box and metrics must still
        fit and nothing must overlap.
    """,
)
def test_settings_shell_chrome_and_recovery(tester):
    """Use the dashboard frame, and watch it cope when the gateway goes away

    As someone who keeps the dashboard open all day, I want the rail, header, tips and warnings to
    stay out of my way, and to tell me plainly when the gateway stops and comes back, so that I
    always know what is happening.
    """
    tester.play("""
        Open the dashboard in a browser profile that has never used it. Look at the left rail and
        hover the logo.
    """)
    tester.play("""
        Pin the Skills tab to the rail, reload the page, then hover over the Skills row in the rail.
    """)
    tester.play("""
        Press Alt and Shift and M for focus mode. Move the pointer to the edge of the window, then
        far away from it. Press Tab many times. Press Alt and Shift and M again.
    """)
    tester.play("""
        Make the window narrow while an update is pending. Look at the update capsule, the search
        box and the metrics in the header, and open the capsule's popover.
    """)
    tester.play("Right-click the header Back button, then the Forward button.")
    tester.play("""
        Send a message that keeps the agent busy for more than 10 seconds, such as asking for a long
        essay. Watch for a tip. Open it, press X on it, follow its link, then find where to turn
        tips off.
    """)
    tester.play("""
        With the dashboard open on a chat, have the operator stop the gateway. Click another chat,
        then trigger an error notice, for example by sending a message. Have the operator start the
        gateway again.
    """)
    tester.play("""
        Have the operator make memory tight, then look at the memory indicator in the status area.
        Have the operator make it critical, then free it.
    """)
    tester.play("""
        Open Settings and press a Reset button, then delete a session from the session list. Read
        each confirmation dialog.
    """)
    tester.play("""
        Ask the agent to name a chat with a very long title that ends in an emoji, and read the
        session list entry.
    """)

    tester.check("""
        On a fresh profile the left rail is collapsed, and the logo is labelled "Expand sidebar".
    """)
    tester.check("""
        The pin stays after the reload, and hovering the pinned row shows its shortcut badge.
    """)
    tester.check("""
        Focus mode hides the chrome, the edge peeks it back, and moving away closes it. Tab never
        enters the hidden chrome, and turning focus mode off restores everything.
    """)
    tester.check("""
        The update capsule does not cover the search box, the metrics are not cropped, and the
        popover opens.
    """)
    tester.check("Right-clicking Back or Forward shows a list of the pages in history.")
    tester.check("""
        A one-line tip pill appears and opens into a card. X dismisses only that tip and leaves the
        others. The link lands on the control it names, and the opt-out stops the tips.
    """)
    tester.check("""
        An offline banner appears, clicking a chat is blocked while it shows, and the notice is
        shown without an Ask the agent button until the gateway is back. After the restart the
        dashboard recovers by itself and the banner goes.
    """)
    tester.check("""
        A tight memory level shows a static warning dot. Only critical pulses, and it pulses three
        times.
    """)
    tester.check("""
        Each confirmation is a dialog in the current theme. It starts with what will happen and
        quotes what is being reset or deleted.
    """)
    tester.check("""
        The long title is cut cleanly and no broken glyph is shown where the emoji meets the cut.
    """)

    tester.look_for("A banner that stays after the gateway returns.")
    tester.look_for("A click on a chat that does nothing, with no sign of why.")
    tester.look_for("Tips that come back after being dismissed or opted out of.")
