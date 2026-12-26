"""Story login-existing-kiro-cli, for an AI tester. It has no gate, so it only reports. ../../README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic


@agentic.story(
    priority="P1",
    sign_in="kiro_cli",
    preconditions={"machine": "clean", "kiro_cli": "signed-in"},
    operator_steps=[
        "Before the story, sign kiro-cli in with the test identity (`kiro-cli login`).",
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
        Also sign Kiro Crew in with a different test identity, then check which one agents use and
        whether the dashboard says.
    """,
)
@agentic.variant(
    "doctor-agrees",
    change="""
        Kiro CLI is the current release, signed in with Identity Center as in kiro-cli-idc. After
        the first message works, run `kirocrew doctor` and read its Kiro CLI and sign-in rows.
        Doctor must agree with what just happened (Kiro CLI found and signed in), and must never
        tell the user to reinstall or update a Kiro CLI that works.
    """,
    known_issues="#29781",
)
@agentic.variant(
    "token-expired",
    change="""
        Let the Kiro CLI sign-in expire (or run the signed-out `kiro-cli-chat` binary), then send a
        message. The chat must say Kiro CLI needs sign-in, within a few seconds, and must not wait
        for a timeout or retry again and again on a server error.
    """,
    machines=["ubuntu-24.04-min"],
    known_issues="#6141 #1984 #19971",
    also={"tier": "manual"},
)
@agentic.variant(
    "macos-symlink-and-v2-15",
    change="""
        On macOS install Kiro CLI so that `kiro-cli` on PATH is a symbolic link to a binary in
        another folder (the way a tool manager installs it). Choose Kiro CLI as the harness. It must
        be found and recognised as signed in, and turns must work. Repeat with the Kiro CLI 2.15
        release.
    """,
    machines=["macos-arm64"],
    known_issues="#579 #609",
    also={"tier": "manual"},
)
@agentic.variant(
    "doctor-old-kiro-cli-or-bundle",
    change="""
        Run `kirocrew doctor` with an old Kiro CLI, then on a host that has the Kiro Agent engine
        bundle and no Kiro CLI. With the old Kiro CLI doctor must print an `auto-approve:` row and
        the agent spec must still load. On the bundle host it must report the bundle engine and give
        no advice to install Kiro CLI.
    """,
    machines=["ubuntu-24.04-min"],
    known_issues="#12844 #12899 #23617",
    also={"tier": "manual"},
)
def test_login_existing_kiro_cli(tester):
    """I already use Kiro CLI and am signed in

    As someone who already uses Kiro CLI and is signed in to it, I want Kiro Crew to recognise that
    sign-in, so that I do not sign in twice and the dashboard does not tell me I am signed out.
    """
    tester.play("""
        Install Kiro Crew with the README's one-line install (the desktop app on Windows).
    """)
    tester.play("Open the dashboard. Note whether it asks you to sign in.")
    tester.play('Send "Say hello."')
    tester.play("Open Settings → Agent Harness and read the Kiro sign-in card and any banner.")
    tester.play("Sign out of kiro-cli (`kiro-cli logout`) and send another message.")

    tester.check("""
        Kiro Crew uses the existing kiro-cli sign-in, or asks once with a clear reason why it needs
        its own.
    """)
    tester.check("The first message works.")
    tester.check("""
        The sign-in card and any readiness banner agree with what actually happens: no "not signed
        in" or "Kiro not ready" while chats work.
    """)
    tester.check("""
        After `kiro-cli logout`, the next message explains that sign-in is needed and offers a
        sign-in button.
    """)

    tester.look_for("""
        Which account the agents actually ran as, and whether the dashboard shows that account.
    """)
