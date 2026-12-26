"""Story mcp-config-file-edge-cases, for an AI tester. It has no gate, so it only reports. ../../README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic

from ...presets import linux_mac_and_windows


@agentic.story(
    priority="P0",
    sign_in="builder_id",
    known_issues="""
        #3685 #4681 #5264 #8110 #9249 #13135 #13332 #14659 #15627 #15672 #18132 #18612 #19946 #19985
        #20364 #24002 #24601 #24925
    """,
)
@linux_mac_and_windows
@agentic.budget(minutes=50)
@agentic.variant(
    "agent-spec-without-global-mcp",
    change="""
        Make a custom agent whose spec sets includeMcpJson: false and chat with it. None of the
        servers from the global settings mcp.json may be mounted in that chat.
    """,
    known_issues="#21635",
)
@agentic.variant(
    "template-with-empty-url",
    change="""
        Create Bots from a template whose stdio server has url: "". The Capabilities page for those
        Bots must load.
    """,
    known_issues="#21204",
)
@agentic.variant(
    "windows-awkward-args",
    change=r"""
        On Windows, give a server args containing a | character, a unicode word, a space, and a path
        under C:\Program Files. Start a chat that uses it: the server must launch with every arg
        intact.
    """,
    machines=["windows-11"],
    known_issues="#10325 #11169 #11612",
)
def test_mcp_config_file_edge_cases(tester):
    """My hand-written mcp.json with comments, variables, secrets and disabled servers just works

    As someone who keeps my MCP servers in ~/.kiro/settings/mcp.json and edits it by hand, I want
    empty files, comments, variables, secret references and disabled servers to behave as the docs
    say, so that a small edit never breaks my chat or leaks a secret.
    """
    tester.play("""
        Before the story, copy ~/.kiro/settings/mcp.json, to put it back at the end. Then make
        ~/.kiro/settings/mcp.json an empty file (then one with only spaces) and start a new chat.
    """)
    tester.play("""
        Write a server whose stdio args include ${HOME}/x and whose env has FOO=bar, start a chat,
        then change FOO in the dashboard's env editor and press Rebuild.
    """)
    tester.play("""
        Add a // comment line to mcp.json, reload the MCP page, then try to edit any server from the
        page.
    """)
    tester.play("""
        Add a remote server with header Authorization: Bearer ${env:TOKEN}, with TOKEN set in the
        gateway's environment to the test server's token, and open a chat.
    """)
    tester.play("""
        Store a secret named NAME in the Crew vault and give a server env FOO=secret://NAME; start a
        chat that uses it and read the gateway log.
    """)
    tester.play("""
        Give a second server env BAR=secret://does-not-exist and start it through a launch path that
        is not the gateway (for example the Kiro CLI on the same files).
    """)
    tester.play("""
        Set "disabled": true on one server and start a session on each installed harness (Claude,
        Codex, opencode, goose), then open Connections.
    """)
    tester.play("""
        Change one server's command and reopen its tool list; then change only a ${VAR} value it
        uses.
    """)
    tester.play("Open the MCP page and read the chip beside a server that has env keys.")
    tester.play("""
        Give a managed server a custom timeout, then do a clean rebuild of the agent and read the
        timeout again.
    """)
    tester.play("""
        With sharing on, make mcp.json invalid for a few seconds (delete a brace) and then fix it.
    """)
    tester.play("""
        Add a stdio server with "x-kirocrew-session-label": true and open two sessions on the Kiro
        CLI harness.
    """)

    tester.check("""
        An empty or whitespace-only mcp.json does not stop the chat; it starts with no servers from
        that file.
    """)
    tester.check("""
        The ${HOME} arg is expanded to the real path, and the env edit reaches the agent after
        Rebuild.
    """)
    tester.check("""
        Servers still load with the comment in the file, and the page refuses to rewrite the file
        instead of dropping the comment.
    """)
    tester.check("The ${env:TOKEN} header server connects (no 401).")
    tester.check("""
        The secret:// server gets the real value, the log shows it redacted, and the row reads "Not
        probed" or gateway-routed rather than an error.
    """)
    tester.check("""
        The unknown secret:// server is refused or muted, and is never started with the literal
        secret:// text.
    """)
    tester.check("""
        The disabled server never mounts on any harness, and Connections shows it greyed as
        "Disabled in config".
    """)
    tester.check("""
        A command change gives a fresh tool list; a ${VAR}-only change does not ask for re-approval.
    """)
    tester.check("""
        The env chip states the rewriter's decision in words, for example "per session".
    """)
    tester.check("The custom timeout is kept after the clean rebuild.")
    tester.check("""
        Servers that were pooled before the brief corruption are still pooled after the fix.
    """)
    tester.check("Each session's server process gets its own KIROCREW_SESSION_LABEL value.")

    tester.look_for("Any secret value printed in a log, a page or a chat.")
    tester.look_for("Any edit of the user's own mcp.json that the user did not make.")
