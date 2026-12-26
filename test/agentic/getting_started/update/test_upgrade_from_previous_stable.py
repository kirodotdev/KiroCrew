"""Story install-upgrade-from-previous-stable, for an AI tester. It has no gate, so it only reports. ../../README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic


@agentic.story(
    priority="P0",
    sign_in="builder_id",
    operator_steps=[
        "Approve a sign-in with the test identity, only if the updated build asks for one.",
    ],
    also={"tier": "rc", "persona": "returning-user"},
)
@agentic.machines("macos-arm64", "ubuntu-24.04-server", "windows-11")
@agentic.budget(minutes=40)
@agentic.variant(
    "cli-sh-kirocrew-update",
    change="""
        The previous stable came from the one-line install; update with `kirocrew update` in a
        terminal.
    """,
    machines=["ubuntu-24.04-server", "macos-arm64"],
)
@agentic.variant(
    "desktop-macos",
    change="The previous stable is the macOS desktop app; take the app's own update prompt.",
    machines=["macos-arm64"],
)
@agentic.variant(
    "desktop-windows",
    change="""
        The previous stable is the Windows desktop app installed for this user only; take the app's
        own update prompt.
    """,
    machines=["windows-11"],
)
@agentic.variant(
    "service-installed",
    change="""
        The gateway runs as a service (`kirocrew service install`). Update from Settings → About in
        the browser.
    """,
    machines=["ubuntu-24.04-server"],
)
@agentic.variant(
    "docker-image",
    change="""
        The previous stable runs from the Docker image pinned to that version's tag
        (ghcr.io/kirodotdev/kirocrew:<previous version>), started with the README's docker run
        command and the guide's named volume, and signed in the way the Docker guide's first-run
        setup says. Upgrade to the current stable by following the guide's "State and upgrades"
        section with the current version's tag. The guide's command must work for a container
        started with docker run, not only with compose, and the browser tab opened before the
        upgrade must reconnect or say how to get a new link. Today Settings → About on this install
        says only "This container updates by pulling a newer image."; record whether it names the
        newer version.
    """,
    machines=["ubuntu-24.04-server"],
)
@agentic.variant(
    "wsl2-kirocrew-update",
    change="""
        The previous stable came from the one-line install inside WSL2 Ubuntu (pinned with
        --version) and is used from the Windows browser. Update with `kirocrew update` in the WSL
        terminal and do what it prints (today it ends with "Restart the gateway to use the new
        version:" and `kirocrew restart`). The dashboard must keep working from the Windows browser
        on the new version, and after `wsl --shutdown` in PowerShell and reopening the WSL terminal,
        Kiro Crew starts the way it did before the update (as a service, if one was installed) on
        the new version.
    """,
    machines=["windows-11-wsl2"],
)
@agentic.variant(
    "desktop-update-prompt-mid-turn",
    change="""
        The previous stable is the desktop app. Right after it opens, start a long reply in a new
        chat, for example "Write a 2,000-word story about a lighthouse keeper, in five parts.", and
        keep a reply streaming until the app's update prompt appears (if it has not appeared when
        the reply ends, start another and check for updates in Settings → About while it streams).
        Choose "Install Update & Restart App" while the reply is still being written. The prompt
        must say a reply is still running and offer to install once it finishes. If the user
        installs anyway, the reopened app shows that chat with the message, the part of the reply
        that arrived, and that the update stopped it, with a way to continue; the reply is never
        left marked as running, and never silently missing.
    """,
    machines=["macos-arm64", "windows-11"],
    known_issues="#30447",
)
@agentic.variant(
    "desktop-auto-install-on-quit-mid-turn",
    change="""
        The previous stable is the desktop app with "Install app updates automatically" on in
        Settings → About, which today says it "Downloads new versions in the background and installs
        them the next time you quit the app." Wait until the app says an update is ready and choose
        Later. Start a long reply as in desktop-update-prompt-mid-turn, and while it is still being
        written quit the app (Cmd+Q on macOS, Quit in the tray icon's menu on Windows). Quitting
        must warn that a reply is still running and that the update will install, and offer to wait.
        If the user quits anyway, the app reopened on the new version shows that chat as
        desktop-update-prompt-mid-turn describes. For comparison, the gateway's own automatic update
        today "Restarts the gateway to install a new release once no work is running."
    """,
    machines=["macos-arm64", "windows-11"],
    known_issues="#30447",
)
@agentic.variant(
    "rerun-installer-under-service",
    change="""
        The previous stable came from the one-line install and runs as a service (`kirocrew service
        install`). Update the way many terminal users do, and the install guide describes as a
        direct installer run: paste the same one-line install again while the service keeps running,
        then open the dashboard without restarting anything yourself. Within a minute the dashboard
        must be on the new version (the service restarted by itself), or the installer's last lines
        must say a restart is needed with the exact command for this setup and the dashboard must
        say the same; it must never keep serving the old version on the new files with no word.
        Today the installer can end with "WARNING: a Kiro Crew gateway is running and still has the
        previous version loaded." and "Until it restarts it runs a mix of old and new code. Restart
        it now:"; check the command it names works as printed.
    """,
    machines=["ubuntu-24.04-server"],
    known_issues="#29736",
)
@agentic.variant(
    "source-checkout-update",
    change="""
        Kiro Crew came from the README's "Build from source" steps on a clone of main made a week
        ago (so it is some commits behind; a source install follows its branch, not the stable
        channel), and the user left one uncommitted change in a tracked file. First press Update in
        Settings → About, then run `kirocrew update` in a terminal. The uncommitted change must be
        named (how many files) with the next step in plain words, never a raw git error or a bare
        server error, and the user's change must be kept. After the user sets the change aside as
        told and updates again, the dashboard must be rebuilt and Settings → About must show the new
        revision, not the one that was already running; an update that could not rebuild the
        dashboard must say so instead of reporting success.
    """,
    machines=["ubuntu-24.04-server"],
    known_issues="#9848 #29815 #29738",
)
@agentic.variant(
    "pip-venv-update",
    change="""
        The previous stable was installed with the install guide's pip command into a virtual
        environment the user made and activated. Look for the update in Settings → About, then run
        `kirocrew update` in that environment. Both must say how this install updates (the pip
        command for this environment), or update that environment itself; neither may install a
        second copy of Kiro Crew elsewhere or put another `kirocrew` ahead of the user's on PATH.
    """,
    machines=["ubuntu-24.04-server", "macos-arm64"],
)
@agentic.variant(
    "desktop-deb",
    change="""
        The previous stable is the Linux desktop app from the .deb, installed the way the install
        guide says. Take the app's own update prompt (or Check for updates on the About page). The
        install guide says to expect one elevation prompt, since the package manager does the write;
        enter the test user's password there. The app must come back on the new version by itself,
        with the agent sandbox still working (ask "List the files in my home folder." after the
        update).
    """,
    machines=["ubuntu-24.04-desktop"],
)
@agentic.variant(
    "desktop-with-mcp-server-and-bot",
    change="""
        The previous stable is the desktop app, used for a while the way a real user does before the
        update: an MCP server added from Settings (the reference filesystem server, limited to the
        home folder), a Bot made from a custom agent with one lesson, a sidebar color and the send
        key changed in Settings. Take the app's own update prompt. After the update the MCP server
        must still start and answer, the Bot must still run its own custom agent, and the sidebar
        color and send key must be what the user set; anything the update could not carry over must
        be named on screen with the way to restore it.
    """,
    machines=["windows-11", "macos-arm64"],
    known_issues="#16543 #29212 #8705",
)
@agentic.variant(
    "network-drops-mid-update",
    change="""
        The previous stable is the desktop app. Take its update prompt, and while the update is
        downloading turn the network off for 60 s, then on again. The update screen must say the
        download stopped because the network dropped and offer to try again, never stay on "Updating
        and restarting…" with every button disabled, and never say both that the update failed and
        that it is still running. The app must keep working on the previous version until the update
        is retried, and the retry must finish it.
    """,
    machines=["windows-11", "macos-arm64"],
    known_issues="#34434 #34437",
)
def test_install_upgrade_from_previous_stable(tester):
    """I come back after a release and update from the previous stable

    As someone who installed the previous stable release and used it, I want to update to the new
    stable the way Kiro Crew offers and find everything where I left it, so that an update never
    costs me my setup, my sign-in or my history.
    """
    tester.play("""
        Install the previous stable release the way the variant names, sign in, and use it - send
        messages in two chats, send "Remember that my favourite colour is teal.", schedule a daily
        job, and change one setting (theme or language).
    """)
    tester.play("Open the dashboard and look for what it says about a new version.")
    tester.play("""
        Update the way it offers (Settings → About, the desktop app's prompt, or `kirocrew update`
        in a terminal for a terminal install). Read every screen and message.
    """)
    tester.play("""
        When it is back, open both chats, ask "What is my favourite colour?", check the scheduled
        job and the changed setting, and send "Say hello."
    """)

    tester.check("""
        The update is offered where the user already looks (the app, Settings → About), with the new
        version and a link to what changed.
    """)
    tester.check("""
        Updating needs no reinstall and no setup rerun, and the desktop app needs no terminal.
    """)
    tester.check("""
        The update shows progress and says if it will restart, and the dashboard comes back by
        itself.
    """)
    tester.check("""
        Sign-in, chats, memory, scheduled jobs and settings are all still there, and the first reply
        after the update arrives within 60 s.
    """)
    tester.check("""
        No deprecated-field warning, migration traceback or red ❌ appears for state the old version
        wrote.
    """)

    tester.look_for("""
        Whether the update waits for, or warns about, running chats and scheduled jobs.
    """)
    tester.look_for("""
        Whether a gateway installed as a service comes back on the new version without a manual
        restart.
    """)
    tester.look_for("Total time from pressing Update to the first reply.")
