"""Story settings-navigation-and-search, for an AI tester. It has no gate, so it only reports. ../../README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic

from ...presets import linux_mac_and_windows


@agentic.story(
    priority="P0",
    sign_in="builder_id",
    known_issues="""
        #24810 #525 #1669 #12626 #6120 #5703 #5787 #2749 #24771 #8261 #1907 #3586 #15912 #18048
        #1994 #9737 #15823 #20788 #29581 #2189 #2338 #590 #4232 #11458 #27916
    """,
)
@linux_mac_and_windows
@agentic.budget(minutes=40)
@agentic.variant(
    "shell-gateway-mismatch",
    change="""
        Use the desktop app whose shell is one release older than the gateway it talks to, for
        example after the gateway updated on its own. Open Settings → About. It should show an App
        line and a Gateway line, each with its own version, and say that they differ.
    """,
    machines=["macos-arm64", "windows-11"],
    also={"placement": "desktop-client"},
)
@agentic.variant(
    "phone-width-search",
    change="""
        Run the search and link steps with the window at phone width. The search box and the results
        must stay on screen, and a result must open its detail page with one Back to return.
    """,
)
def test_settings_navigation_and_search(tester):
    """Find my way around Settings, by tab, link and search

    As someone who has used Kiro Crew for a few days, I want to find any setting by browsing,
    searching or following a link, and to understand what each row does before I change it, so that
    I never have to guess where an option lives.
    """
    tester.play("""
        Open Settings from the left rail. Read the whole navigation list from top to bottom, and
        note which tab is selected.
    """)
    tester.play("""
        Look for a Developer tab inside Settings. Then look for a Developer Mode switch anywhere in
        Settings, and for a Developer row in the left rail.
    """)
    tester.play("""
        Click through every Settings tab once. Leave Settings on the Chat tab, go to another page,
        then come back to Settings and reload the browser.
    """)
    tester.play("""
        In the browser address bar, go to the dashboard address followed by /settings?tab=chat. Then
        shrink the window to phone width (about 390 px) and open Settings from the rail.
    """)
    tester.play("At phone width, open one tab from the list, then press Back once.")
    tester.play("""
        Return to normal width. In the Settings search box type "WhatsApp", then "heartbeat", then
        "widgets", and open the first result each time. Also try searching for "beacon".
    """)
    tester.play("""
        Open the Display and Chat tabs and read every row. Look at the line under each row, hover or
        click the (i) tip beside it, and hover or click the tip next to each section heading.
    """)
    tester.play("""
        Find a message or hint that links to a setting, such as a "Settings → Privacy" mention or
        the `telemetry.enabled` key. Collapse the group that holds the target setting first, then
        click the link.
    """)
    tester.play("""
        Switch the language to German or Japanese in Display, collapse a group again, and click a
        Settings link a second time.
    """)
    tester.play("""
        Open Settings → Agent Harness. Find Subagent Settings and Pre-started Sessions (Warm Pool).
        Change max_subagents and save.
    """)
    tester.play("Open Settings → Releases and scroll through the list.")
    tester.play("""
        Open Settings → Overview and scroll to the bottom. Click the Memory card, then use Back.
    """)
    tester.play("Open Settings → About and read the version lines.")
    tester.play("""
        Open the Kiro account popup in the dashboard and read its links. Then type "Sign out" into
        the Settings search box.
    """)

    tester.check("""
        The navigation list groups tabs under Preferences and System, every messaging channel sits
        under Messaging Channels, and Settings reopens on the tab you last used, including after a
        reload.
    """)
    tester.check("""
        Developer is an ordinary Settings tab. There is no Developer Mode switch and no Developer
        row in the left rail.
    """)
    tester.check("""
        The old tab address redirects to /settings/chat. At phone width the tab list opens a detail
        page, and one Back press returns to the list.
    """)
    tester.check("""
        The three searches find their settings, choosing a result jumps to the row, and the best
        match is the one opened first. The word "beacon" is a config key and is not a search term,
        so it finds nothing.
    """)
    tester.check("""
        Each row shows a short line about what changes if you flip it. The longer "what it is" text
        sits in the row's (i) tip, and each section's intro text sits in a tip beside its heading.
    """)
    tester.check("""
        The settings link opens the right tab, expands the collapsed group, and flashes the row. It
        does the same in a non-English UI.
    """)
    tester.check("""
        Agent Harness holds Subagent Settings and Pre-started Sessions (Warm Pool). Saving
        max_subagents takes effect at once and shows no restart note.
    """)
    tester.check("""
        Releases lists the versions and the list scrolls inside its own pane, not the whole page.
    """)
    tester.check("""
        Overview is a single scrolling page. The Memory card opens a ?view= page with a Back
        control, and there is no Apply and Restart button.
    """)
    tester.check("About shows an App line and a Gateway line with their versions.")
    tester.check("""
        Both the Kiro account popup and the Settings search result for "Sign out" offer Sign out and
        Switch account.
    """)

    tester.look_for("""
        A tab that opens blank, a search result that lands on the wrong row, or a link that expands
        nothing.
    """)
    tester.look_for("Any Settings text that is still English after switching the language.")
    tester.look_for("""
        Rows with no consequence line, or with the long explanation printed inline instead of in the
        tip.
    """)
