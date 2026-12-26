"""Story settings-display-and-accessibility, for an AI tester. It has no gate, so it only reports. ../../README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic

from ...presets import linux_mac_and_windows


@agentic.story(
    priority="P1",
    sign_in="builder_id",
    operator_steps=[
        """
        Install one extra font on the test machine, so the Custom font step has a real name to type.
        """,
        "Keep a touch screen or a tablet within reach for the last step, or use the phone variant.",
    ],
    known_issues="""
        #225 #16589 #15105 #14992 #24708 #340 #20184 #20784 #20920 #20935 #24010 #24480 #4910 #13471
        #6980 #11099 #7059 #7677 #23550
    """,
    also={"placement": "desktop-client"},
)
@linux_mac_and_windows
@agentic.budget(minutes=40)
@agentic.variant(
    "german-ui",
    change="""
        Set the language to German first. The theme picker and the Display tab must show German
        names and labels, with no English theme names left over.
    """,
    machines=["ubuntu-24.04-desktop", "macos-arm64"],
)
@agentic.variant(
    "phone-touch",
    change="""
        Run the last step on a phone. The scroll thumb must be visible while you drag and fade when
        you stop, in the light and the dark theme, and a tap on a row must not resize it.
    """,
    machines=["phone"],
    also={"placement": "phone"},
)
def test_settings_display_and_accessibility(tester):
    """Make the dashboard look and read the way I need it to

    As someone who spends hours in the dashboard, I want to set zoom, theme, font and panel style to
    suit my eyes and my screen, so that everything stays readable and nothing jumps around when I
    use it.
    """
    tester.play("""
        In the desktop app, open Settings → Display → Zoom. Press Cmd/Ctrl and plus until it stops,
        Cmd/Ctrl and minus until it stops, then Cmd/Ctrl and 0. Then type 137 in the zoom box and
        press Enter.
    """)
    tester.play("""
        Open Settings → Display → View and switch Translucent panels off, then on. Click from one
        pane to another. Then open the dashboard once at 127.0.0.1 and once at localhost, using the
        same port, and compare the setting on both.
    """)
    tester.play("""
        Open Settings → Display → Theme and choose System. Change the OS to dark mode and back to
        light while watching the dashboard. Open the dashboard in a second tab, change the theme in
        the first tab, and reload the second.
    """)
    tester.play("""
        Open the theme picker and choose Nu Disco, Amethyst OLED, Color-blind safe dark and
        Color-blind safe light in turn. Read the theme names and look at a danger notice and a
        warning notice in each.
    """)
    tester.play("""
        Switch to a light theme. Look at every kind of notice the dashboard shows, ok, warning,
        danger and info, for example after saving a setting, after a refused change and on the
        Remote Crew page.
    """)
    tester.play("""
        Open Settings → Display → Font Family and choose OpenDyslexic, then Custom with the name of
        the extra font. Walk through the left rail, the Settings navigation list and a chat.
    """)
    tester.play("""
        In each theme, move the pointer over rows and cards, such as the session list, the Settings
        rows and the home cards.
    """)
    tester.play("""
        On a touch screen, scroll the session list, a long chat and a long Settings page in each
        theme.
    """)

    tester.check("""
        Zoom moves in steps between 50 and 300 percent, Cmd/Ctrl and 0 returns to 100 percent, and
        typing 137 gives exactly 137 percent.
    """)
    tester.check("""
        Panels are solid by default. With Translucent panels on they look like glass, clicking
        between panes does not change how a pane looks, and the choice is the same on both
        addresses.
    """)
    tester.check("""
        The System theme follows the OS as it changes, with no reload. The second tab picks up the
        new theme when it is reloaded, because the gateway holds the setting.
    """)
    tester.check("""
        Nu Disco, Amethyst OLED and both Color-blind safe themes are listed, with names in the
        current language. In the Color-blind safe themes a danger notice and a warning notice are
        easy to tell apart.
    """)
    tester.check("""
        In the light theme every notice is readable, with text at a contrast of at least 4.5 to 1.
    """)
    tester.check("""
        The chosen font applies in the whole app. Long navigation labels end in an ellipsis instead
        of wrapping, and the bottom of every pane is still visible.
    """)
    tester.check("Hovering changes color only. Nothing grows, shrinks or moves.")
    tester.check("""
        The scroll thumb is visible at a contrast of at least 3 to 1 in every theme, and the
        scrollbar shows only while the page is scrolling.
    """)

    tester.look_for("Text that is still hard to read in one theme only, and the theme name.")
    tester.look_for("A layout shift when a row is hovered, or when zoom changes.")
    tester.look_for("A theme choice that one origin remembers and the other does not.")
