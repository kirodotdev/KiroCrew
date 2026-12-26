"""Story gateway-lifecycle-and-processes, for an AI tester. It has no gate, so it only reports. ../../README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic


@agentic.story(
    priority="P0",
    sign_in="idc",
    preconditions={"kiro_cli": "signed-in"},
    known_issues="#14482 #14583 #11309 #7871 #26057 #15528 #22188 #18299",
)
@agentic.machines("ubuntu-24.04-server")
@agentic.budget(minutes=60)
@agentic.variant(
    "loop-stall-restarts",
    change="""
        Make the gateway's event loop stall: start a chat whose agent runs a command that blocks the
        gateway (for example a test hook or a debug option that holds the loop for 60 s, if the
        build has one; otherwise freeze the gateway with `kill -STOP <pid>` for 60 s and then `kill
        -CONT`). The gateway must notice the stall and exit rather than limp on. Let it restart
        three times in a row (a service or a loop in the terminal that runs `kirocrew gateway`
        again). Over the three restarts the user must see one start-up notice and one stall
        notification, not one per restart. `kirocrew doctor` must name the callback that was wedged,
        and the stack dump it points to must hold real stack frames, not empty ones. The boot after
        a stall must be spread out (staggered) only if the stalled run never began serving or the
        host is short of memory; after a stall in a healthy run it must come up at once.
    """,
    known_issues="#2486 #2490 #10747 #1582 #19085",
)
@agentic.variant(
    "runaway-session-tree",
    change="""
        Ask the agent in a chat to run a command that grows to more than 4 GiB of memory across a
        process tree (for example a short Python loop that builds a list of bytes in several child
        processes; keep the host's free memory above 6 GiB so only the ceiling can end it). The
        runaway tree must be killed once the session tree passes 4 GiB RSS, the chat must say it was
        ended for using too much memory, other chats and the gateway must stay up, and `kirocrew
        status` must show the memory line back below the ceiling.
    """,
    known_issues="#26057",
)
@agentic.variant(
    "memory-starved-swapping-host",
    change="""
        On a host that is short of memory and swapping (run `stress-ng --vm 1 --vm-bytes 90%` or
        limit the machine to 2 GiB), run the gateway with two idle chats for 10 minutes. The gateway
        must not kill itself or restart because the host is slow or short of memory; `kirocrew
        status` must keep answering, and a memory warning, if any is shown, says the host is short
        on memory rather than blaming the gateway.
    """,
    known_issues="#20504",
)
@agentic.variant(
    "long-turn-ceiling-over-two-hours",
    change="""
        With a real model, set the chat turn time limit in Settings to 4 hours (or the matching key
        in config.json). Send "Run `sleep 8100` (2 h 15 min) and then say done." A turn that runs
        unattended past 2 hours must not be cut off at 2 h; the chat must still be running at 2 h 10
        min and must answer "done" at the end.
    """,
    machines=["ubuntu-24.04-server", "ubuntu-24.04-desktop"],
    known_issues="#2858",
)
@agentic.variant(
    "killed-mid-start-no-orphans",
    change="""
        With Kiro CLI signed in and two chats that have run a command, kill the gateway the hard way
        while it is still starting or writing its PID record (`kill -9` the gateway right after
        `kirocrew gateway` prints its first line, then again during a `kirocrew restart`). Start it
        once more, wait 30 s, and run `ps -eo pid,ppid,cmd | grep kiro-cli` and `systemctl --user
        list-units --type=scope | grep -i kiro`. No kiro-cli process from the dead gateway and no
        stranded systemd scope may remain, and both chats must still open.
    """,
    known_issues="#2985 #4110",
)
@agentic.variant(
    "two-gateways-same-data-home",
    change="""
        Start a gateway, then try to start a second one that points at the same data home on another
        port (`KIROCREW_PORT=5481 kirocrew gateway`). Whatever the second one does (refuses, or
        serves read-only), the first gateway's internal calls must keep working: send "Say hello."
        in a chat, run a cron job once and start a subagent, and all three must succeed with no
        "internal API" or "unauthorized" error in gateway.log.
    """,
    known_issues="#3879",
)
@agentic.variant(
    "stop-when-lock-held-port-closed",
    change="""
        Stop Kiro Crew. Hold the lock without listening on the port (`flock
        ~/.kiro/crew/gateway.lock sleep 600` in another terminal; confirm with `ss -ltn | grep 5476`
        that nothing listens). Run `kirocrew stop`. It must refuse to guess, say which PID holds the
        lock (and that it is not listening on the gateway port), and leave that process alone.
    """,
    known_issues="#9626",
)
@agentic.variant(
    "stateless-cron-transcripts-pruned",
    change="""
        Create a stateless cron job that runs every minute and let it run 3 times. In the data
        folder find the per-run transcripts it wrote, and set the modified time of two of them to 8
        days ago (`touch -d "8 days ago" <file>`). Restart the gateway and wait for its next
        housekeeping pass (about 5 minutes, or the time the docs give). The two old transcripts must
        be removed, the recent ones and the job's run history in the Schedule page must stay.
    """,
    known_issues="#26057",
)
def test_gateway_lifecycle_and_processes(tester):
    """My gateway stays up and clean while I run, stop and overload chats, and it tells me what it
    is doing

    As a developer who leaves the gateway running for days with several chats, subagents and MCP
    servers, I want closing or stopping one thing to leave the rest alone, no stray processes
    behind, and honest health and memory numbers, so that I can trust the gateway the way I trust a
    server.
    """
    tester.play("""
        Before the story, make ~/projects/demo and sign Kiro Crew in. In a terminal run `kirocrew
        gateway` (leave it running), open the dashboard in a browser, then in a second terminal run
        `kirocrew status` and read the memory line.
    """)
    tester.play("""
        Open two chats in ~/projects/demo, chat A and chat B. In chat B ask "Start a subagent that
        counts slowly from 1 to 60 using a shell command that sleeps 2 s between numbers, and report
        when it is done." In chat A ask for a long answer ("Write 60 numbered lines about git
        branches."). While both are streaming, close chat A (delete the chat, then close its tab).
    """)
    tester.play("""
        In a chat, add an MCP server that starts a child process (for example the
        `server-everything` example server started with `npx`). Send "List the tools you got from
        that server and call one." Then press Stop and delete the chat. Run `ps -eo
        pid,ppid,etime,cmd | grep -Ei "kiro-cli|mcp|server-everything|npx"` and read what is left.
    """)
    tester.play("""
        In a new chat ask "Run `git clone` of a repository of at least 100 MB, then run `npx -y
        cowsay hello`, then run a build that takes at least 4 minutes (a `sleep 240` followed by
        `echo built` is fine) and tell me the result."
    """)
    tester.play("""
        While three chats stream long answers and a shell build runs, from a second terminal run
        `curl -s http://127.0.0.1:5476/api/health` a few times and read the whole JSON body, then
        open gateway.log in the data folder (~/.kiro/crew).
    """)
    tester.play("""
        In one of the busy chats send "Call the resource_status tool and show me exactly what it
        returned." Then start one more new chat and send "Say hello."
    """)
    tester.play("""
        Stop the gateway with `kirocrew stop`. Run `kirocrew status & kirocrew status & wait` so two
        probes run at once, and read both outputs. Start the gateway again and run the same two
        probes at once.
    """)
    tester.play("""
        Open the dashboard and send "Say hello." in a fresh chat, then run `kirocrew doctor` and
        read the output.
    """)

    tester.check("""
        `kirocrew status` prints a memory line that shows the gateway's current memory use (RSS)
        next to the 4096 MiB ceiling, in words a person can read.
    """)
    tester.check("""
        Closing chat A does not stop chat B: its stream and the subagent run to the end and report,
        and neither the chat nor gateway.log shows an error caused by chat A closing.
    """)
    tester.check("""
        Within 10 s of stopping the MCP session no kiro-cli, MCP server or npx process that belonged
        to it is left in `ps`, and the other chats and the dashboard keep working.
    """)
    tester.check("""
        The clone, the `npx` call and the 4-minute build all finish and the agent reports their
        results; none is killed as a leaked runtime, and gateway.log has no line saying a runtime or
        process was reaped while a command was running.
    """)
    tester.check("""
        `/api/health` answers 200 with a JSON body on every probe. When the loop is late the body
        (or the log) says so with a warning that names how late it was; it never answers with a
        traceback.
    """)
    tester.check("""
        The resource_status result lists thread, session, queue, CPU, memory and event-loop lag
        signals, each with how old the sample is, and the new chat is still accepted and answered as
        normal (checking resource status did not change who is let in).
    """)
    tester.check("""
        With the gateway stopped, both concurrent probes say nobody holds the lock; with it running,
        both say it is held (by the running gateway's PID); no probe reports "free" while the
        gateway is up.
    """)
    tester.check("""
        The fresh chat answers within 60 s, and `kirocrew doctor` finishes without a traceback and
        without a red line caused by anything done in this story.
    """)

    tester.look_for("""
        Memory (RSS) of the gateway at the start and the end of the story, and of any child process
        left behind.
    """)
    tester.look_for("""
        Whether closing a chat while a shared subagent runs prints anything in the dashboard.
    """)
    tester.look_for("Seconds between the Stop press and the last child process disappearing.")
    tester.look_for("""
        The exact wording of the lateness warning in /api/health and whether doctor repeats it.
    """)
