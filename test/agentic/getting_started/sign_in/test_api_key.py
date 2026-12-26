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
        the gateway), restart the gateway and send "Say hello." The first message must work. Then,
        on the server, find the gateway's process number and read its environment with `cat
        /proc/<that number>/environ` (as the same user): the key must not appear in it, and the chat
        must keep working.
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
