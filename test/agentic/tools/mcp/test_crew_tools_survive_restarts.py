"""Story mcp-crew-tools-survive-restarts, for an AI tester. It has no gate, so it only reports. ../../README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic

from ...presets import linux_mac_and_windows


@agentic.story(
    priority="P0",
    sign_in="builder_id",
    known_issues="""
        #844 #907 #1584 #2005 #2671 #2927 #3329 #6254 #7965 #9058 #9404 #10742 #11743 #12731 #12745
        #13089 #15572 #16091 #16304 #23654
    """,
)
@linux_mac_and_windows
@agentic.budget(minutes=45)
@agentic.variant(
    "windows-last-call-before-eof",
    change="""
        On Windows, make the last MCP tool call of a session the one right before the server's stdin
        closes (end the session straight after it). The result must still come back.
    """,
    machines=["windows-11"],
    known_issues="#21411",
)
def test_mcp_crew_tools_survive_restarts(tester):
    """Kiro Crew's own tools keep working in chat through restarts, upgrades and odd ports

    As someone whose agent relies on Kiro Crew's own tools (lessons, file sending, schedules,
    monitors), I want those tools to keep acting on the right session when the gateway restarts,
    upgrades or runs on another port, so that a restart never silently breaks my agent.
    """
    tester.play("""
        In a chat, ask the agent to save a lesson (learn_add), send you a small file (file_send),
        and add a one-shot reminder in 10 minutes (cron_add).
    """)
    tester.play("""
        Stop the gateway and start it with --port 9999; ask for another file_send and learn_add.
    """)
    tester.play("""
        Restart the gateway while the agent is calling learn_add; then stop it for two minutes while
        it calls again.
    """)
    tester.play("""
        With MCP sharing off, ask the agent to ask you a question (ask_question) and to start a
        monitor (monitor_start).
    """)
    tester.play("Restart the MCP broker mid-session and send another tool request.")
    tester.play("""
        Upgrade Kiro Crew in place (install the next build over this one), then call a
        session-scoped Crew tool and monitor_start.
    """)
    tester.play("Delete the gateway lock file and start the gateway again.")
    tester.play("""
        Remove the gateway socket path, and in another try kill gatewayd silently; then use the
        session.
    """)
    tester.play("Call a tool while gatewayd is reattaching after a restart.")
    tester.play("After a failed turn, ask the agent to call kiro_cli_logs.")
    tester.play("Ask the agent to call pod_up from a sandboxed session, and debug_processes.")

    tester.check("learn_add, file_send and cron_add each work on the current session.")
    tester.check("On port 9999 file_send and learn_add both work.")
    tester.check("""
        A call during a short restart is retried and succeeds; a longer outage says the gateway is
        down.
    """)
    tester.check("ask_question and monitor_start act on the current session with sharing off.")
    tester.check("Tools still work on the next turn after the broker restart.")
    tester.check("""
        After the upgrade Crew tools work without re-approval, built-ins relaunch from the new
        install, and monitor_start works with no not_derivable error.
    """)
    tester.check("No second daemon starts after the lock file is deleted.")
    tester.check("""
        gatewayd exits by itself with no orphan processes, and the session shows an error rather
        than hanging.
    """)
    tester.check("The call during reattach is answered, not stuck.")
    tester.check("kiro_cli_logs returns a redacted log tail with no transcripts.")
    tester.check("""
        pod_up returns a base_url and token; debug_processes returns a read-only list with owner,
        orphan and cpu_pct.
    """)

    tester.look_for("Process list before and after each restart: orphans, duplicate daemons.")
