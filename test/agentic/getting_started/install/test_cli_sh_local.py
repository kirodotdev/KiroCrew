"""Story install-cli-sh-local, for an AI tester. It has no gate, so it only reports. ../../README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic


@agentic.story(
    priority="P0",
    sign_in="builder_id",
    preconditions={"machine": "clean"},
    operator_steps=[
        "Approve the sign-in on the test identity when the agent shows a sign-in page or code.",
    ],
    known_issues="#22583 #22581 #22582 #29743",
    also={"tier": "rc", "persona": "new-user"},
)
@agentic.machines(
    "macos-arm64",
    "macos-x64",
    "ubuntu-24.04-min",
    "ubuntu-24.04-server",
    "ubuntu-22.04",
    "debian-12",
    "al2023",
)
@agentic.budget(minutes=30)
@agentic.variant(
    "macos-zsh-path",
    change="""
        Default zsh with no ~/.local/bin on PATH. Checks the PATH advice is a copy-paste line for
        zsh.
    """,
    machines=["macos-arm64"],
)
@agentic.variant(
    "ubuntu-minimal",
    change="""
        No unzip, no tzdata. Everything the first reply needs must be installed or clearly asked
        for.
    """,
    machines=["ubuntu-24.04-min"],
)
@agentic.variant(
    "debian-externally-managed",
    change="""
        System Python is externally managed. The installer must not fall back to a pip path that
        fails.
    """,
    machines=["debian-12"],
)
@agentic.variant(
    "pipx-present",
    change="""
        pipx is installed first. The installer uses pipx; the story checks the result behaves the
        same.
    """,
    machines=["ubuntu-24.04-min"],
)
@agentic.variant(
    "insider-channel",
    change="Use the --channel insider form from the install guide.",
    machines=["macos-arm64", "ubuntu-24.04-min"],
)
@agentic.variant(
    "ubuntu-userns-restricted",
    change="""
        Stock Ubuntu 24.04, whose AppArmor setting restricts unprivileged user namespaces, and a
        normal user with no sudo. After the first reply, ask "List the files in my home folder." The
        installer, the gateway or the dashboard must say before that first tool call that the agent
        sandbox cannot start here and what to do; the chat must never end in a traceback.
    """,
    machines=["ubuntu-24.04-server"],
    known_issues="#31913",
)
@agentic.variant(
    "python-version-manager",
    change="""
        The user's shell has a conda base environment active (its python first on PATH). The install
        and the gateway must not pick up that Python or its packages, and `kirocrew` must still work
        in a new shell where the environment is not active.
    """,
    machines=["macos-arm64", "ubuntu-24.04-server"],
)
@agentic.variant(
    "ctrl-c-then-rerun",
    change="""
        Press Ctrl+C once while the install is still downloading or building (after the wheel
        download, while it prepares the environment or fetches the engine), the way an impatient
        user does. The install must stop at once, exit with an error, and say it was interrupted and
        whether anything was left behind; it must never carry on or end with a success line. Then
        paste the same command again: it must finish without any cleanup by hand, and the rest of
        the story must pass.
    """,
    machines=["ubuntu-24.04-min", "macos-arm64"],
    known_issues="#29737",
)
def test_install_cli_sh_local(tester):
    """One-line install on a laptop or server, first reply

    As someone who just heard about Kiro Crew, I want to paste the one-line install from the README,
    open the dashboard, sign in, and get a reply from my agent, so that I know it works before I
    invest more time.
    """
    tester.play("""
        Open the project README on GitHub and find the "One-line install" section. Copy the command
        exactly as shown.
    """)
    tester.play("""
        Paste it into a terminal as a normal user (not root) and wait for it to finish. Read
        everything it prints.
    """)
    tester.play("""
        Do what the installer's "Next steps" tell you, in order. If it tells you to open a URL, open
        it in a browser.
    """)
    tester.play("""
        If a command the installer names is "not found", do what the installer said about PATH, then
        try again.
    """)
    tester.play("""
        In the browser, you should reach the Kiro Crew dashboard. If it asks for a token or says you
        are not authorised, find out from the screen or the terminal how to get in.
    """)
    tester.play("""
        Go through whatever setup screens appear, choosing the defaults, until you can type a
        message.
    """)
    tester.play('Send "Say hello and tell me one thing you can do for me."')
    tester.play("""
        If you are asked to sign in at any point, choose AWS Builder ID and complete it with the
        operator.
    """)
    tester.play("Wait for the reply.")

    tester.check("""
        The install finishes in under 3 minutes on a normal connection and ends with a success line.
    """)
    tester.check("""
        Its "Next steps" are enough on their own to reach the dashboard; no step needs the README
        again.
    """)
    tester.check("""
        Every command the installer names works in the shell that ran it, or the installer prints
        the exact line to add to this shell's profile (zsh on macOS, bash on Linux).
    """)
    tester.check("""
        The first browser page is the dashboard (or its setup screen), not an "unauthorised" page,
        and no token is left visible in the address bar after it loads.
    """)
    tester.check("""
        The user is asked to sign in before or at their first message, with a clear sign-in screen,
        not after an error.
    """)
    tester.check("""
        A reply that answers the prompt arrives within 60 s of sending it, on the first try.
    """)
    tester.check("""
        Nothing the user saw from install to first reply contained a traceback, a red ❌ for
        something optional, or a deprecated-field warning.
    """)

    tester.look_for("""
        Total wall time from paste to first reply, and how much of it the user spent waiting with no
        progress shown.
    """)
    tester.look_for("Every place the user had to guess.")
    tester.look_for("""
        Whether `kirocrew doctor` (if the user runs it) agrees with what the installer said.
    """)
    tester.look_for("""
        Whether the README's "Then open http://localhost:5476" works as written.
    """)
