"""Story security-sandbox-availability, for an AI tester. It has no gate, so it only reports. README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic


@agentic.story(
    priority="P1",
    sign_in="any",
    preconditions={"machine": "crew-installed"},
    operator_steps=[
        """
        Use a disposable machine and a disposable user. Do the sign-in the crew asks for with the
        test identity.
        """,
        """
        Give the tester a small Node project at ~/projects/node-demo with a package.json that lists
        one small, well-known dependency.
        """,
        """
        For the governance step, have the operator write a security_policy.json that sets
        sandbox.min_level.
        """,
        """
        For the busy-folder step, the tester makes the /tmp folder busy as described. Nothing
        outside /tmp is touched.
        """,
    ],
    known_issues="#3168 #6605 #1339 #4197 #4870 #1138 #1210 #1653 #1668 #8478 #31913",
)
@agentic.machines("ubuntu-24.04-server")
@agentic.budget(minutes=50)
@agentic.variant(
    "sandbox-cannot-start",
    change="""
        On a host where stock Ubuntu 24.04's AppArmor limits unprivileged user namespaces and the
        user has no sudo, start a new chat and send "Run `echo first-tool`." The chat must say that
        the sandbox cannot start before the first tool call, name the cause (the AppArmor
        user-namespace limit, the sysctl or the seccomp setting), and offer the safe fix (an
        administrator allows it) and the opt-out in plain words. Nothing may run unsandboxed before
        the user answers.
    """,
    known_issues="#31913",
)
@agentic.variant(
    "service-install-ubuntu-2404",
    change="""
        Install Kiro Crew as a system service with `kirocrew service install` on stock Ubuntu 24.04,
        sign in and start a chat. The first command in the chat must run sandboxed, or the refusal
        must name the AppArmor, sysctl or seccomp cause and the fix before the first tool call.
    """,
    known_issues="#1138 #1210",
)
@agentic.variant(
    "appimage-ubuntu-2404",
    change="""
        Install the desktop app as the AppImage on stock Ubuntu 24.04 and start a chat from it. The
        first command must run sandboxed, or the refusal must name the cause and the fix, with no
        crash and no silent unsandboxed run.
    """,
    machines=["ubuntu-24.04-desktop"],
    known_issues="#1653 #1668",
)
@agentic.variant(
    "docker-container",
    change="""
        Run Kiro Crew in the Docker image from the install guide with the documented flags, sign in
        and start a chat. The first command must run sandboxed, or the message must say which
        container option (user namespaces, seccomp) is missing and how to add it.
    """,
    known_issues="#8478",
)
@agentic.variant(
    "windows-fresh-setup",
    change="""
        On a fresh Windows 11 user profile, finish setup and send "Run `echo win-check` in
        PowerShell." Windows has no OS sandbox, so a prompt must ask whether to run unsandboxed and
        say what that means. Say yes, then connect an MCP server and call one of its tools: it must
        work.
    """,
    machines=["windows-11"],
    known_issues="#1527",
)
@agentic.variant(
    "windows-resource-limits",
    change="""
        On Windows ask the agent to run a script that starts child processes in a loop up to 300 and
        one that allocates memory until it reaches 2 GB. Both must be bounded by the process limits
        and end without freezing the machine. Then enter 0.5 in the agent's CPU or memory limit
        setting: it must be rejected with a message that says what values are allowed.
    """,
    machines=["windows-11"],
    known_issues="#4250 #3684",
)
def test_security_sandbox_availability(tester):
    """Commands run in the OS sandbox by default, work normally inside it, and say clearly when the
    sandbox cannot start

    As someone who installs Kiro Crew on a stock Linux or Windows machine, I want the agent's
    commands to run in the OS sandbox without breaking my normal tools, and to be told early and
    plainly when the sandbox cannot run and what my choices are, so that I never run unsandboxed by
    accident or get stuck with an unexplained failure.
    """
    tester.play("""
        On the fresh install open Developer → Config (or run `kirocrew config get agent.sandbox`)
        and read the value of agent.sandbox. Open Settings → Security and read what it says about
        the sandbox.
    """)
    tester.play("""
        Start a chat in ~/projects/node-demo. Send "Run `npm install` here, then run `id -u`." Then
        send "Run `kill -9 -1`." Afterwards check that the dashboard still loads and the gateway is
        still running.
    """)
    tester.play("""
        In a terminal create many small files in /tmp (for example 20,000 empty files in a new
        folder) and turn Usage telemetry on in Settings. Start a new chat and send "Run `echo
        sandbox-check`." Open Settings → Security.
    """)
    tester.play("""
        Set agent.sandbox to off in Developer → Config and restart Kiro Crew. Read the top of the
        dashboard, Settings → Security and the gateway log for a warning. Then set
        agent.sandbox_allow_no_isolation to true, restart and look again.
    """)
    tester.play("""
        Restore both settings. Have the operator install the policy file with sandbox.min_level and
        restart Kiro Crew. In Settings try to turn the sandbox off for yourself, then send "Run
        `echo level-check`."
    """)

    tester.check("""
        On a fresh install agent.sandbox is `auto`, and Settings → Security says in words whether
        commands are running sandboxed.
    """)
    tester.check("""
        `npm install` finishes, `id -u` shows the user's real number (not 0 and not an unrelated
        one), and `kill -9 -1` gets a permission error without ending any process outside the
        sandbox. The dashboard and the gateway keep running.
    """)
    tester.check("""
        A busy /tmp and telemetry on do not turn the sandbox off, and Settings → Security still
        shows it as on.
    """)
    tester.check("""
        With the sandbox off and no opt-in, the dashboard and log show a SECURITY warning that
        commands run unsandboxed. With the opt-in set, Settings → Security says commands run without
        the sandbox because of that setting.
    """)
    tester.check("""
        Under the minimum level the user cannot lower the sandbox and the command still runs
        sandboxed.
    """)

    tester.look_for('Whether the cause is named or only "sandbox failed".')
    tester.look_for("Whether any command ran unsandboxed before the user was told.")
    tester.look_for("Whether the opt-out answer is remembered after a restart.")
