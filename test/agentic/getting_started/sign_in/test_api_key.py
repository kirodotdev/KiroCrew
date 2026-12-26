"""Story login-api-key, for an AI tester. It has no gate, so it only reports. ../../README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic


@agentic.story(
    priority="P2",
    sign_in="api_key",
    preconditions={"machine": "crew-installed"},
    operator_steps=["Provide a test KIRO_API_KEY."],
    also={"persona": "admin", "placement": "remote-ssh"},
)
@agentic.machines("remote-linux-ssh")
@agentic.budget(minutes=15)
@agentic.variant(
    "with-kiro-cli",
    change="kiro-cli is installed but not signed in.",
    preconditions={"kiro_cli": "signed-out"},
)
@agentic.variant(
    "key-not-in-process-environment",
    change="""
        Put the test KIRO_API_KEY only in the data home's .env file (not in the shell that starts
        the gateway), run `kirocrew restart` and send "Say hello." The first message must work.
        Then, on the server and as the same user, find the gateway's process number (Main PID in
        `kirocrew service status`) and run this. It says one word and never prints a value:
        `f=/proc/<that number>/environ; if [ -r $f ]; then
        grep -qz '^KIRO_API_KEY=' $f && echo present || echo absent;
        else echo "cannot read"; fi`
        It must say "absent", and the chat must keep working. "cannot read" means a wrong process
        number: find the right one. Never print the environment itself, and write no part of the
        key into a command or the report.
    """,
    known_issues="#3401",
)
def test_login_api_key(tester):
    """Headless server signed in with an API key

    As someone running Kiro Crew unattended on a server, I want to give it a Kiro API key instead of
    an interactive sign-in, so that it keeps working without anyone approving a code.
    """
    tester.play("Find in the docs how to use an API key with Kiro Crew.")
    tester.play("""
        Set it the way the docs say (environment or the data home's .env), restart the gateway, and
        send "Say hello." through the dashboard over an SSH tunnel.
    """)

    tester.check("The docs say whether an API key works with and without kiro-cli installed.")
    tester.check("With the key set as documented, the first message works.")
    tester.check("""
        If the key cannot be used in this setup, the message says why and what to do, instead of
        "not signed in".
    """)

    tester.look_for("""
        Whether the dashboard's sign-in card shows the API key as the active identity.
    """)
