"""Story login-existing-kiro-cli, for an AI tester. It has no gate, so it only reports. ../../README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic


@agentic.story(
    priority="P1",
    sign_in="builder_id",
    preconditions={"machine": "clean", "kiro_cli": "signed-in"},
    operator_steps=[
        "Before the story, sign kiro-cli in with the test identity (`kiro-cli login`).",
        "Approve Kiro Crew's own sign-in with the test identity when the dashboard asks for it.",
    ],
    known_issues="#27049 #21957",
    also={"tier": "nightly"},
)
@agentic.machines("macos-arm64", "ubuntu-24.04-min", "windows-11")
@agentic.budget(minutes=20)
@agentic.variant(
    "kiro-cli-idc",
    change="""
        kiro-cli was signed in with Identity Center (`kiro-cli login --license pro
        --identity-provider … --use-device-flow`).
    """,
)
@agentic.variant(
    "crew-signed-in-too",
    change="""
        Sign Kiro Crew in with a different test identity than Kiro CLI. The agents must run as the
        identity that Kiro Crew signed in with, and Settings → Kiro account must show that one.
    """,
)
@agentic.variant(
    "doctor-agrees",
    change="""
        Kiro CLI is the current release, signed in with Identity Center as in kiro-cli-idc. After
        the first message works, run `kirocrew doctor` and read its Kiro CLI and sign-in rows.
        Doctor must agree with what just happened (Kiro CLI is there, and Kiro Crew is signed in
        through its own sign-in), and must never tell the user to sign in to, reinstall or update a
        Kiro CLI that works.
    """,
    known_issues="#29781",
)
@agentic.variant(
    "token-expired",
    change="""
        Let the Kiro CLI sign-in end before Kiro Crew is installed (`kiro-cli logout` stands in for
        one that ran out). Open the dashboard, choose "Set up later", and send a message without
        signing in. A line above the message box must say before the send that a sign-in is needed.
        After the send the chat must say it too, with a "Sign in" button (note how many seconds that
        takes), and must not wait for a timeout, retry again and again on a server error, or ask for
        anything in Kiro CLI. Then sign in with that button and go on with the next steps.
    """,
    machines=["ubuntu-24.04-min"],
    known_issues="#6141 #1984 #19971",
    also={"tier": "manual"},
)
@agentic.variant(
    "macos-symlink-and-v2-15",
    change="""
        On macOS install Kiro CLI so that `kiro-cli` on PATH is a symbolic link to a binary in
        another folder (the way a tool manager installs it). Kiro Crew runs its own engine, so this
        must change nothing: Settings → Agent Harness offers no Kiro CLI, turns work, and
        `kirocrew doctor` asks for nothing to be done in Kiro CLI. Repeat with the Kiro CLI 2.15
        release.
    """,
    machines=["macos-arm64"],
    known_issues="#579 #609",
    also={"tier": "manual"},
)
@agentic.variant(
    "doctor-old-kiro-cli-or-bundle",
    change="""
        Run `kirocrew doctor` on a host with an old Kiro CLI, then on a host with no Kiro CLI. On
        both, its KAS backend section must report Kiro Crew's own engine (a `bundle:` row and an
        `auto-approve:` row), and the agent spec must still load. It must not ask to update the old
        Kiro CLI, and without one it must say that Kiro CLI is not needed and not advise to install
        it.
    """,
    machines=["ubuntu-24.04-min"],
    known_issues="#12844 #12899 #23617",
    also={"tier": "manual"},
)
def test_login_existing_kiro_cli(tester):
    """I already use Kiro CLI and am signed in

    As someone who already uses Kiro CLI and is signed in to it, I want Kiro Crew to ask me once for
    a sign-in of its own and to keep it whatever I do in Kiro CLI, so that the dashboard never tells
    me something other than what my chats do.
    """
    tester.play("""
        Install Kiro Crew with the README's one-line install (the desktop app on Windows). If the
        installer prints a NOTE that agents cannot run here yet, use the command that the NOTE names
        first. On Windows call the `kirocrew.cmd` that the Windows install guide names wherever a
        variant says `kirocrew`.
    """)
    tester.play("""
        Open the dashboard. Note whether it asks you to sign in, and how often. If it does, sign in
        there.
    """)
    tester.play('Send "Say hello."')
    tester.play("Open Settings → Kiro account and read the sign-in card and any banner.")
    tester.play("Sign out of kiro-cli (`kiro-cli logout`) and send another message.")

    tester.check("""
        Kiro Crew does not use the sign-in of Kiro CLI. It asks once for a sign-in of its own, and
        it asks for nothing to be done in Kiro CLI.
    """)
    tester.check("The first message works once Kiro Crew is signed in.")
    tester.check("""
        The sign-in card and any readiness banner agree with what actually happens: no "not signed
        in" or "Kiro not ready" while chats work.
    """)
    tester.check("""
        `kiro-cli logout` changes nothing in Kiro Crew: the next message is answered, and nothing
        asks for a sign-in.
    """)

    tester.look_for("""
        Which account the agents actually ran as, and whether the dashboard shows that account.
    """)
