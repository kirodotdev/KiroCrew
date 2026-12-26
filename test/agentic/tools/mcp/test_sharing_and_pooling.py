"""Story mcp-sharing-and-pooling, for an AI tester. It has no gate, so it only reports. ../../README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic

from ...presets import linux_mac_and_windows


@agentic.story(
    priority="P1",
    sign_in="builder_id",
    known_issues="""
        #665 #945 #1042 #2293 #2337 #2433 #3960 #4295 #4460 #4470 #4591 #16111 #17152 #19661 #19905
        #24672 #24933 #29508
    """,
)
@linux_mac_and_windows
@agentic.budget(minutes=40)
@agentic.variant(
    "windows-stopped-broker",
    change="""
        On Windows, stop the MCP broker, then start a session that uses a stubbed server. Its tools
        must still be listed.
    """,
    machines=["windows-11"],
    known_issues="#9902",
)
def test_mcp_sharing_and_pooling(tester):
    """Shared MCP servers run once for all my sessions and restart cleanly

    As someone running many chats at once, I want shareable MCP servers to run as one pooled process
    with a clear footprint and switches that say when they apply, so that my machine is not full of
    duplicate servers and a restart leaves nothing behind.
    """
    tester.play("""
        Open Customize → Connections → MCP Servers → MCP Management, turn sharing on, and open three
        chats that use the same server. Then open the old link /settings/developer/mcp-pool.
    """)
    tester.play("Restart Kiro Crew from the dashboard and watch the server processes.")
    tester.play("Approve a server started with a long --skill-paths argument in two sessions.")
    tester.play("Add a server to an agent spec and resume an old session of that agent.")
    tester.play("With creds-agent present, press Enable all shareable in MCP Management.")
    tester.play("Run the Sharing assessment and measure one server.")
    tester.play("Toggle one server's stub switch.")
    tester.play("Toggle pool and stub on an app's server (a row named <app>:<server>).")
    tester.play("Leave an unsaved edit on the MCP Servers list and open MCP Management.")

    tester.check("""
        One backend runs per poolable server and the footprint is shown; the old link redirects to
        the MCP Management section.
    """)
    tester.check("The restart drains the pool cleanly with no leftover server processes.")
    tester.check("The long-argument server runs as one pooled backend for both sessions.")
    tester.check("""
        The spec server is available in the resumed session, with no duplicate pooled processes.
    """)
    tester.check("""
        Enable all shareable sends one stub request per server, each with its own launch; the result
        names enabled and skipped servers; creds-agent is not pooled or stubbed; there is no
        separate MCP Apps switch.
    """)
    tester.check("The assessment verdict is saved, and the counter counts only measured servers.")
    tester.check("""
        The stub toggle saves and says it "applies on next start"; the broker is not restarted.
    """)
    tester.check("The app server toggle succeeds (no 400).")
    tester.check("""
        With unsaved edits, the "Ask the agent" hand-offs are withheld with a note saying how to get
        them back.
    """)

    tester.look_for("Process count per server before and after each step.")
