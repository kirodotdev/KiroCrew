"""Story settings-theme-packs, for an AI tester. It has no gate, so it only reports. ../../README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic

from ...presets import linux_mac_and_windows


@agentic.story(
    priority="P2",
    sign_in="builder_id",
    operator_steps=[
        """
        Prepare these packs on the test machine, one folder each, and one zip file. Pack A uses the
        accent-fg and ok-fg variables. Pack B carries an overrides.css with a rule that is not
        allowed. Pack C sets a font role named monospace. Pack D defines only background, text and
        accent colors. Pack E has branding/welcome.gif and loader artwork. Pack F is a persona pack
        with sounds and overlays. Pack G has a notification sound. The zip holds a pack plus one
        entry whose path leaves the archive.
        """,
        """
        Put a theme file saved in latin-1 and a theme file that is a JSON list into the themes
        folder of the data home before the step that reopens the theme list.
        """,
    ],
    known_issues="""
        #2923 #2883 #3658 #9102 #7733 #23220 #7650 #107 #605 #25820 #20852 #24169 #26033 #13104
        #30732 #29453
    """,
)
@linux_mac_and_windows
@agentic.budget(minutes=45)
@agentic.variant(
    "persona-keep-colors-only",
    change="""
        Install pack F and choose Keep colors only straight away. The palette must apply with no
        persona, no sounds and no overlays, and the toggles in Display → Theme must all show as off.
    """,
)
@agentic.variant(
    "zip-path-escape",
    change="""
        Install a zip whose only content is an entry with a path leaving the archive. The install
        must be refused with a plain message and nothing may be written outside the themes folder.
    """,
)
def test_settings_theme_packs(tester):
    """Install, create and break theme packs without breaking the dashboard

    As someone who likes to personalise their tools, I want to install a theme pack, paste my own
    CSS and use a pack with its own sounds and artwork, so that the dashboard looks my way and bad
    packs are refused with a reason.
    """
    tester.play("""
        Open Settings → Display → Theme and choose Install from Local. Use Browse to pick the folder
        of pack A. Then install the zip file.
    """)
    tester.play("""
        Install pack B, then pack C, then pack D. Read every message, and look at the dashboard
        after each install.
    """)
    tester.play("""
        Install pack E and reload the page. Look at the product name, the logo, the welcome screen
        and the loading screen.
    """)
    tester.play("""
        Install pack F. Read the consent dialog, untick one box, then reload the page. Install it
        again and choose Keep colors only. Look at Display → Theme afterwards.
    """)
    tester.play("""
        Open Create Theme and choose Paste CSS. Paste CSS that holds both allowed and disallowed
        lines, and keep typing.
    """)
    tester.play("""
        Close the dashboard, then open Settings → Display → Theme again with the two odd theme files
        in the themes folder.
    """)
    tester.play("""
        With an installed theme selected, do a cold reload, such as a hard reload or a fresh private
        window with the theme chosen.
    """)
    tester.play("""
        Install pack G and trigger a notification, for example by finishing a chat turn in a
        background tab. Then find the notification sound setting in Settings and set a category
        sound, and trigger the same notification again.
    """)

    tester.check("""
        Browse picks the folder and the install works. The zip installs, and an entry whose path
        leaves the archive is refused with a message.
    """)
    tester.check("""
        Pack A is applied with its accent-fg and ok-fg colors. Pack B installs and lists the dropped
        rule. Pack C fails to install and the message says why. Pack D gives coherent surfaces,
        borders and hover colors derived from its three colors.
    """)
    tester.check("""
        The shell name and logo change to the pack's, the welcome screen animates, and the pack's
        loader art shows while the page loads.
    """)
    tester.check("""
        The consent dialog has one checkbox each for Sounds, Overlays and Persona. Keep colors only
        keeps the palette with no persona. Display → Theme lists the same toggles, and a reload
        keeps the theme.
    """)
    tester.check("Lines that are dropped appear in a list while you type, not only after saving.")
    tester.check("""
        The theme list still loads and shows the other themes, whatever encoding or shape the odd
        files have.
    """)
    tester.check("""
        The first paint after a cold reload already uses the installed theme, with no flash of the
        default colors.
    """)
    tester.check("""
        The pack's sound replaces the built-in tone, and the category sound you set wins over the
        pack's sound.
    """)

    tester.look_for("A pack that is half applied when its install fails.")
    tester.look_for("A consent dialog that skips a part the pack contains.")
    tester.look_for("Any flash of the default theme before the installed one.")
