"""Story gateway-dashboard-load-and-telemetry, for an AI tester. It has no gate, so it only reports. ../../README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic

from ...presets import linux_and_mac


@agentic.story(
    priority="P1",
    sign_in="idc",
    preconditions={"machine": "clean"},
    operator_steps=[
        """
        Start a logging HTTPS proxy on the test machine (for example mitmproxy) with its test
        certificate trusted, and route the machine's outgoing traffic through it, before installing
        Kiro Crew. At the end remove the proxy and its certificate.
        """,
    ],
    known_issues="""
        #1133 #1091 #1438 #1635 #1374 #1709 #1839 #2680 #4096 #3093 #23967 #3234 #3962 #6684
    """,
)
@linux_and_mac
@agentic.budget(minutes=60)
@agentic.variant(
    "slow-data-home-mount",
    change="""
        Put the data folder (~/.kiro/crew) on a slow mount (a network share or a throttled loop
        device that adds 200 ms per read) and start the gateway. Open two chats and start a long
        answer in one of them. While it streams, open the Apps page and browse the Settings pages.
        The streaming chat and the other chat must not freeze, and slow pages must show a loading
        state instead of blocking everything.
    """,
    machines=["ubuntu-24.04-desktop"],
    known_issues="#23967",
)
@agentic.variant(
    "ssh-forward-cold-load",
    change="""
        Install on the remote Linux box with the one-line install (or `pip install` of the wheel),
        not the desktop bundle. From the laptop run `ssh -NL 5476:127.0.0.1:5476 <box>` and open
        http://localhost:5476 with the browser cache cleared. In the browser's network tab the large
        scripts and styles must be served compressed (a `content-encoding` header of gzip or br),
        and the dashboard must be usable within 10 s of the cold load; write down the total transfer
        size.
    """,
    machines=["remote-linux-ssh", "laptop-macos"],
    known_issues="#766 #31011",
)
@agentic.variant(
    "stuck-remote-pane",
    change="""
        With the desktop app connected to the box and a second gateway running on the laptop, make a
        remote pane get stuck (stop the box's gateway with `kirocrew stop` over SSH while the pane
        is open, then reopen the pane). The pane must say what is wrong instead of spinning,
        `gateway-launch.log` must have one line that gives the cause (for example that the remote
        gateway is not running), and pressing Retry after you start the remote gateway again must
        reconnect the pane without restarting the app.
    """,
    machines=["remote-linux-ssh", "laptop-macos"],
    known_issues="#9141 #9382",
)
@agentic.variant(
    "wakatime-export-during-outage",
    change="""
        Needs a test WakaTime account. Connect it, then block the machine's access to the WakaTime
        address (a firewall rule or a proxy rule) and run the export for a date range that has data.
        The export must end with an error that says it could not reach WakaTime and tells the user
        to retry; it must not show "0 hours" or an empty successful export. After the block is
        removed the same export must give the real hours.
    """,
    machines=["ubuntu-24.04-desktop"],
    known_issues="#9044",
)
@agentic.variant(
    "smoke-after-refactors",
    change="""
        A short regression pass for a build that follows large refactors. With a test Slack
        workspace and a test Telegram bot connected, run each of these once and watch for anything
        that used to work and does not. In a chat, run a long task with tool calls, steer it with a
        second message half-way, press Stop, then resume it with "continue". In the composer, attach
        a file, mention a file with @, and send a message with a slash command. Switch chats from
        the sidebar and rename one. Send a direct message to the Slack app and one to the Telegram
        bot and wait for each reply. Create a cron script job and run it once. Ask the agent to run
        a command in the sandboxed shell. Every one of them must work as it did in the previous
        release, with no traceback and no error banner.
    """,
    known_issues="#15284 #15526 #15935 #15924 #16006 #21590",
)
def test_gateway_dashboard_load_and_telemetry(tester):
    """The dashboard stays quick under heavy use, shows my usage honestly, and sends nothing before
    I say yes

    As a heavy user with many chats, big folders and a privacy-minded setup, I want the dashboard to
    stay responsive when something slow is happening, to show where my credits and time went, and to
    send nothing out until I have chosen, so that I can trust it with real work.
    """
    tester.play("""
        Install Kiro Crew with the README's one-line install, with the logging proxy running. Start
        it, open the dashboard and stop at the Privacy screen. Look in the proxy log for any request
        to a Kiro Crew address. Then choose "share usage" (or the equivalent), finish the first-run
        screens, wait 5 minutes and read the proxy log again. Open the beacon request the proxy
        caught and count the fields in its body. Finally open Settings → Privacy, switch usage
        sharing off, wait 10 minutes, and look for new requests.
    """)
    tester.play("""
        Sign in with the test identity and use the agent for a while: five chats, two of them long,
        one that ran a tool and one subagent. Open the Telemetry page.
    """)
    tester.play("""
        Create a folder with 50,000 small files (`mkdir -p ~/projects/big && cd ~/projects/big &&
        seq 1 50000 | xargs -I{} touch f{}.txt`), a session with at least 10,000 messages (for
        example with a loop that sends short messages through the API), and open the Apps page ready
        to install an app. Start a long answer in a fresh chat. While it streams, browse
        ~/projects/big in the folder picker, open the huge session, and press Install on one app. If
        a test Slack workspace is connected, also open the Slack Home list.
    """)
    tester.play("""
        Open the dashboard in six browser tabs, and start eight chats that stream at the same time
        for a minute. Watch every tab. Then create at least 200 sessions (a script that calls the
        same API the New chat button calls is fine) and scroll the sidebar.
    """)

    tester.check("""
        Before the Privacy choice the proxy log shows no request to a Kiro Crew address for usage
        data; after the user opts in, the beacon holds exactly 5 fields, and none of them is a chat
        text, a path, a name or an email address; after the user opts out no further beacon appears
        within 10 minutes.
    """)
    tester.check("""
        The Telemetry page shows one sortable table of sessions (every session has its title), the
        credits spent and the split of context use, and a latency histogram; sorting by each column
        changes the order and nothing is listed twice.
    """)
    tester.check("""
        While the big folder, the huge session, the install and the Slack Home list load, the
        streaming chat keeps adding text with no stall longer than 2 s and the sidebar still
        switches chats at once.
    """)
    tester.check("""
        With six tabs open during the bursts each tab redraws once per burst (not once per message),
        every tab keeps updating, and the sidebar with 200+ sessions scrolls smoothly with no freeze
        longer than 1 s.
    """)

    tester.look_for("""
        Whether any request to a Kiro Crew address appears before the Privacy choice, and what it
        carries.
    """)
    tester.look_for("Longest stall of the streaming chat while the heavy actions load.")
    tester.look_for("Browser memory and CPU for the six-tab case after 5 minutes.")
