"""Story mcp-oauth-and-elicitation, for an AI tester. It has no gate, so it only reports. ../../README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic

from ...presets import linux_and_mac


@agentic.story(
    priority="P1",
    sign_in="builder_id",
    operator_steps=[
        """
        Before the story, start a small MCP server of your own on this machine (it listens on
        127.0.0.1 only) with a 40-second start delay, as a slow npx server starts, and give the
        agent its address. It signs in through an OAuth provider of yours (your test provider) that
        registers a client for each sign-in and is on no list of known providers. Never give the
        agent a user name, password or code.
        """,
        """
        When the test provider's sign-in page opens, the operator signs in as a test user. The agent
        never types a user name, password or code.
        """,
    ],
    known_issues="""
        #1328 #2674 #3119 #4007 #4172 #6357 #7739 #8126 #8464 #18664 #20905 #23271 #23291 #23870
        #23973
    """,
)
@linux_and_mac
@agentic.budget(minutes=45)
@agentic.variant(
    "kas-unauthorized-remote",
    change="""
        Use the KAS backend. Add the test server as a remote OAuth server and open a chat before
        signing in: the sign-in link shown must work.
    """,
    known_issues="#14842",
)
@agentic.variant(
    "kas-sign-in-persists",
    change="""
        On KAS with default settings, sign in to the test server as a remote OAuth server, then open
        a new session: it must not ask again. Set agent.kas_persist_mcp_sign_in to false and repeat:
        it must ask again. On an install upgraded from a version that stored the old default false,
        the value is moved to true once.
    """,
    known_issues="#22625 #28630",
)
@agentic.variant(
    "kiro-engine-elicitation",
    change="""
        Set agent.acp_backend to kiro and ask for the test server's ask tool again. By design the
        kiro-cli engine answers the server with -32601 itself and no card reaches Crew; the chat
        must not hang.
    """,
    known_issues="#23870",
)
@agentic.variant(
    "kas-static-bearer-and-plain-http",
    change="""
        On KAS, add a remote https server with a static Authorization: Bearer header, and a second
        remote on plain http:// to another host. Both must connect through Crew's local bridge with
        no OAuth prompt. Then set agent.kas_refuse_plain_http_mcp_headers to true and open a new
        session: the plain-http server must be named in the session notice instead.
    """,
    known_issues="#28615 #30643 #31064",
)
@agentic.variant(
    "phone-callback-paste",
    change="""
        From a phone browser on the dashboard, start an MCP OAuth sign-in, and paste the callback
        address without http://. It must be accepted. Start two flows: only the newest banner stays.
    """,
    machines=["ubuntu-24.04-desktop"],
    known_issues="#7409 #7639",
)
def test_mcp_oauth_and_elicitation(tester):
    """Sign in to an MCP server that needs OAuth, and answer a server that asks me a question

    As someone using hosted MCP servers that need me to sign in, I want the sign-in to be a clear,
    clickable step that survives new sessions, and a server's questions to reach me as a card, so
    that I connect once and never wonder why a tool is silent.
    """
    tester.play("""
        Before the story, have the local test MCP server ready. It stands in for the three test MCP
        servers this story needs: a slow npx server that needs OAuth (its start delay), a server
        with dynamic client registration (the test provider registers a client when none is given),
        and a remote OAuth server whose identity provider is not on the known list (the test
        provider).
    """)
    tester.play("Add the test server under the name oauth-slow and start a session at once.")
    tester.play("""
        In Connections → MCP Servers add it as a user-added OAuth server under the name oauth-user
        and press its Sign in.
    """)
    tester.play("""
        Add it under the name oauth-dcr with no client id (the dynamic-registration server) and
        press Authorize.
    """)
    tester.play("""
        Probe the server whose identity provider is not listed (the test server, whose provider is
        the test one).
    """)
    tester.play("""
        Start an OAuth sign-in, then end its agent process (kill the ACP child) and click the
        banner.
    """)
    tester.play("""
        Ask the agent to use the test server's ask tool, which elicits input (asks the user a
        question) as a form, answer the card; then repeat and close the card with its corner X. Then
        ask for it as a link (url mode), open the page it gives and press Done.
    """)

    tester.check("""
        The OAuth banner appears, the session starts before sign-in (no 30 s timeout), and the
        banner's link is complete and clickable.
    """)
    tester.check("""
        Sign in is shown for the user-added server and opens the real consent page; sign-in
        completes.
    """)
    tester.check("""
        The authorize URL of the dynamic-registration server opens, and the provider registers a
        client for it with no client id typed by the user.
    """)
    tester.check("""
        The unlisted provider reads "Not verified", not 401, and the banner names the host and
        oauth_endpoints.json.
    """)
    tester.check("""
        After the process is killed the banner says the sign-in expired and has no Authorize link.
    """)
    tester.check("""
        On the default backend the elicitation card appears and the answer reaches the server;
        closing with X sends cancel (not decline) and the row says "Not answered".
    """)
    tester.check("""
        The link-mode question opens the server's page, and pressing Done there reaches the server
        as an answer.
    """)

    tester.look_for("""
        Any OAuth token, code or client secret shown on a page or in a log (as
        mcp-oauth-no-secrets-shown checks). Report where, never the value.
    """)
