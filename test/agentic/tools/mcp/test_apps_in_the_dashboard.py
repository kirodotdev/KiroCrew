"""Story mcp-apps-in-the-dashboard, for an AI tester. It has no gate, so it only reports. ../../README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic

from ...presets import linux_and_mac


@agentic.story(
    priority="P1",
    sign_in="builder_id",
    known_issues="#761 #958 #2191 #2632 #2823 #10364 #10404 #12493 #17260 #20143 #22965",
)
@linux_and_mac
@agentic.budget(minutes=35)
def test_mcp_apps_in_the_dashboard(tester):
    """Interactive MCP Apps render in the dashboard and keep app-only tools away from the agent

    As someone using MCP servers that ship their own interactive UI, I want those MCP Apps to render
    in the dashboard, follow its theme, and keep their app-only tools to themselves, so that the UI
    works and the agent only sees tools meant for it.
    """
    tester.play("""
        Before the story run a test MCP server with an MCP App UI, one app-only tool (visibility
        ["app"]), and a second MCP App that draws with WebGL in a blob worker.
    """)
    tester.play("""
        Ask the agent to show the MCP App; make it full screen; switch the dashboard to the light
        theme while it is open.
    """)
    tester.play("Turn on dashboard.mcp_app_panel and open both apps.")
    tester.play("""
        Ask the agent which tools it has, then press the app-only tool's button inside the app.
    """)
    tester.play("Open the WebGL MCP App.")
    tester.play("""
        Install a staged Crew app that ships a stdio MCP server, open a chat and list its tools.
    """)
    tester.play("""
        In the desktop app, start an app whose MCP wrapper calls a command-line tool that is only on
        your shell's PATH.
    """)
    tester.play("""
        Have an app agent call an MCP tool that is not in the app's permissions.mcpTools.
    """)

    tester.check("""
        The MCP App is interactive, takes the host theme and restyles when the theme changes.
    """)
    tester.check("With the panel on, apps dock in the app tab with distinct tab titles.")
    tester.check("The app-only tool is not in the agent's tool list but works from the app's UI.")
    tester.check("The WebGL app renders.")
    tester.check("The staged app's tools appear, with no ModuleNotFoundError.")
    tester.check("The desktop-launched app starts (no rc=127 from a missing PATH).")
    tester.check("The call outside permissions.mcpTools is refused.")

    tester.look_for("""
        Console errors in the app frame, and any app UI that reaches outside its sandbox.
    """)
