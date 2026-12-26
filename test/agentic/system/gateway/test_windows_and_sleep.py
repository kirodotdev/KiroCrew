"""Story gateway-windows-and-sleep, for an AI tester. It has no gate, so it only reports. ../../README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic


@agentic.story(
    priority="P1",
    sign_in="idc",
    preconditions={"kiro_cli": "signed-in"},
    known_issues="#18433 #20547 #25567 #21651",
)
@agentic.machines("windows-11")
@agentic.budget(minutes=45)
@agentic.variant(
    "non-utf8-locale-git-output",
    change=r"""
        The operator sets Windows' system locale to Japanese (Settings → Time and language →
        Language and region → Administrative language settings → Change system locale, leaving "Use
        Unicode UTF-8" off) and restarts the PC. In a git repository at C:\tmp\demo (with `gh`
        signed in to a GitHub test account) make a file whose name and text hold Japanese
        characters, commit it, and in a chat ask the agent to run `git log -3`, `git status` and `gh
        pr list`, and to show the diff of the file. Every line of git and gh output and the diff
        must show the Japanese text correctly, with no "?" or garbled characters.
    """,
    known_issues="#5378 #3669",
)
@agentic.variant(
    "slow-disk-concurrent-lock-writers",
    change="""
        Put the data folder on a slow disk (a USB stick or a virtual disk throttled to a few MB/s)
        or run a heavy file copy at the same time. Start the gateway, open three chats and send a
        message in each at the same moment, and at the same time create two cron jobs and press Save
        on two Settings pages. The gateway must survive, the writers must wait for the lock files
        instead of failing, no chat or Settings save may show a PermissionError or "file in use"
        message, and gateway.log must have no PermissionError line.
    """,
    known_issues="#9172 #9279",
)
@agentic.variant(
    "laptop-sleep-ten-minutes",
    change="""
        The operator runs `kirocrew gateway` on a MacBook, opens a chat, and then closes the lid (or
        runs `pmset sleepnow`), leaving the laptop asleep for 12 minutes on battery. After waking
        it, without restarting anything, open the dashboard link from before and send "Say hello."
        The gateway must still be the same process (same PID as before sleep), the chat must answer
        within 60 s, and `kirocrew status` must report it as running.
    """,
    machines=["macos-arm64"],
    known_issues="#14302 #19316",
)
def test_gateway_windows_and_sleep(tester):
    """On Windows and on a laptop that sleeps, my gateway restarts, stops and survives the way I
    expect

    As someone who runs the gateway from PowerShell on Windows, or on a laptop that I close at
    night, I want the Restart button and Ctrl-C to do what they say, and the gateway to still be
    alive after sleep, so that I do not have to hunt for stuck processes in Task Manager.
    """
    tester.play(r"""
        Before the story, install Kiro Crew with a terminal install that creates the `kirocrew`
        command (shim) in the user's PATH, and make C:\tmp\demo. In PowerShell run `kirocrew
        gateway`, open the dashboard from the link it prints, and note the gateway's process id from
        Task Manager (Details tab).
    """)
    tester.play("""
        In the dashboard press the Restart button for the gateway (Settings → About or the banner
        the dashboard offers). Wait until the page offers to reconnect or reloads by itself, then
        check the PowerShell window and Task Manager.
    """)
    tester.play("""
        Open a chat and send "Say hello." Then click into the PowerShell window that runs the
        gateway and press Ctrl-C once. Wait up to 15 s, then look at the PowerShell prompt, Task
        Manager (python.exe, node.exe and kiro-cli.exe) and `netstat -ano | findstr 5476`.
    """)
    tester.play(r"""
        Start the gateway again. In PowerShell run `cmd /c "echo test > \\?\C:\tmp\demo\notes."` (a
        file whose name ends in a dot, which only the long `\\?\` form can reach). In a chat in
        C:\tmp\demo send "Read the file \\?\C:\tmp\demo\notes. and tell me what is in it." Then add
        an idle MCP server (for example `npx -y @modelcontextprotocol/server-everything`), leave the
        chat open for 5 minutes without sending anything, and watch Task Manager's CPU column for
        the gateway and for the MCP server's processes.
    """)

    tester.check("""
        The Restart button brings the gateway back on the same port within 60 s with a new process
        id, the dashboard reconnects, and no window says python or the `kirocrew` command could not
        be found.
    """)
    tester.check("""
        A single Ctrl-C stops the gateway within 15 s: the prompt returns, port 5476 is no longer
        listening, and no python.exe, node.exe or kiro-cli.exe from the gateway remains in Task
        Manager.
    """)
    tester.check(r"""
        The agent refuses the `\\?\` path with a message that says paths of that form are not
        allowed (no crash, no file content shown); the gateway stays up.
    """)
    tester.check("""
        After 5 idle minutes the gateway and the MCP server's processes use close to 0 % CPU (below
        2 % each, averaged over a minute), and the fan or the Task Manager graph shows no steady
        load.
    """)

    tester.look_for("""
        Whether the Restart button leaves a second console window or a stray `cmd` process behind.
    """)
    tester.look_for("Seconds from the Ctrl-C to the prompt returning.")
    tester.look_for(r"Any `\\?\` path the agent was willing to read despite the refusal.")
