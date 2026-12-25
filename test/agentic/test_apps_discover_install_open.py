"""Story apps-discover-install-open, for an AI tester. It has no gate, so it only reports. README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic

from .presets import linux_mac_and_windows


@agentic.story(
    priority="P0",
    sign_in="builder_id",
    known_issues="""
        #681 #821 #1414 #1430 #1920 #3258 #3386 #3659 #3689 #3710 #4411 #4631 #4890 #5018 #5098
        #5123 #6206 #6614 #6794 #6836 #6865 #7228 #7423 #9481 #9573 #11278 #16608 #18621 #22664
        #22685 #25070 #26362 #30162
    """,
    also={"persona": "new-user"},
)
@linux_mac_and_windows
@agentic.budget(minutes=45)
@agentic.variant(
    "install-from-path",
    change="""
        Use Install from Path with a local app folder. A success toast leads to Library; the app is
        installed but disabled until enabled; Sync on its card re-syncs it.
    """,
    known_issues="#3143 #4411",
)
def test_apps_discover_install_open(tester):
    """Find an app in Discover, install it, trust it, and open it

    As someone new to Kiro Crew apps, I want to browse Discover, install an app, decide whether to
    trust its code, and open it from my Library, so that I can add a tool to my crew in a minute and
    know what I agreed to.
    """
    tester.play("Open Apps → Discover on a wide screen (about 2200 px) and look at the page.")
    tester.play('Search Discover for "Slack Channels Onboard".')
    tester.play("""
        Install a catalog-only app with Get, without reloading; then open it from Library with Open.
    """)
    tester.play("""
        With apps_allow_third_party off, enable a third-party app and read the dialog; press "Trust
        this app and enable".
    """)
    tester.play("Open the enabled app's page and use something that calls its backend.")
    tester.play("Reload the browser on a deep link inside the app (/apps/<name>/...).")
    tester.play("Use the Discover facet Installed, then filter by source.")
    tester.play("""
        In Library, pin and then unpin an app from a tile's More actions menu, and reload.
    """)
    tester.play("""
        Right-click an installed app's sidebar row for an app with a newer version published.
    """)
    tester.play("""
        Open the store detail page of a GitHub-sourced app, and of an app whose app.json lists six
        links, one of them bad.
    """)
    tester.play("""
        Type an installed app's name in the command palette; on a fresh install press the Command
        Bar shortcut.
    """)
    tester.play("Install an app that declares contributes.commands and open the Command Bar.")
    tester.play("""
        Make one installed app's backend fail (stop it so it is offline) and open the Apps page.
    """)
    tester.play("""
        Drop the network, refresh Apps, open the detail page of an installed app, then bring the
        network back and refresh.
    """)

    tester.check("""
        Discover shows curated spotlights and collection cards, with content capped at 1200 px wide.
    """)
    tester.check("The search lists the app from the Kiro Crew registry.")
    tester.check("""
        The pinned commit installs, the card flips Get → Installed without a reload, and Open opens
        the app page (not /chat).
    """)
    tester.check("""
        The dialog reads "Trust "<app>" to run its own code?"; the button enables only that app
        (apps_trusted) and the global switch stays off.
    """)
    tester.check("The app UI loads in the page and /apps/<name>/api/* answers.")
    tester.check("The deep link reloads to the same app page.")
    tester.check("""
        Installed shows only installed apps (built-ins counted); sources are listed with counts; no
        review tier badges appear.
    """)
    tester.check("""
        The tile flips In sidebar ↔ Not in sidebar and keeps it after reload; every tile has an
        icon; Enabled and Disabled are separate sections.
    """)
    tester.check("The menu has Details and Unpin, and Details carries the update badge.")
    tester.check("""
        The GitHub app shows a source link, "Report an issue", stars and contributors; valid https
        links show as new-tab buttons with their host, the bad one is dropped and the page still
        loads.
    """)
    tester.check("""
        The palette launches the app; the Command Bar opens and its rows show their kind.
    """)
    tester.check("The app's commands appear in the Command Bar, attributed to the app.")
    tester.check("The page renders and only the broken app's card fails.")
    tester.check("""
        An error banner names the cause; the detail page still shows the icon and installed version;
        refresh recovers.
    """)

    tester.look_for("Seconds from Get to a usable app page.")
    tester.look_for("""
        Any wording on the trust dialog that does not say what the app's code can do.
    """)
