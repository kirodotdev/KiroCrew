"""Story settings-phone-and-touch-layouts, for an AI tester. It has no gate, so it only reports. ../../README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic


@agentic.story(
    priority="P1",
    sign_in="builder_id",
    operator_steps=[
        """
        Scan the QR code or open the link on the test phone when asked, and approve any tailnet step
        the agent cannot reach.
        """,
        """
        Install Tailscale on the laptop and on the phone, and stop it on the laptop when the step
        asks.
        """,
        """
        Block the file /logo.png in the phone's browser tools, or on the test server, before the
        narrow-width step.
        """,
        "Keep a tablet and a touch laptop at hand for the divider and desktop-mode steps.",
    ],
    known_issues="""
        #5961 #7254 #14205 #15855 #14472 #2011 #3912 #3770 #3818 #3844 #3842 #4314 #7073 #7133 #7320
        #6000 #5790 #4114 #7271 #7186 #14795 #3891 #8363 #585 #588 #8904 #8958 #730 #30619
    """,
    also={"placement": "phone"},
)
@agentic.machines("phone", "macos-arm64")
@agentic.budget(minutes=50)
@agentic.variant(
    "android-chrome",
    change="""
        Use an Android phone with Chrome. Run the chat, the 390 px page list and the gesture steps.
        All pages must fit and the keyboard must not cover the composer.
    """,
)
@agentic.variant(
    "tailscale-stopped-midway",
    change="""
        With the phone already signed in, stop Tailscale on the laptop. Phone access in Settings →
        Overview must say that it is not usable, and the QR code must not be offered as if it
        worked. Start Tailscale again and the QR code must come back.
    """,
    machines=["macos-arm64"],
    also={"placement": "local"},
)
def test_settings_phone_and_touch_layouts(tester):
    """Use every dashboard page on a phone and a tablet

    As someone who checks on my crew from a phone or a tablet, I want every page, menu and gesture
    to fit a small touch screen, so that I can do real work away from my desk without zooming or
    hunting for buttons.
    """
    tester.play("""
        On the laptop, open Settings → Overview → Phone access with Tailscale running. Scan the QR
        code on the phone. Then stop Tailscale on the laptop and look at Phone access again.
    """)
    tester.play("""
        On the laptop, change some chat settings, such as the verbosity and the side panel option.
        Then load the dashboard on the phone through the tunnel and open the same settings.
    """)
    tester.play("""
        On the phone, open a chat. Look at the top bar and the composer, and open the overflow menu.
        On an iPhone, open the command palette with the keyboard showing.
    """)
    tester.play("""
        With the screen about 390 px wide, open these pages one after the other and use the main
        action on each. The pages are Skills, Issue Radar, Spec Builder, Task Runner, Channels,
        Logs, System, Schedule, MCP, Webhooks and Hooks.
    """)
    tester.play("""
        On a page that is not a chat, swipe in from the left edge, then from the right edge. Pinch
        with two fingers. Open an image in a chat and swipe down on it.
    """)
    tester.play("""
        At 390 px, open an info tip that sits near the screen edge. Open a menu that has a submenu.
        Turn the phone sideways and open a long menu. Open a dropdown and tap somewhere else on the
        page.
    """)
    tester.play("""
        At 320 px wide, give a session a very long title and look at the header. Do the same with
        /logo.png blocked.
    """)
    tester.play("""
        On a tablet, drag the dividers of the sidebar, the side panel, the terminal and the grid.
        Start a drag and interrupt it, for example by dropping the finger outside the window.
    """)
    tester.play("On the phone, open the terminal.")
    tester.play("""
        On a touch device, open the dashboard in a browser set to mobile mode at a wide width, then
        switch the browser to desktop mode.
    """)

    tester.check("""
        Phone access shows a sharp QR code that signs the phone in with one tap. After Tailscale
        stops, the page says that phone access cannot be used.
    """)
    tester.check("""
        The chat settings made on the laptop are the ones the phone shows. Opening the dashboard on
        the phone does not replace them.
    """)
    tester.check("""
        The chat has one top bar. The composer sits above the browser's bar. The overflow menu
        offers pop out, activity and split. On iOS the palette sits above the keyboard.
    """)
    tester.check("""
        Each page shows one pane at a time, the rail becomes a top bar, and the page's actions can
        be reached.
    """)
    tester.check("""
        Swiping from the left opens the sessions, swiping from the right opens the side panel or
        navigation, and pinching does not zoom the app. Swiping down closes the image viewer.
    """)
    tester.check("""
        The info tip stays on screen. The submenu opens inline. On a short screen every item in the
        menu can be reached. Tapping elsewhere closes the dropdown and also activates the control
        that was tapped.
    """)
    tester.check("""
        With a 320 px screen and a long title the header controls are still visible. With the logo
        missing there is a hamburger button for the navigation.
    """)
    tester.check("""
        Dividers resize by touch, the page text does not get selected, and an interrupted drag does
        not leave a panel stuck at its smallest or largest size.
    """)
    tester.check("The terminal has a bar of soft keys for keys a phone keyboard lacks.")
    tester.check("""
        Mobile mode keeps the phone layout and the swipes. Desktop mode switches to the layout the
        768 px rule gives.
    """)

    tester.look_for("Any control that is cut off at the screen edge, with the page and the width.")
    tester.look_for("A tap that needs two tries, or a swipe that opens the wrong panel.")
    tester.look_for("A blank page on the first open on iOS.")
