"""Story browser-settings-install-and-engine, for an AI tester. It has no gate, so it only reports. ../../README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic

from ...presets import linux_and_mac


@agentic.story(
    priority="P1",
    sign_in="builder_id",
    operator_steps=[
        "Use a host with no Chrome installed and a crew that has never installed a browser engine.",
        """
        For the broken-npmrc variant, put a private ~/.npmrc with an unreachable registry and a bad
        token into the HOME of the gateway.
        """,
        """
        For the damaged-engine and the missing-library checks, be ready to delete part of the
        Chromium cache, and to hide one shared library that Chromium needs.
        """,
        """
        For the old-prefix check, create an empty directory that a browser command-line tool used
        before (the operator knows the name) in the data home.
        """,
        "Use a crew with a working real model backend and an installed browser engine.",
        """
        For the tunnel step, expose the dashboard through a tunnel and open it from a second
        machine.
        """,
        "Turn on pre-started sessions (the warm pool) before the warm-pool step.",
        """
        Have a policy file ready that denies capabilities.browse, and a way to put it in place and
        take it out again.
        """,
        "For the process checks, use a terminal on the crew's machine and list processes with ps.",
    ],
    known_issues="""
        #685 #2177 #3233 #3277 #3573 #3916 #4173 #5960 #6679 #7294 #10811 #12229 #15176 #15848
        #21828 #22111 #23162 #26950 #31166
    """,
)
@linux_and_mac
@agentic.budget(minutes=90)
@agentic.variant(
    "install-fails-retry",
    change="""
        Block the network to the download host before pressing Install. The install must fail with
        its own error detail on the card and a Retry button. Unblock the network and press Retry.
        The install must then complete.
    """,
)
@agentic.variant(
    "broken-npmrc",
    change="""
        Start from a crew with no browser engine installed. Put a broken private ~/.npmrc in the
        gateway's HOME, press Install in Settings → Browser, restart the gateway, and open Settings
        → Browser again and press Test. The install must succeed with no npm step, the browser must
        still be installed after the restart, and Test must connect.
    """,
)
@agentic.variant(
    "install-on-macos",
    change="""
        On macOS, press Install in Settings → Browser. The harness and Chromium must both install
        and the card must report that the browser is ready.
    """,
    machines=["macos-arm64"],
)
@agentic.variant(
    "install-on-al2023",
    change="""
        On Amazon Linux 2023, press Install in Settings → Browser. The harness and Chromium must
        both install and the card must report that the browser is ready.
    """,
    machines=["al2023"],
)
def test_browser_settings_install_and_engine(tester):
    """Set up the browser the agent uses from Settings and keep it healthy; browsing from several
    chats, over a tunnel, across restarts and under a policy

    As someone whose machine has no usable Chrome, I want the crew to install what it needs from one
    Settings card, tell me clearly when it fails, and let me choose and repair the engine, so that
    my agent can browse without a terminal. As someone who runs several chats at once, reaches my
    crew from another machine and updates it often, I want browsing to stay separate per chat, to
    survive restarts without leaving stray processes, and to obey the policy of my organisation, so
    that nothing browses where it must not and nothing is left running behind me.
    """
    tester.play("""
        Open Settings → Browser on the host that has no usable Chrome. Read the status card and its
        button. Do not press anything yet.
    """)
    tester.play("""
        Read the rest of the page, including the choice of browser, the live view option and
        everything under More.
    """)
    tester.play("""
        Before you install anything, start a new chat and ask the agent whether it can browse in
        this session and what its own instructions say about the Browser.
    """)
    tester.play("""
        Go back to Settings → Browser and press the install button. While it installs, switch to two
        other Settings tabs and come back.
    """)
    tester.play("""
        When the install has finished, start another new chat and ask the same question about the
        Browser.
    """)
    tester.play("In a terminal run which kirocrew-browse.")
    tester.play("Delete part of Chromium's cache so that it is damaged. Open Settings → Browser.")
    tester.play("""
        Hide the shared library that Chromium needs. Press Test or ask the agent to browse, and read
        the error.
    """)
    tester.play("""
        Open Settings → Browser → More → Engine and press Redownload. While it runs, ask the agent
        to browse.
    """)
    tester.play("""
        Turn on the browser help option (Decisions preview). Ask the agent to click a button by
        describing it. Then turn the option off and ask again.
    """)
    tester.play("""
        With the old browser prefix directory in the data home, run kirocrew doctor and read its
        output.
    """)
    tester.play("""
        From the second machine, open the dashboard through the tunnel. Ask the agent to browse a
        page and watch the card. Click the card to take over, then press Esc.
    """)
    tester.play("""
        With pre-started sessions turned on, start a new chat in the desktop app and ask the agent
        to browse a page.
    """)
    tester.play("""
        Open two chats. In each, ask the agent to browse a different page at the same time.
    """)
    tester.play("""
        Close one of the chats that browsed. Look at the browser's tabs. Then stop the gateway from
        a terminal and list the processes.
    """)
    tester.play("""
        Start the gateway again. Ask the agent to browse, and then restart or upgrade the gateway in
        place. When it is back, list the processes.
    """)
    tester.play("""
        Stop the gateway. Add the retired setting dashboard.browser_view_port to the config file and
        start the gateway. Look at the log and at which ports are listening. Then save any setting
        and read the config file.
    """)
    tester.play("""
        Put the policy that denies capabilities.browse in place and restart Kiro Crew. Ask the agent
        to browse. Open Settings → Browser and try to install and to connect.
    """)

    tester.check("""
        The crew installs the browser harness (with pip, hash-pinned) and Kiro's Chromium by itself.
        The card shows Installing, and then a status.
    """)
    tester.check("""
        There is one status card with one button. The page offers Which browser (auto, your Chrome,
        Kiro's Chromium) and Show the live view in chat. Under More are Quality, Max frame rate, the
        local addresses, Engine with Redownload, and Run with no window.
    """)
    tester.check("The install progress is visible on every Settings tab, as one tracked job.")
    tester.check("The command finds nothing, because kirocrew-browse no longer exists.")
    tester.check("""
        With no engine, the prompt carries only a short pointer that Browser is not available in
        this session. Once the engine is installed, the full Browser section is there.
    """)
    tester.check("""
        The card offers Install, or Engine and Redownload, and not Connect. Browsing works after the
        repair.
    """)
    tester.check("The error names the missing library. It does not mention Node or libnode.")
    tester.check("""
        Chromium is replaced. While the redownload runs, the agent's browse is refused with Kiro's
        Chromium is being redownloaded, and it works afterwards.
    """)
    tester.check("""
        With browser help on, the agent's element is picked from the page outline. With it off, the
        click is refused as needs_ref.
    """)
    tester.check("""
        Doctor prints one info row that names the old directory and says it can be deleted. Doctor
        deletes nothing.
    """)
    tester.check("""
        Live card frames arrive through the dashboard connection on the second machine and the
        takeover works.
    """)
    tester.check("The live card shows the agent's frames, with pre-started sessions turned on.")
    tester.check("""
        Each agent has its own tab. Each chat's card shows only its own tab, and neither agent
        overwrites the other's page.
    """)
    tester.check("""
        Closing the chat closes its tab. Stopping the gateway leaves no browser harness daemon and
        no Kiro Chromium running.
    """)
    tester.check("""
        After the in-place restart or upgrade there is exactly one harness daemon and one Kiro
        Chromium.
    """)
    tester.check("""
        The crew loads with one warning that names the key, and nothing listens on that port. The
        key is dropped from the config file on the next save.
    """)
    tester.check("""
        The browse tool refuses with no fallback to another way of browsing. Install and connect are
        refused in Settings → Browser.
    """)

    tester.look_for("""
        An install that fails with no reason shown, or a Retry button that is missing.
    """)
    tester.look_for("A Connect button on a machine that has no usable engine.")
    tester.look_for("An error text that mentions Node.")
    tester.look_for("A leftover Chromium process after the gateway stopped.")
    tester.look_for("Two chats that share one tab or one card.")
    tester.look_for("""
        A policy refusal that has a hidden workaround (for example another tool that browses).
    """)
