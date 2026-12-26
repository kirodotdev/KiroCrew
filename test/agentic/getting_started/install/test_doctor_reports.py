"""Story install-doctor-reports, for an AI tester. It has no gate, so it only reports. ../../README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic


@agentic.story(
    priority="P0",
    sign_in="builder_id",
    preconditions={"machine": "crew-installed"},
    operator_steps=["Approve the sign-in with the test identity when the dashboard asks."],
    known_issues="""
        #24235 #25543 #15654 #19023 #20502 #20816 #22270 #10316 #10674 #22672 #25423 #13188 #583
    """,
)
@agentic.machines("ubuntu-24.04-server", "windows-11")
@agentic.budget(minutes=45)
@agentic.variant(
    "windows-settings-doctor",
    change="""
        Windows desktop app or `kirocrew gateway` with the dashboard serving. Open Settings →
        Doctor. The gateway row must not say "not running" while the dashboard is the thing showing
        it, and any check Doctor could not run must say unknown, not pass or fail.
    """,
    machines=["windows-11"],
    known_issues="#17340 #18138",
)
@agentic.variant(
    "windows-stale-install-state",
    change="""
        Set up a Windows machine the way an old tester's would be: Kiro Crew installed with `pip
        install -e` from a clone whose branch has since been deleted, one MCP server in Settings
        whose command points at a folder that no longer exists, a folder left over from an old MSI
        install under Program Files with its entry still listed in Settings → Apps, and a laptop
        with no page file configured. Run `kirocrew doctor` in PowerShell. Each of the four must be
        flagged by name. Then fix them and leave only the note that an API key is in use: doctor
        must exit 0 with that note alone.
    """,
    machines=["windows-11"],
    known_issues="#4230 #4953 #4698 #2400",
)
@agentic.variant(
    "windows-odd-files",
    change=r"""
        On Windows with a user name or folder that has non-English letters in it (for example
        C:\Users\Zoë), put an agent spec in the data home whose top level is a list instead of an
        object, and an old default agent name in config.json that is no longer offered. Run
        `kirocrew doctor`. It must finish with no crash, name the stale default agent, and print the
        non-English letters correctly in PowerShell 5.1.
    """,
    machines=["windows-11"],
    known_issues="#5316 #5263 #8443",
)
@agentic.variant(
    "kiro-cli-backend-link-broken",
    change="""
        Kiro CLI is installed and signed in, and Settings → Agent backend is set to Kiro CLI. Break
        the link the gateway uses to reach it (rename or remove the `kiro-cli-chat` file that
        `kirocrew doctor` names), then run `kirocrew doctor` and `echo $?`. The Kiro CLI row must be
        red with a reinstall remedy, and doctor must exit non-zero.
    """,
    machines=["ubuntu-24.04-server"],
    preconditions={"machine": "crew-signed-in", "kiro_cli": "signed-in"},
    known_issues="#23235 #31027",
)
@agentic.variant(
    "harness-part-missing",
    change="""
        In Settings choose Claude as the agent harness on a machine where its ACP adapter is not
        installed, then run `kirocrew doctor` and `echo $?`. Doctor must fail and name the missing
        adapter and how to install it. After installing an old version of the adapter, doctor must
        show its version and warn that it is old.
    """,
    machines=["ubuntu-24.04-server"],
    preconditions={"machine": "crew-signed-in"},
    known_issues="#30077 #30444 #31027",
)
@agentic.variant(
    "service-from-source-checkout",
    change="""
        Kiro Crew was built from a clone with the README's "Build from source" steps and `kirocrew
        service install` was run from it. Run `kirocrew doctor`. It must say which install the
        service starts (the path of the program) and warn that this is a source checkout, which
        changes when the user pulls or switches branches.
    """,
    machines=["ubuntu-24.04-server"],
    known_issues="#28517",
)
def test_install_doctor_reports(tester):
    """Run kirocrew doctor on a fresh, a stale and a busy install and judge its report

    As someone whose Kiro Crew misbehaves, I want `kirocrew doctor` to flag what is wrong, stay calm
    about what simply has not happened yet, and give me a bundle I can attach to a report, so that I
    can trust its red marks and fix them without guessing.
    """
    tester.play("""
        Straight after the one-line install, before the gateway has ever been started, run `kirocrew
        doctor` and `echo $?`. Read every row.
    """)
    tester.play("""
        Install Node 22.10.0 with a version manager (for example `nvm install 22.10.0` and `nvm use
        22.10.0`) so it is the first `node` on PATH. Run `kirocrew doctor`, then start the gateway.
    """)
    tester.play("""
        Open the dashboard, sign in, and start two chats. In one, ask for something long ("Write a
        2,000-word story in five parts."). While it runs, run `kirocrew doctor` in a terminal and
        read the ACP Runtimes section and anything about tasks.
    """)
    tester.play("""
        Find the gateway's process id and stop it the rough way with `kill -9` (not `kirocrew
        stop`), so its helper programs keep running. Run `kirocrew doctor` again.
    """)
    tester.play("""
        Put a Markdown agent file in `~/.kiro/agents/` with the same name as one of the crew's own
        agents (copy one of the agent names shown in Settings → Agents). Run `kirocrew doctor`.
    """)
    tester.play("""
        Start the gateway again and keep it running. Paste the one-line install again so the program
        files on disk are replaced, but do not restart anything. Run `kirocrew doctor`.
    """)
    tester.play("""
        In the dashboard create a scheduled job that names one of the agents. Then hand-edit the
        files so that the job names an agent that no longer exists, and put the old stored
        `session-control` value set to false in config.json (the doctor's own text names the key).
        Run `kirocrew doctor`.
    """)
    tester.play("""
        Make the host look like a small cloud image: mount a tmpfs over `/tmp` (`sudo mount -t tmpfs
        tmpfs /tmp`), turn swap off (`sudo swapoff -a`), and run the gateway as a service with a low
        task limit (`kirocrew service install`, then a systemd drop-in with `TasksMax=200`). Run
        `kirocrew doctor`. Do this only on a disposable machine, and undo it afterwards.
    """)
    tester.play("""
        Install again on a clean copy of the host with `--channel insider` (the install guide shows
        the form; on Windows take the insider desktop app) and start the gateway once. With an
        editor add this line at the end of `gateway.log` in the data home: `Authorization: Bearer
        not-a-real-token-0000`. Run `kirocrew doctor --bundle` and unpack the zip into a new folder.
        Run `grep -rc not-a-real-token-0000 <that folder>` and `grep -rc REDACTED <that folder>`
        (`Select-String` on Windows). Say only the counts, and do not quote the bundle.
    """)

    tester.check("""
        On the fresh install the things that have not happened yet (no gateway run, no sign-in, no
        chats, no data) show as skipped or "not yet", not as a red ❌, and the exit code is 0.
    """)
    tester.check("""
        With Node 22.10.0 `kirocrew doctor` flags Node as older than 22.12.0, says what is needed,
        and names how to get it.
    """)
    tester.check("""
        While chats run, the ACP Runtimes section gives the number of runtimes, which chat or bot
        owns each, and its CPU use. A stuck or very long task is listed with how long it has run.
    """)
    tester.check("""
        After `kill -9`, doctor lists the left-over runtime as unowned with its memory use (RSS) and
        how to end it.
    """)
    tester.check("""
        The agent file that shares a name with a crew agent is reported as a shadowing `.md` agent,
        naming both files.
    """)
    tester.check("""
        The program on disk being newer than the running gateway is flagged as "restart needed",
        with the running and the on-disk version side by side.
    """)
    tester.check("""
        Doctor gives one warning for the job that names a missing agent and one for the stale
        session-control value, each naming the job or the key.
    """)
    tester.check("""
        Doctor warns that `/tmp` is on tmpfs, warns that there is no swap, and shows a task-ceiling
        row that reports the low `TasksMax`.
    """)
    tester.check("""
        The report link that the bundle command prints says channel "insider" and the right version.
        The made-up token is in no file of the bundle (every count is 0), and its copy of
        `gateway.log` has the redaction marker.
    """)

    tester.look_for("""
        Whether a row that is red on the fresh install turns up again on the same machine after the
        first sign-in.
    """)
    tester.look_for("Whether the doctor output is readable at 80 columns.")
    tester.look_for("How long `kirocrew doctor` takes with two chats running.")
