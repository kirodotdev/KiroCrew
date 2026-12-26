"""Story remote-cloud-cli-launch, for an AI tester. It has no gate, so it only reports. ../../README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic


@agentic.story(
    priority="P1",
    sign_in="builder_id",
    preconditions={"machine": "crew-installed"},
    operator_steps=[
        """
        Approve the remote crew's sign-in code with the test identity when the terminal shows a link
        and a code.
        """,
    ],
    also={"tier": "rc", "placement": "cloud"},
)
@agentic.machines("laptop-macos-aws", "laptop-linux-aws", "laptop-windows-aws")
@agentic.budget(minutes=50)
@agentic.variant(
    "setup-wizard-step",
    change='Start from `kirocrew setup` on a laptop where Kiro Crew was just installed, and answer yes at "Launch KiroCrew on AWS now? [y/N]". Check that setup\'s remaining steps still run after the launch returns.',  # brand-ok: what the product prints
    machines=["laptop-macos-aws", "laptop-linux-aws"],
)
@agentic.variant(
    "cloud-install-sh",
    change="""
        Start with no Kiro Crew and no AWS CLI on the laptop. From a clone of the repository, run
        `bash cloud-install.sh` as its header says; it installs Python, the AWS CLI and the Session
        Manager plugin, then hands off to the launcher. Record how a user who never cloned the
        repository would find this path.
    """,
    machines=["laptop-macos-aws", "laptop-linux-aws"],
    preconditions={"machine": "clean"},
)
@agentic.variant(
    "windows-install-ps1",
    change="""
        Start with no Kiro Crew, no Python and no AWS CLI on a Windows laptop. From a clone, run
        `powershell -ExecutionPolicy Bypass -File install.ps1`, which installs the client
        prerequisites and hands off to the launcher. Run every later `kirocrew cloud` command in a
        new Windows PowerShell 5.1 window.
    """,
    machines=["laptop-windows-aws"],
    preconditions={"machine": "clean"},
)
@agentic.variant(
    "non-interactive",
    change="""
        Launch with `kirocrew cloud launch --profile <p> --size balanced -y`. Nobody approves a
        sign-in code, so the crew comes up signed out; the user must learn that from the output,
        finish with `kirocrew cloud login`, and only then get a working chat.
    """,
)
@agentic.variant(
    "other-region",
    change="""
        Launch with `--region eu-west-1`. Every later verb (`list`, `status`, `connect`, `destroy`)
        must find the crew without repeating `--region`.
    """,
)
@agentic.variant(
    "custom-box",
    change="""
        Launch with `--size light --extra-packages gh,jq`. Check the price line matches the size,
        and that `gh` and `jq` exist on the crew from its dashboard terminal.
    """,
)
@agentic.variant(
    "local-port-busy",
    change="""
        Something else already listens on port 5599 on the laptop. The launch's last step and `cloud
        connect` should say the port is taken and how to use another one (today "local port 5599 is
        already in use — close whatever is using it, or pass --local-port <n>, then retry.").
    """,
)
@agentic.variant(
    "aws-cli-v1",
    change="""
        The laptop's AWS CLI is version 1 (the distribution package or a pip install), and the
        laptop's Kiro Crew was started as a service or by the desktop app rather than from this
        terminal. Check that both `cloud connect` and the crew's Connect in Settings → Remote Crew
        open the tunnel.
    """,
    machines=["laptop-linux-aws"],
    known_issues="#30548",
)
@agentic.variant(
    "second-launch",
    change="""
        After the first crew is up, run `kirocrew cloud launch` again. Today it asks to "Keep and
        resume existing" or "Create a new installation"; pick the second. Check `cloud list` shows
        both crews, and that `cloud connect`, `cloud stop` and `cloud destroy` without `--tag` say
        which crew they act on before they act.
    """,
)
@agentic.variant(
    "credential-process-profile",
    change="""
        The test profile gets its credentials from a credential_process helper given by its full
        path. The launch, the sign-in, the tunnel and `cloud destroy` must all work with it, with no
        extra prompt.
    """,
)
@agentic.variant(
    "private-subnet",
    change="""
        Launch with `--subnet <a private subnet whose default route is a NAT gateway>` in a
        dedicated VPC. The crew must come up with no public IP address and be reachable as usual.
    """,
)
@agentic.variant(
    "windows-desktop-cli",
    change="""
        Kiro Crew came from the Windows desktop installer, not a clone. In a new Windows PowerShell
        window, find and run its `kirocrew cloud launch`, with the AWS CLI and the Session Manager
        plugin installed from AWS's pages.
    """,
    machines=["laptop-windows-aws"],
)
def test_remote_cloud_cli_launch(tester):
    """Launch a cloud crew from the terminal with kirocrew cloud, use it, remove it

    As a Kiro Crew user with an AWS account and a terminal, I want `kirocrew cloud` to check my
    laptop, launch a crew on EC2 in my account, sign it in and open it in my laptop browser, so that
    I get an always-on crew without building a server by hand, and can remove it again with one
    command.
    """
    tester.play("""
        In a terminal on the laptop, run `kirocrew cloud` with no arguments and read the list of
        verbs.
    """)
    tester.play("""
        Run `kirocrew cloud doctor --profile <the test profile>`. For each line it does not mark as
        fine, do what it says, then run it again.
    """)
    tester.play("""
        Run `kirocrew cloud iam-policy` and check it prints one policy document you could hand to an
        AWS admin (the test profile already holds it).
    """)
    tester.play("""
        Run `kirocrew cloud launch --profile <the test profile>`. Read every step. Accept the
        Session Manager plugin install if it is offered. Keep the default size, read the price line,
        and answer the account confirmation.
    """)
    tester.play("""
        Wait for the launch to finish. Note what progress is shown and how long each part takes.
    """)
    tester.play("""
        When it shows a sign-in link and a code, open the link in the laptop browser and hand
        approval to the operator.
    """)
    tester.play("""
        When the new crew's dashboard opens in the laptop browser, go through its setup screens with
        defaults and send "Say hello and tell me one thing you can do for me."
    """)
    tester.play("In a second terminal, run `kirocrew cloud list` and `kirocrew cloud status`.")
    tester.play("""
        Press Ctrl+C in the launch terminal. Reopen the dashboard with `kirocrew cloud connect` and
        check the chat is still there.
    """)
    tester.play("""
        Run `kirocrew cloud destroy`, confirm, and wait for it to finish. Run `kirocrew cloud list`
        again.
    """)

    tester.check("""
        `cloud doctor` names each missing prerequisite (AWS CLI, Session Manager plugin,
        credentials) with a fix that works on this OS, and nothing it marks as fine fails later in
        the launch.
    """)
    tester.check("""
        Nothing is created in AWS before the user has confirmed the account, Region, size and
        approximate price.
    """)
    tester.check("""
        The launch shows progress the whole time, with no silent wait over 120 s, and the crew is
        reachable within 15 minutes of confirming.
    """)
    tester.check("""
        The remote crew signs in with a code approved in the laptop browser; no step needs a shell
        on the instance.
    """)
    tester.check("""
        The crew's dashboard opens in the laptop browser by itself, already authorised, and the
        first reply arrives within 60 s of sending.
    """)
    tester.check("""
        Closing the launch terminal says the crew keeps running in AWS, and `cloud connect` gets the
        user back in with a fresh link.
    """)
    tester.check("""
        `cloud destroy` names what it will delete before asking, reports success only once AWS
        confirms the deletion, and `cloud list` then shows no crew.
    """)

    tester.look_for(
        'Today the launch ends with "KiroCrew is live on AWS." and a "Manage it:" list whose first line reads "kirocrew cloud status            # state + cost estimate"; check whether `cloud status` shows any cost.'  # brand-ok: what the product prints
    )
    tester.look_for("""
        Today the Permissions step prints "If a launch fails with AccessDenied, apply this policy
        and retry:" before anything has failed; note whether a new user reads it as an error.
    """)
    tester.look_for("""
        Which local port the tunnel uses (5599 by default) and whether the token in the printed link
        stays in the address bar or the browser history.
    """)
    tester.look_for("""
        Whether the remote crew runs the same Kiro Crew version as the laptop (wheel and desktop
        installs clone the matching release tag).
    """)
    tester.look_for("How the product name is spelled in terminal output.")
