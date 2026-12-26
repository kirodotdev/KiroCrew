"""Story connections-gallery-first-look, for an AI tester. It has no gate, so it only reports. ../../README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic

from ...presets import linux_and_mac


@agentic.story(
    priority="P0",
    sign_in="idc",
    operator_steps=[
        """
        Sign in to the test account of the provider on its own pages when the browser asks, and
        approve the app's access.
        """,
        """
        Revoke the app's access from the provider's own account security page when the step says so.
        """,
    ],
    known_issues="""
        #1330 #3154 #4768 #5899 #6697 #6784 #7565 #7568 #8063 #8065 #8532 #8533 #8697 #9149 #9535
        #9600 #9970 #11463 #13332 #18664 #22341 #23151 #24933 #27906 #27921 #29273 #29289 #30662
        #30668
    """,
    also={"persona": "new-user"},
)
@linux_and_mac
@agentic.budget(minutes=70)
@agentic.variant(
    "upgrade-with-stored-false",
    change="""
        Before the story, install an earlier build from before the gallery launch that stored
        `connections_ui: false` in the dashboard settings, then update to the current build. After
        the update, Customize → Connections must show the gallery without any manual step. Then set
        `connections_ui: false` yourself in the settings file, reload, and the gallery must be
        hidden; set it back and it returns.
    """,
    known_issues="#9600 #7413",
)
@agentic.variant(
    "existing-kiro-mcp-servers",
    change="""
        Before the story, give the user a ~/.kiro/settings/mcp.json with two local MCP servers, one
        of them failing to start. Open Customize → Connections → MCP Servers: both servers must be
        listed with their real state and the failing one with its reason, and the MCP Management
        section below the list must show that Kiro setup's servers, with the two old addresses
        (/settings/developer/mcp-pool and /developer?tab=mcp-pool) landing on that same section.
    """,
    known_issues="#24933",
)
@agentic.variant(
    "shared-oauth-grant",
    change="""
        Connect a provider, then in the MCP Servers tab add a second MCP server that uses the same
        OAuth sign-in (for the same provider). Disconnect the provider's card. The card's status
        feed must name the shared grant first, before it says anything else, so the user knows the
        other entry will also lose its sign-in.
    """,
    known_issues="#19115",
)
@agentic.variant(
    "entry-not-ours",
    change="""
        Add an MCP server for the provider by hand in the MCP Servers tab (not through Connect),
        then press Disconnect on that provider's card. The card must refuse, say the entry was not
        created by Connections, and point to the MCP Servers tab where it can be removed; nothing is
        deleted.
    """,
    known_issues="#6883",
)
@agentic.variant(
    "mixpanel-probe",
    change="""
        Connect Mixpanel with a test project token and run its connection probe (Test on the card).
        The probe must pass and the card must show it as working.
    """,
    known_issues="#21875",
)
def test_connections_gallery_first_look(tester):
    """I open Connections for the first time and find the right provider, search, MCP servers and
    settings; i connect a provider, test it, cancel and retry it, and disconnect it cleanly

    As someone who has just installed Kiro Crew and wants to link my tools, I want the Connections
    page to open on a tidy gallery that shows only what I can really use, remember what I typed, and
    lead me to my MCP servers, so that I can find a provider in seconds and not be confused by
    half-launched entries or old links that go nowhere. As someone linking Kiro Crew to a service I
    use every day, I want Connect to give me an approval link at once, tell me what is happening
    while I wait, and clean up completely when I disconnect, so that I never get stuck with a
    half-connected card or a token left behind.
    """
    tester.play("""
        Before the story, start from a fresh install (no saved dashboard settings, so nothing is
        stored for the Connections page) with no GitHub OAuth app set up by the user. Open the
        dashboard and go to Customize → Connections.
    """)
    tester.play("""
        Read the gallery as it first opens. Note which tabs it has (Services, MCP Servers), whether
        any provider that is marked as not yet launched is listed, and what the GitHub card says.
    """)
    tester.play("""
        Look along the gallery rows for alignment, the verb on every card's button, the GitLab logo
        and the prerequisite icons. Then hover the GitHub card (the one that needs configuration)
        and read the tip on it, comparing the card's height with the cards next to it.
    """)
    tester.play("""
        Find Google Workspace. Read which services it lists (Gmail, Drive, Calendar, Sheets, Docs,
        Slides), click Connect on Gmail, and read the consent link the screen gives you, including
        what permission it asks for. Do not approve it; cancel the connect.
    """)
    tester.play("""
        Type "goo" in the Services search box. Switch to the MCP Servers tab and stage a change to
        one server (for example turn it off) without applying it. Open a new chat, send "Say
        hello.", then come back to Connections. Read the search box and the staged change, then
        press Apply and reload the page.
    """)
    tester.play("""
        Open the Agents page and read the list of agents shown there. Then return to Connections,
        click the MCP Servers tab, copy the address in the browser bar, close the tab and paste the
        address into a new tab.
    """)
    tester.play("""
        In ~/.kiro/crew config (or the MCP Servers tab), mark one MCP server as disabled and sync,
        and add one OAuth MCP server of your own (a test server that needs sign-in). Back on the MCP
        Servers tab, read both rows.
    """)
    tester.play("""
        Scroll below the server list and read the section there. Then open
        /settings/developer/mcp-pool and /developer?tab=mcp-pool in the address bar one after the
        other, and open Settings → Developer to see whether it has an MCP pool page.
    """)
    tester.play("""
        Before the story, prepare two test accounts at pre-registered OAuth providers (for example
        Google and Atlassian test accounts). Open Customize → Connections with no chat open, and
        press Connect on the first provider.
    """)
    tester.play("""
        Time how long the approval link takes to appear. Open it (on a desktop it should open in the
        default browser in a new tab), approve it at the provider, and go back to the dashboard.
    """)
    tester.play("""
        Press Connect on the second provider and, while the card says "Waiting for approval", read
        what it shows, then press Cancel. Press Connect again, then open a chat and ask the agent to
        use that provider so a banner in the chat holds the approval card, and press Cancel there.
    """)
    tester.play("""
        Connect the first provider if it is not already connected. Press Test on its card and,
        before it finishes, press Test on another card and then on the same card again. When it
        finishes compare the result with the badge on the card.
    """)
    tester.play("""
        In the provider's own account page revoke the app's access, then in the dashboard press
        Connect on that provider again and read the link it gives you.
    """)
    tester.play("""
        Connect with a grant the provider will refuse (one that was revoked at the provider, or one
        that has expired), and read the card and the text it shows.
    """)
    tester.play("""
        Connect the provider properly, then press Disconnect. Read the feedback line, check that the
        provider's MCP entry is gone from the MCP Servers tab and that no token files remain in the
        data folder, and look for the link to revoke the access at the provider.
    """)

    tester.check("""
        The gallery opens by default with the Services and MCP Servers tabs, none of the
        not-yet-launched providers is shown, and GitHub shows "Needs configuration" because it has a
        pre-registered OAuth app that is not set up.
    """)
    tester.check("""
        Rows are aligned, every card uses the single verb "Connect", GitLab shows its own logo, and
        prerequisite icons appear where a provider needs something first.
    """)
    tester.check("""
        The hovered GitHub card keeps the same height as its neighbours, and its caveat sits under
        the amber "Before you connect" tip rather than pushing the layout around.
    """)
    tester.check("""
        Google Workspace lists Gmail, Drive, Calendar, Sheets, Docs and Slides as pre-registered
        services, and the consent link for Gmail asks for offline access so the connection lasts.
    """)
    tester.check("""
        The search text and the staged MCP server change are still there after the chat visit, Apply
        makes the change, and after the reload no stored draft is left to come back.
    """)
    tester.check("""
        The Agents page lists no internal warm-mint agents, only agents the user can pick.
    """)
    tester.check("""
        The address with the MCP Servers view opens the MCP Servers sub-tab directly, not the
        Services tab.
    """)
    tester.check("""
        The disabled server is greyed and says "Disabled in config", and the OAuth server the user
        added shows a "Sign in" button.
    """)
    tester.check("""
        An MCP Management section sits below the server list, both old addresses land there, and
        Settings → Developer has no MCP pool page of its own.
    """)
    tester.check("""
        With no chat open, the approval link appears within a few seconds because it was minted
        ahead of time, opens in a new tab (in the default browser on desktop), and the card ends on
        "Connected" once approved.
    """)
    tester.check("""
        While waiting, the card shows the progress, and Cancel returns it to its start state, both
        from the card and from the approval card in a chat banner.
    """)
    tester.check("""
        While one Test is running, every other Test is disabled, and the result shown agrees with
        the card's badge.
    """)
    tester.check("""
        After the access is revoked outside Kiro Crew, pressing Connect gives a new approval link
        instead of an old or dead one.
    """)
    tester.check("""
        A refused grant leaves the card not "Connected" and shows a plain failure text in the user's
        language that names the reason, never a generic error.
    """)
    tester.check("""
        Disconnect removes the MCP entry and the stored token files, its feedback does not repeat
        the internal provider name, and the link to revoke access at the provider is still shown.
    """)

    tester.look_for("""
        Seconds from opening Connections to the gallery showing, and whether a spinner or an empty
        gallery shows first.
    """)
    tester.look_for("""
        Whether the number of cards on Services matches what the docs say a new install shows.
    """)
    tester.look_for("""
        Whether the browser's back button after the deep link returns to the Services tab.
    """)
    tester.look_for("""
        Seconds from pressing Connect to the link, with the chat open and with no chat open.
    """)
    tester.look_for("""
        Whether the link opens in the tab the dashboard is in, replacing it, on any host.
    """)
    tester.look_for("""
        Whether the status line while waiting ever shows an internal id or a stale provider name.
    """)
