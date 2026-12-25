"""Story artifacts-widgets-and-dashboards, for an AI tester. It has no gate, so it only reports. README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic

from .presets import linux


@agentic.story(
    priority="P0",
    sign_in="idc",
    operator_steps=[
        """
        Before the story, make two chats: one that already has a dashboard card and one that has
        none. Set up a bot whose Dashboard page is bound to a field named bot_status, and know how
        to make that field stop resolving and then resolve again.
        """,
        """
        Put a small PNG named x.png in the images folder at the root of the site the markdown
        artifact is opened from, and a 4 MiB file named big-asset.bin where the agent can read it.
        """,
        """
        In the browser developer tools, know how to block one request address (network request
        blocking) and how to remove the block, for the failed-frame step.
        """,
        """
        Know how to end the dashboard's login without stopping the gateway, for example by deleting
        the session cookie in the browser developer tools, for the last step.
        """,
    ],
    known_issues="""
        #15188 #19659 #19417 #10718 #23006 #23595 #23631 #23746 #2690 #21766 #7918 #11205 #15945
        #15366 #18837 #19287 #20974 #19419 #20790 #26270 #25063 #29353 #10918
    """,
)
@linux
@agentic.budget(minutes=60)
@agentic.variant(
    "desktop-app-widget",
    change="""
        Install the desktop app and open the chat widget, the saved note-card and the clock-live
        artifact from the story inside the desktop app window, on the real backend. Each must render
        with no blank frame, with the same theme and links as in the browser.
    """,
    machines=["macos-arm64", "windows-11"],
    known_issues="#5312 #6461 #6481",
)
@agentic.variant(
    "remote-pane-widget",
    change="""
        Run the crew on the remote Linux box and open it in the remote pane of the desktop app on
        the laptop. Open the same chat widget, note-card and clock-live there. Each must render with
        no blank frame, and links must open in the laptop's browser.
    """,
    machines=["remote-linux-ssh", "laptop-macos"],
    known_issues="#5312 #6461 #6481",
    also={"placement": "remote-ssh"},
)
@agentic.variant(
    "phone-widget",
    change="""
        Open the crew on an iPhone through the phone access link. Open the same chat widget,
        note-card and clock-live. Each must render at phone width with no blank frame, scroll
        without trapping the page, and stay readable in the phone's light and dark theme.
    """,
    machines=["macos-arm64", "phone"],
    known_issues="#5312 #6461 #6481",
    also={"placement": "phone"},
)
@agentic.variant(
    "nested-dashboard-widget",
    change="""
        The operator starts a second gateway on another port. On the first gateway, put a dashboard
        card that embeds a dashboard from the second gateway, which itself shows the chart widget.
        Open the first dashboard and the nested one. Every layer must render with no blank frame,
        and the chart must still hover and respect the theme.
    """,
    known_issues="#5312 #6461 #6481",
)
@agentic.variant(
    "desktop-flicker-surfaces",
    change="""
        In the desktop app on the real backend, open each of these in turn and leave it open for a
        minute: a Mochi widget, the meetings panel (AgentPanel), an MCP app overlay, and a pptx
        board. None may flicker, flash blank or redraw when focus moves away and back.
    """,
    machines=["macos-arm64"],
    known_issues="#8076 #8451",
)
@agentic.variant(
    "icon-generation-folder-deleted",
    change="""
        In step 5, also ask the agent to save five more artifacts into a new folder called
        icon-test, so the library shows placeholders while icons are made. While they generate,
        delete the folder from the library. The icon job for that folder must stop with no error
        toast and no endless spinner. Then restart Kiro Crew the way the dashboard offers: icons for
        the other artifacts must keep generating after the restart and not stay stuck.
    """,
    known_issues="#25604 #25940",
)
@agentic.variant(
    "fresh-install-explore-clips",
    change="""
        On a machine with a fresh install, open the dashboard before anything else: no intro video
        may play on the dashboard. Then in Settings, Developer, Feature Previews turn on Explore (it
        is off by default) and open Explore. Clips appear only there, one random unfinished clip is
        offered, and it comes from the signed manifest, not from an address typed into the page.
    """,
    preconditions={"machine": "crew-installed"},
    known_issues="#9315 #9972",
)
def test_artifacts_widgets_and_dashboards(tester):
    """Widgets and dashboards: they render in my theme, stay inside their sandbox, and tell me when
    something goes wrong

    As someone who asks my agent for widgets, saved pages and a dashboard for my bot, I want them to
    render in my theme, stay inside their sandbox, update without breaking and say so plainly when
    something fails, so that I can trust what I see on the dashboard and never mistake a failure for
    an empty page.
    """
    tester.play("""
        Open Settings, Developer, Feature Previews and read the list. Leave every preview off for
        now, and look for the Composable layout toggle.
    """)
    tester.play("""
        Without turning any preview on, open the chat that has no dashboard card, open its side
        panel and click the Dashboard tab. Then open the All Dashboards page and compare it with
        your two chats.
    """)
    tester.play("""
        Switch to the dark theme. Send "Show a small bar chart of five made-up numbers as an
        interactive widget; hovering a bar shows its value." Hover over the bars. Then open the
        browser developer console, choose the widget's frame as the context, and run
        `window.parent.document.title` and then `localStorage.length`.
    """)
    tester.play("""
        Switch to the light theme. Send "Show a note card widget whose background is var(--surface,
        #1e1e1e), with a link to https://example.com in it." Read the card, click the link once, and
        count the new tabs.
    """)
    tester.play("""
        Send "Save that note card as an artifact called note-card." Open note-card from the
        Artifacts panel and click the same link once. Count the new tabs.
    """)
    tester.play("""
        Send "Save a markdown file called image-check that shows the image /images/x.png." Open it.
    """)
    tester.play("""
        Send "Draw a 200 by 200 PNG with a red square, save it at /tmp/crew-test/square.png and show
        it in your reply." Then open the images gallery in the Artifacts panel.
    """)
    tester.play("""
        Send "Make a live artifact called clock-live that shows the time and that you update twice,
        10 seconds apart." Open it, wait for both updates, then press the browser Back button.
    """)
    tester.play("""
        Open clock-live again and watch it load. Then in the browser developer tools block the
        address of its widget frame, reload the artifact, press Retry on the notice, remove the
        block and press Retry again.
    """)
    tester.play("""
        Send "Ask me which color I prefer, with the options red, green and blue." Then open the side
        panel, Dashboard, Questions.
    """)
    tester.play("""
        Turn on the Composable layout preview. Send "Save a dashboard page called team-status with a
        heading and a list of three tasks." Look at the side panel before approving, then approve
        and apply it, then use the dashboard's roll back control.
    """)
    tester.play("""
        Send "Save a dashboard package with a block bound to the field no_such_field." Then send
        "Save a dashboard package that includes big-asset.bin."
    """)
    tester.play("""
        Open the bot's Dashboard tab with its page bound to bot_status. Have the operator make
        bot_status stop resolving, wait for the page, click a plain link on it, then have the
        operator make the field resolve again.
    """)
    tester.play("""
        On the bot's Dashboard tab, press Download as HTML and read the confirm. Confirm, then turn
        the network off and open the downloaded file in the browser.
    """)
    tester.play("""
        Have the operator end the dashboard's login. Without signing in again, open the Artifacts
        library.
    """)

    tester.check("""
        The Composable layout toggle is in the Feature Previews list with a plain one-line
        description, and is off.
    """)
    tester.check("""
        The Dashboard tab is there with no preview turned on, and All Dashboards lists only the
        chats that have a dashboard card, not the chat without one.
    """)
    tester.check("""
        The chart takes the dark theme's colors with no white box or flash, hovering shows each
        value (scripts run), and both console commands are refused by the sandbox, which allows
        scripts only.
    """)
    tester.check("""
        The note card is readable in the light theme, with no dark text on a dark card, and the link
        opens exactly one new tab per click.
    """)
    tester.check("""
        The link in the saved artifact opens exactly one new tab per click, the same as in the chat
        widget.
    """)
    tester.check("The image shows, found from the site root, with no broken-image icon.")
    tester.check("""
        The PNG is saved as an image artifact and shows in the gallery, and opens from there.
    """)
    tester.check("""
        clock-live changes in place on each update, and after Back there is no "404: Not Found"
        inside the frame and the screen before the artifact is shown.
    """)
    tester.check("""
        A healthy artifact never shows the "no longer showing" notice; a blocked frame shows a
        notice with a Retry button, Retry while blocked shows the notice again, and Retry after the
        block is removed loads the frame.
    """)
    tester.check("""
        The question is listed under Dashboard, Questions with its three options, and no tiles
        appear above the composer.
    """)
    tester.check("""
        The new page shows as a preview in the side panel and is not on the live dashboard until it
        is approved and applied; after apply it is live; roll back restores the previous page.
    """)
    tester.check("""
        Both packages are refused with a plain reason, the unknown field named in the first case and
        the 3 MiB limit in the second, and nothing is saved from either.
    """)
    tester.check("""
        The reader is told in plain words when the field stops resolving and again when it resolves,
        and the plain link on the page opens outside the frame.
    """)
    tester.check("""
        The confirm warns that anyone the file is sent to can read it; the download is one
        self-contained HTML file that opens offline in the theme the reader had when downloading it.
    """)
    tester.check("""
        The library shows an error that names the expired login or lost connection and says what to
        do, not "no artifacts" or an empty list.
    """)

    tester.look_for("""
        A blank or white frame before a widget gets its theme, or a widget that renders and then
        goes blank.
    """)
    tester.look_for("Two tabs opening for one click on a link in a widget or a saved artifact.")
    tester.look_for("""
        Dock tiles for questions showing above the composer when they should only be in the side
        panel.
    """)
    tester.look_for("Any widget that can read the parent page, its storage or its cookies.")
    tester.look_for("""
        A dashboard page that goes live before approval, or a roll back that leaves part of the new
        page.
    """)
