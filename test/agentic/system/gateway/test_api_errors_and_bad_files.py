"""Story gateway-api-errors-and-bad-files, for an AI tester. It has no gate, so it only reports. ../../README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic


@agentic.story(
    priority="P1",
    sign_in="idc",
    preconditions={"kiro_cli": "signed-in"},
    known_issues="""
        #26010 #25938 #25796 #25787 #23921 #2866 #25555 #5646 #19003 #24148 #24169 #5684 #3073 #5606
        #2227 #4682 #1214
    """,
)
@agentic.machines("ubuntu-24.04-server")
@agentic.budget(minutes=45)
@agentic.variant(
    "webhook-burst-ten",
    change="""
        Fire ten webhooks without a `sessionKey` in the same second. All ten must run and be listed
        on the Schedule page, none answers 409, and gateway.log shows no "duplicate session" line.
    """,
    known_issues="#19003",
)
@agentic.variant(
    "completions-error-with-no-model",
    change="""
        Sign Kiro CLI out of the gateway first (Settings → Sign out), then call `POST
        /v1/chat/completions` with a normal model name, stream and non-stream. The non-stream call
        must answer 502 `turn_failed` with a message that says the crew is not signed in; the stream
        must end with the same error frame and `[DONE]`.
    """,
    known_issues="#25555",
)
def test_gateway_api_errors_and_bad_files(tester):
    """I send the gateway bad requests and leave bad files in its folders, and it answers plainly
    and keeps running

    As a developer who scripts against the gateway and edits its files by hand, I want a bad request
    or a badly encoded file to produce a clear error and nothing worse, so that one typo never takes
    the dashboard down or damages my data.
    """
    tester.play("""
        Start `kirocrew gateway` and open the dashboard. In the browser's network tab find one route
        each that the Schedule page, the Apps page and the Messaging page post a JSON object to.
        From a terminal, with the dashboard session cookie (or the token the docs name) send each of
        them: a JSON list (`[1,2]`), broken JSON (`{"a":`), and an object that holds the integer
        `1e999`. Then request a scheduler slot-detail route with `limit=abc`, `limit=-1` and
        `limit=99999999999`. Print the status code and body of each.
    """)
    tester.play("""
        Call `POST /v1/chat/completions` with a model name that does not exist (or a request that
        makes the turn fail), once with `"stream": false` and once with `"stream": true`, using
        `curl -i -N`. Read the status, the body and the last lines of the stream.
    """)
    tester.play("""
        Set the dashboard language to a non-English one (Settings → Language). Trigger three error
        responses: open a chat id that does not exist, press Save on a form with an invalid value,
        and call a route with the wrong HTTP method. Read the messages and the codes.
    """)
    tester.play("""
        Create two webhooks in the dashboard that do not set a `sessionKey`, and fire both in the
        same second (`curl -X POST <url1> & curl -X POST <url2> & wait`). Open the Schedule page and
        look at the runs.
    """)
    tester.play(r"""
        Copy ~/.kiro first, and put the copy back at the end. Stop the gateway. Save
        ~/.kiro/settings/mcp.json (or the mcp.json file that Settings → MCP shows the path of) in
        latin-1 with the word "café" written with the single byte 0xE9; do the same for a theme file
        if Settings → Appearance offers one. Put a non-UTF-8 file into ~/.kiro/agents (for example
        `printf '\xe9\xff' > ~/.kiro/agents/broken.json`). Put a stray file named `stray.txt` at the
        top of the folder the login flow stages its credentials in (look for the auth-staging folder
        in ~/.kiro/crew), and put a number written as `NaN` and another as `Infinity` into one
        telemetry shard file in the data folder. Start the gateway.
    """)
    tester.play("""
        In the dashboard open the MCP page, the Agents page, Appearance and the Telemetry page, then
        open the sign-in screen from Settings.
    """)
    tester.play("""
        Make a change that must fail half-way: restore a data snapshot or replace a folder of crons
        (Schedule → Import, "replace") with a file that has one unreadable entry, and note the
        checksum of the jobs file before. Then merge a crons file that is not valid JSON into the
        existing jobs. Compare the checksum afterwards.
    """)
    tester.play("""
        Stop and restart the gateway detached (the way the service or background mode starts it),
        send a request with the header `Authorization: Bearer test-token-123456` and a request whose
        URL holds `?token=test-token-123456`, cause one error that prints a multi-line
        traceback-style message, and open ~/.kiro/crew/gateway.log.
    """)

    tester.check("""
        A JSON list is answered with 400 and the code `body_not_object`, broken JSON with 400 and
        `invalid_json`, `1e999` with 400, and a bad `limit` with 400 and a message that names
        `limit`; none returns 500 or prints a traceback, and the gateway keeps serving.
    """)
    tester.check("""
        The non-stream request answers 502 with the code `turn_failed`; the stream request ends with
        an error frame followed by `data: [DONE]`, never a hung connection or a bare disconnect.
    """)
    tester.check("""
        The error messages are in the chosen language, each carries a stable code, and none shows a
        file path, SQL text or a stack frame.
    """)
    tester.check("""
        Both webhooks run and show as two separate runs; neither answers 409 and neither run is
        lost.
    """)
    tester.check("""
        The gateway binds and the dashboard opens within 10 s despite the latin-1, non-UTF-8, stray
        and NaN files, and sign-in still works with the stray file in the staging folder.
    """)
    tester.check("""
        The MCP, Agents and Appearance pages load; the unreadable file is skipped or shown empty,
        with a log line that names the file, and no page shows a traceback.
    """)
    tester.check("""
        The Telemetry page loads and shows every other shard; the poisoned one is skipped or its bad
        numbers are treated as missing.
    """)
    tester.check("""
        After the failed replace the jobs file is byte-identical to before (checksums match); the
        invalid merge is refused with a message saying what is wrong with the file, and the existing
        jobs are unchanged.
    """)
    tester.check("""
        In gateway.log each message is one line (the multi-line message is not split into several
        log entries), and the Bearer value and the `token=` value appear as redacted, not in clear
        text.
    """)

    tester.look_for("""
        Whether the same bad body gets the same error code on the dashboard, apps and messaging
        routes.
    """)
    tester.look_for("How long the gateway takes to bind with the bad files in place.")
    tester.look_for("""
        Any message that tells the user to delete a file they have not been told is safe to delete.
    """)
