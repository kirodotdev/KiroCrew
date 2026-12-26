"""Story mcp-server-health-and-probes, for an AI tester. It has no gate, so it only reports. ../../README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic

from ...presets import linux_and_mac


@agentic.story(
    priority="P1",
    sign_in="builder_id",
    known_issues="#4025 #6099 #6576 #8746 #10049 #10521 #12176 #13953 #18296 #22868 #23089 #23635",
)
@linux_and_mac
@agentic.budget(minutes=40)
def test_mcp_server_health_and_probes(tester):
    """A slow, broken or odd MCP server tells me what is wrong without breaking the rest

    As someone with several MCP servers of mixed quality, I want each server's health, errors and
    tool counts to be reported truthfully and one bad server to stay contained, so that I can fix
    the one that is broken and keep working with the others.
    """
    tester.play("""
        Before the story, run small local test MCP servers: one HTTP server, one that always times
        out, one packaged with Bun, one speaking only protocol 2025-06-18, and one FastMCP server at
        https://<test host>/mcp/.
    """)
    tester.play("Run `kirocrew doctor` in a terminal.")
    tester.play("In MCP Servers, probe the HTTP server, then stop it and press re-probe.")
    tester.play("""
        Add the protocol-2025-06-18 server, the Bun server and the always-timeout server, and probe
        each.
    """)
    tester.play("""
        Add the FastMCP server with the URL ending /mcp (no trailing slash) and probe it.
    """)
    tester.play("Add a remote server with URL http://169.254.169.254/ and probe it.")
    tester.play("""
        On the Kiro CLI harness, add two servers that both offer a tool with the same name and open
        a chat.
    """)
    tester.play("""
        Ask the agent to call a test MCP tool that returns a 4000 px image, then to keep going.
    """)
    tester.play("""
        Ask the agent to spawn a subagent whose agent declares a server that fails to start.
    """)
    tester.play("""
        Run a burst of MCP tool calls at once (ask for 20 file reads in parallel) and keep chatting.
    """)

    tester.check("""
        doctor prints a core and cron tool count per server; on Linux it does not report
        @kirocrew-computer missing.
    """)
    tester.check("""
        After the failed re-probe the row keeps the previous tool list with status error and the
        error text, and the MCP tab card shows that error instead of a tool count.
    """)
    tester.check("""
        The 2025-06-18 server and the Bun server connect; the always-timeout server reads "failing N
        times".
    """)
    tester.check("""
        The FastMCP probe explains "HTTP 307, redirects to https://<host>/mcp/" instead of a bare
        failure.
    """)
    tester.check("The link-local metadata address is refused by the probe.")
    tester.check("""
        A notice names the server that contributed no tools because of the duplicate name.
    """)
    tester.check("The large image does not end the turn; the agent continues.")
    tester.check("The subagent run shows a line naming the server that failed.")
    tester.check("Under heavy load tools slow down but keep answering; none is killed.")

    tester.look_for("""
        Any server shown healthy while its calls fail, or failed while its calls work.
    """)
