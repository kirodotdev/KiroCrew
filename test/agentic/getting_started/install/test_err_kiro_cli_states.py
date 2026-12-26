"""Story err-kiro-cli-states, for an AI tester. It has no gate, so it only reports. ../../README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic


@agentic.story(
    priority="P1",
    sign_in="builder_id",
    preconditions={"machine": "clean", "kiro_cli": "too-old"},
    operator_steps=["Approve a sign-in with the test identity, if asked."],
    variants_only=True,
    also={"tier": "nightly"},
)
@agentic.machines("macos-arm64", "ubuntu-24.04-min", "windows-11")
@agentic.budget(minutes=15)
@agentic.variant(
    "too-old",
    change="""
        An old Kiro CLI is the first `kiro-cli` on PATH. Kiro Crew runs without it, so nothing may
        warn about its age or ask to update it.
    """,
)
@agentic.variant(
    "stored-pick-binary-missing",
    change="""
        Kiro CLI is not installed, but a setting of Kiro Crew names it: after the sign-in on the
        setup screen and before the first message, run `kirocrew config set agent.acp_backend kiro`
        and reload the dashboard. Chats must run on Kiro Agent all the same. One dialog must say
        that Kiro Crew runs without Kiro CLI, and after "Got it" it must not come back, not even in
        another browser.
    """,
    preconditions={"kiro_cli": "absent"},
)
@agentic.variant(
    "signed-in-vault-empty",
    change="""
        Kiro CLI is signed in; Kiro Crew's own sign-in is empty. Kiro Crew does not use the sign-in
        of Kiro CLI, so the card must ask for one of its own. On the setup screen choose Set up
        later, read the card in Settings → Kiro account, and send a message. Then sign in on that
        card, read it again and send another message. The card and the chats must agree: before that
        sign-in no chat runs and the card says so, and after it chats run and the card must not say
        signed out.
    """,
    preconditions={"kiro_cli": "signed-in"},
    known_issues="#27049",
)
@agentic.variant(
    "slow-to-answer",
    change="""
        A current Kiro CLI is installed and signed in, but it is slow to answer (stand in for a busy
        laptop or a first-launch antivirus scan by putting a wrapper ahead of it on PATH that waits
        20 s before running the real binary). Kiro Crew runs without Kiro CLI, so neither the setup
        screen, nor `kirocrew doctor`, nor the first reply may wait for those 20 seconds. When one
        of them is slow, look in a terminal at that moment whether a kiro-cli is running: only then
        did it wait for Kiro CLI. Nothing may say that Kiro CLI is missing or took too long, or ask
        for a sign-in to Kiro CLI.
    """,
    preconditions={"kiro_cli": "signed-in"},
    known_issues="#29796",
)
@agentic.variant(
    "updated-while-running",
    change="""
        Kiro CLI is installed and signed in. After the first reply, leave Kiro Crew running and
        update Kiro CLI the way its own update command does (the old binary is replaced or moved
        while the gateway still runs), then send "Say hello." in the same chat and in a new one.
        Both must answer, and nothing may name Kiro CLI or ask to reconnect.
    """,
    machines=["windows-11", "macos-arm64"],
    preconditions={"kiro_cli": "signed-in"},
    known_issues="#16343",
)
@agentic.variant(
    "built-in-agent-asked-for",
    change="""
        In a chat type `/agent kiro_default`, the name of an agent that only Kiro CLI has, and send
        "Say hello." The chat must say that this agent is built into Kiro CLI and name Kiro Crew's
        own agent to pick instead. Pick that one and send "Say hello." again: it must answer.
    """,
    machines=["ubuntu-24.04-min"],
    preconditions={"kiro_cli": "absent"},
    known_issues="#7284",
    also={"tier": "manual"},
)
def test_err_kiro_cli_states(tester):
    """Kiro CLI is old, missing, or signed in differently

    As someone who already has some version of Kiro CLI on my machine, I want Kiro Crew to run
    without it and to say plainly which sign-in it uses, so that I do not get blocked by a tool I do
    not need.
    """
    tester.play("Set up Kiro CLI the way the variant names before the story starts.")
    tester.play("""
        Install Kiro Crew with the README's one-line install (the desktop app on Windows) and open
        the dashboard. If the installer prints a NOTE that agents cannot run here yet, use the
        command that the NOTE names first. On Windows call the `kirocrew.cmd` that the Windows
        install guide names wherever a variant says `kirocrew`.
    """)
    tester.play('Follow what the setup screen says until you can send "Say hello."')

    tester.check("""
        An old, missing or slow Kiro CLI does not block the user: after the sign-in to Kiro Crew,
        "Say hello." gets a reply.
    """)
    tester.check("""
        No screen asks to install, to update or to sign in to Kiro CLI.
    """)
    tester.check("""
        The setup screen, the sign-in card and the actual behaviour agree on which sign-in agents
        use.
    """)

    tester.look_for("""
        The commands that the setup screen shows, if any, and whether they work on this OS.
    """)
