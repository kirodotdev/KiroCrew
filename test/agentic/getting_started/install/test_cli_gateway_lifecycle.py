"""Story install-cli-gateway-lifecycle, for an AI tester. It has no gate, so it only reports. ../../README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic


@agentic.story(
    priority="P0",
    sign_in="any",
    preconditions={"machine": "crew-installed"},
    operator_steps=[
        """
        Install the Kiro Crew service on the host before step 7 only if the tester has not done so
        (the step says when).
        """,
        "Keep a second terminal open to the same machine for the whole story.",
    ],
    known_issues="""
        #24569 #20055 #23671 #15193 #21713 #17875 #675 #707 #865 #536 #26243 #25029 #22754 #6673
        #19829 #27955 #10280 #10234 #11962 #25705
    """,
)
@agentic.machines("ubuntu-24.04-server", "macos-arm64")
@agentic.budget(minutes=50)
@agentic.variant(
    "macos-framework-python",
    change="""
        Python came from the python.org macOS installer (the framework build) and the shell's
        `python3` is that one. Start `kirocrew gateway` in the foreground in one terminal, and run
        `kirocrew stop` from another: it must find and stop that gateway. Start it again in the
        foreground and run `kirocrew logs` from the other terminal: it must show the real gateway
        log with the lines the foreground terminal printed, not an empty or missing file.
    """,
    machines=["macos-arm64"],
    known_issues="#2523 #3492",
)
@agentic.variant(
    "desktop-launched-gateway",
    change="""
        Open the desktop app so that it starts its own gateway, then run `kirocrew stop` in a
        terminal. It must refuse, say the desktop app supervises this gateway and what to do instead
        (quit the app), exit with 1 (`echo $?`), and leave the gateway running. If the test run has
        a composed (enterprise) edition build, start that one the same way and check `kirocrew stop`
        stops it.
    """,
    machines=["macos-arm64"],
    known_issues="#10280 #10234 #11962 #25705",
)
def test_install_cli_gateway_lifecycle(tester):
    """Start, check, restart and stop the gateway from the terminal

    As someone who runs Kiro Crew from a terminal, I want `kirocrew status`, `restart` and `stop` to
    tell me the truth about the gateway and to act on the gateway I mean, so that I never kill the
    wrong process or believe a busy gateway is dead.
    """
    tester.play("""
        On a machine that has the one-line install but no Kiro CLI, run `kirocrew gateway` in the
        foreground and read everything it prints.
    """)
    tester.play("""
        In a second terminal run `kirocrew status` and `echo $?`. Then press Ctrl+C in the first
        terminal, wait for it to exit, and run `kirocrew status` and `echo $?` again.
    """)
    tester.play("""
        Start a gateway on another port in the background (`kirocrew gateway --port 5600 &`). In the
        second terminal run `kirocrew status`, then one `kirocrew spawn` command and one `kirocrew
        artifact` command that only read (pick a list or status form from `kirocrew <command>
        --help`), without giving any port.
    """)
    tester.play("""
        Run `kirocrew restart`. Read what it prints, open the address it prints in a browser, and
        run `kirocrew status` again.
    """)
    tester.play("""
        Run `kirocrew restart` two more times, then list the logs folder inside the data home (`ls
        ~/.kiro/crew/logs` or the folder `kirocrew doctor` names under Data Home).
    """)
    tester.play("""
        In both terminals at the same moment run `kirocrew status`, `echo $?` and then `kirocrew
        token | sed -E 's/token=[^ &]+/token=(hidden)/'`, without giving any port. Do this three
        times, and compare what the two terminals say.
    """)
    tester.play("""
        Run `kirocrew service install` (skip if already done), so a service gateway runs on the
        default port. Start a second gateway with `kirocrew gateway --port 9000 &`. Run `kirocrew
        stop --port 9000`, then `kirocrew status` to check the service gateway.
    """)
    tester.play("""
        Stop everything with `kirocrew stop`. Start a different program on the gateway's port
        (`python3 -m http.server 5476 --bind 127.0.0.1`) and run `kirocrew stop` again. Answer no to
        any question, then run it a second time and answer yes.
    """)
    tester.play("""
        Edit config.json in the data home so it has a syntax error (delete one comma), then run
        `kirocrew restart`. Read the last lines it prints. Put the comma back and run `kirocrew
        restart --port 5700`.
    """)
    tester.play("""
        Load the host: start one `yes > /dev/null &` per CPU core, run `kirocrew restart`, and watch
        how long it waits and what it says. Kill the `yes` processes afterwards.
    """)
    tester.play("""
        Start the gateway again. Delete the gateway's process-id file from the data home (look for a
        `*.pid` file or the run marker named in `kirocrew doctor`), then run `kirocrew gateway stop`
        and check the process is gone.
    """)
    tester.play("""
        Copy the key file `token_signing.key` first, and put it back at the end. Start the gateway,
        stop it, and cut `token_signing.key` in the data home down to a few bytes (`truncate -s 8
        <the file>`). Run `kirocrew restart` and read what it says.
    """)

    tester.check("""
        The foreground gateway prints one running line with its address. With no Kiro CLI installed
        the missing CLI shows as a single log line, and no traceback appears.
    """)
    tester.check("""
        `kirocrew status` with the gateway stopped says it is not running and `echo $?` prints 1.
        With the gateway running it exits 0.
    """)
    tester.check("""
        With the gateway on port 5600, `kirocrew status`, the spawn command and the artifact command
        all find it with no port argument.
    """)
    tester.check("""
        `kirocrew restart` relaunches the same program with the same options, says success only
        after the new gateway answers, prints a fresh dashboard address that opens, and a gateway is
        running afterwards.
    """)
    tester.check("""
        After the restarts the logs folder holds `gateway.log` for the current boot and
        `gateway.log.prev` for the one before it.
    """)
    tester.check("""
        Every call answers for the gateway that runs. `kirocrew status` shows its version and an
        uptime that only grows, and `echo $?` prints 0. `kirocrew token` prints a dashboard address
        with that gateway's port. No call says "not running" or names another port.
    """)
    tester.check("""
        `kirocrew stop --port 9000` stops only the gateway on 9000. `kirocrew status` still shows
        the service gateway running.
    """)
    tester.check("""
        `kirocrew stop` with a foreign program on the port names that program and its process id,
        asks before stopping it, leaves it alone on "no", and stops it on "yes".
    """)
    tester.check("""
        A restart whose new gateway cannot boot prints the last 20 lines of `gateway.log` with the
        config error, and does not claim success. After the fix, `kirocrew restart --port 5700`
        waits for the old holder to let go and ends with a gateway answering on 5700.
    """)
    tester.check("""
        On a loaded host `kirocrew restart` waits up to about 60 seconds and does not report the
        gateway as wedged while it is still starting. The message names the setting that lengthens
        the wait.
    """)
    tester.check("""
        `kirocrew gateway stop` without the process-id file still stops the gateway (through its
        loopback shutdown) and exits 0.
    """)
    tester.check("""
        With a too-short signing key, `kirocrew restart` stops with the file named and the steps to
        repair it, with no traceback.
    """)
    tester.check("""
        No step in the story printed a traceback or the word "wedged" for a healthy start.
    """)

    tester.look_for("""
        Whether `kirocrew restart` ever leaves no gateway running at all, even for a moment the user
        could notice.
    """)
    tester.look_for("Whether the wording for a busy gateway differs between `status` and `token`.")
    tester.look_for("Whether a stale run marker is left in the data home after each stop.")
