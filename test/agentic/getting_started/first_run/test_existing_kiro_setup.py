"""Story firstrun-existing-kiro-setup, for an AI tester. It has no gate, so it only reports. ../../README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic

from ...presets import linux_mac_and_windows


@agentic.story(
    priority="P1",
    sign_in="kiro_cli",
    preconditions={"machine": "clean", "kiro_cli": "signed-in"},
    operator_steps=["Sign Kiro CLI in with the test identity before the story."],
    known_issues="#26141 #22169",
    also={"tier": "nightly"},
)
@linux_mac_and_windows
@agentic.budget(minutes=30)
@agentic.variant(
    "slow-mcp-server",
    change="""
        Add a second MCP server whose command waits 90 s before it answers (a stand-in for a server
        that downloads its package on first start). The first reply must not wait for it.
    """,
    known_issues="#26141",
)
@agentic.variant(
    "broken-mcp-server",
    change="""
        Add a second MCP server whose command does not exist on this machine (for example a package
        name with a typo). The first chat must still answer, and the MCP page must say that server
        could not start and why.
    """,
    known_issues="#26379",
)
@agentic.variant(
    "unreadable-mcp-settings",
    change="""
        ~/.kiro/settings/mcp.json has a JSON syntax error (one missing comma), as after a hand edit.
        The user must be told which file is wrong and where, and the first chat must still answer
        without its servers.
    """,
    known_issues="#22169",
)
@agentic.variant(
    "mcp-settings-with-bom",
    change="""
        ~/.kiro/settings/mcp.json was saved by Notepad with a UTF-8 byte order mark at the start,
        the way Windows editors often save it. It must be read as valid, or the message must say
        exactly that.
    """,
    machines=["windows-11"],
    known_issues="#13616",
)
@agentic.variant(
    "large-steering-set",
    change="""
        The project folder the user picks at first run has 40 steering files in .kiro/steering,
        about 200 KB in all. The first chat must still answer within 60 s, or say before sending
        that the steering is too large and what it will leave out.
    """,
    known_issues="#3026",
)
@agentic.variant(
    "chat-and-session-mcp-views",
    change="""
        Keep the broken-mcp-server set-up. After the first reply, open the chat's MCP list (the MCP
        control next to the composer) and the session's MCP view, and compare them with the MCP page
        in Settings. In the chat MCP list a server that is configured but not connected must never
        be marked green, and the session MCP view must give each server ready, failed or awaiting
        sign-in, with a reason.
    """,
    known_issues="#7366 #13473",
    also={"tier": "manual"},
)
@agentic.variant(
    "stalled-and-unreachable-servers",
    change="""
        Add a local MCP server whose command starts but never answers initialize, and a remote
        server whose URL cannot be reached. Open a new session. The session must open; the stalled
        server must be absent from the session MCP report, and the unreachable remote must be listed
        as failed with a reason. A message naming a server appears only if starting the session
        itself runs out of time (about 90 s).
    """,
    known_issues="#4242",
    also={"tier": "manual"},
)
@agentic.variant(
    "missing-command-search-path",
    change="""
        Give one server a command that is not installed anywhere on the PATH, and set a second
        server's consent to off in the MCP page. Open the MCP page and wait for a probe. The bad
        command must be warned about once (not on every probe), with an error that lists the folders
        searched; the consent-off server must never be started by any probe. Then put the program in
        a folder and add that folder to the command search path setting the error names: the server
        must now be found.
    """,
    known_issues="#713 #1484 #4954 #5084",
    also={"tier": "manual"},
)
@agentic.variant(
    "mcp-settings-utf16-latin1",
    change="""
        Save ~/.kiro/settings/mcp.json as UTF-16, the way some Windows editors do. Open the
        dashboard: the pages must load, and the message must name UTF-16 and say to save the file as
        UTF-8. Then save it as Latin-1 with an accented letter in a server's description: the page
        must still load and say the same.
    """,
    known_issues="#24148 #24572",
    also={"tier": "manual"},
)
def test_firstrun_existing_kiro_setup(tester):
    """My first chat uses the Kiro setup I already have (MCP servers, steering, custom agents)

    As someone who already uses Kiro in the terminal or the IDE, with MCP servers, steering files
    and a custom agent of my own, I want Kiro Crew's first chat to pick that setup up as it is, so
    that I do not rebuild it and one slow or broken server of mine does not break my first chat.
    """
    tester.play("""
        Before the story, give the user a small, synthetic Kiro setup with no real credentials - in
        ~/.kiro/settings/mcp.json one local MCP server that answers at once (for example the
        reference filesystem server limited to the home folder), in ~/.kiro/steering one short
        steering file that says "Always end your answer with the word Ahoy.", and in ~/.kiro/agents
        one custom agent that uses that server. Then set up the condition the variant names.
    """)
    tester.play("""
        Install Kiro Crew the README way for this OS and open the dashboard. Go through the
        first-run screens with the defaults, reading what they say about the Kiro setup they found.
    """)
    tester.play("""
        Send the first message, "Say hello and list the MCP servers you can use.", and time it from
        pressing Send to the first word of the reply.
    """)
    tester.play('Ask "What files are in my home folder?" so the agent has to use the MCP server.')
    tester.play("Open the MCP page in Settings and read what it says about each server.")
    tester.play("""
        Start a chat with the custom agent (wherever the dashboard lists agents) and send "Say
        hello."
    """)

    tester.check("""
        Kiro Crew uses the existing MCP servers, steering and custom agent without an import step or
        a copy, or the first-run screen says plainly what it will and will not use.
    """)
    tester.check("""
        The first reply arrives within 60 s, follows the steering file, and names the MCP server.
    """)
    tester.check("""
        A server that is slow, broken or unreadable never fails or holds up the whole first chat.
        The chat answers without it and says, in plain words, which server is missing and where to
        fix it (rubric M1, M2).
    """)
    tester.check("""
        The MCP page shows each server's real state (running, starting, failed with its reason) and
        never shows a healthy server as failed (rubric M7).
    """)
    tester.check("""
        No message names an internal component ("managed MCP", "KAS", "readiness") or shows a raw
        traceback (rubric M4).
    """)
    tester.check("""
        Nothing in the user's own ~/.kiro files is rewritten, renamed or duplicated by the first
        run.
    """)

    tester.look_for("""
        Seconds from Send to the first word of the first reply, against the same story with no MCP
        servers at all.
    """)
    tester.look_for("""
        Files Kiro Crew adds next to the user's own agents in ~/.kiro/agents, and whether they are
        named so the user can tell them apart.
    """)
    tester.look_for("""
        Whether the dashboard and Kiro CLI agree on which agent and which MCP servers are in use.
    """)
