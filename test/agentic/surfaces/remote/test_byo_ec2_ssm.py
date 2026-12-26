"""Story remote-byo-ec2-ssm, for an AI tester. It has no gate, so it only reports. ../../README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic


@agentic.story(
    priority="P1",
    sign_in="builder_id",
    preconditions={"machine": "clean"},
    operator_steps=[
        "Approve the crew's sign-in code with the test identity.",
        """
        For the auto-scaling-refresh variant, start an instance refresh on the group when the agent
        asks.
        """,
    ],
    also={"tier": "nightly", "persona": "admin", "placement": "remote-ssm"},
)
@agentic.machines("remote-linux-ssm", "laptop-macos-aws", "laptop-linux-aws")
@agentic.budget(minutes=45)
@agentic.variant(
    "ubuntu-ami",
    change="""
        The instance runs Ubuntu, so Session Manager starts the shell as ssm-user and the gateway
        runs as ubuntu. Today the remote user hint ends "Use ubuntu on Ubuntu AMIs."; check a user
        who leaves it empty is told what went wrong.
    """,
    machines=["remote-ec2-ubuntu-ssm", "laptop-macos-aws"],
)
@agentic.variant(
    "service-port-7777",
    change="""
        Install the service with KIROCREW_PORT=7777, then fill the form with the default port, as a
        user who skipped that detail would. Recover from what Connect and Diagnose say.
    """,
)
@agentic.variant(
    "no-user-namespaces",
    change="""
        The image disables unprivileged user namespaces, so the agent sandbox has no backend. The
        first chat that runs a tool must say why it failed and offer both fixes the EC2 guide gives.
    """,
    machines=["remote-ec2-no-userns", "laptop-macos-aws"],
)
@agentic.variant(
    "launcher-policy-only",
    change="""
        The laptop profile holds only the policy `kirocrew cloud iam-policy` prints. That policy
        allows Session Manager only on instances the launcher created, so Connect is refused. Check
        the message names the missing permission and does not suggest tagging the instance as
        launcher-made.
    """,
)
@agentic.variant(
    "auto-scaling-refresh",
    change="""
        The instance is in an Auto Scaling group. Once the crew works, the operator starts an
        instance refresh, which replaces the instance and its id. Check what the dashboard says and
        how the user gets the crew back.
    """,
    machines=["remote-ec2-asg", "laptop-macos-aws"],
    known_issues="#20247",
)
@agentic.variant(
    "ssh-tunnel",
    change="""
        The instance accepts SSH from the laptop. Follow "Way 1 — SSH tunnel" in the guide and add
        the crew with Connection method = SSH tunnel.
    """,
    machines=["remote-linux-ssh", "laptop-macos-aws"],
    also={"placement": "remote-ssh"},
)
@agentic.variant(
    "windows-laptop",
    change="""
        The laptop is Windows, with the AWS CLI and the Session Manager plugin installed from AWS's
        pages.
    """,
    machines=["remote-linux-ssm", "laptop-windows-aws"],
)
@agentic.variant(
    "no-ssm-agent",
    change="""
        The instance runs Kiro Crew (installed at boot) but has no SSM agent, so skip the Session
        Manager shell step and add it in Settings → Remote Crew. Connect and Diagnose must say the
        instance is not a managed node and name the missing agent. Today the diagnosis reads "The
        SSM target isn't a reachable managed node — check that the instance is running with the SSM
        agent online, that its instance profile grants AmazonSSMManagedInstanceCore, and that your
        AWS profile/region and ssm:StartSession permissions are correct."
    """,
    machines=["remote-ec2-no-ssm-agent", "laptop-macos-aws", "laptop-linux-aws"],
)
@agentic.variant(
    "no-instance-role",
    change="""
        The instance has the SSM agent but no instance role, so it never registers with Systems
        Manager; skip the Session Manager shell step (Kiro Crew is installed at boot). Connect and
        Diagnose must point at the missing role and the guide, not at the laptop's permissions.
    """,
    machines=["remote-ec2-no-instance-role", "laptop-macos-aws", "laptop-linux-aws"],
)
@agentic.variant(
    "graviton-instance",
    change="""
        The instance is an arm64 (Graviton) AL2023 instance. The one-line install, the agent engine
        and the first reply must work as they do on x86_64.
    """,
    machines=["remote-ec2-graviton-ssm", "laptop-macos-aws", "laptop-linux-aws"],
)
@agentic.variant(
    "ssh-address-changes",
    change="""
        Add the crew over SSH by the instance's public DNS name (no Elastic IP). Stop and start the
        instance in the AWS console, which gives it a new address. The row must say the host cannot
        be reached (not that the gateway is down), and Edit settings must take the new address and
        reconnect with the crew's chats intact.
    """,
    machines=["remote-ec2-ssh", "laptop-macos-aws"],
    also={"placement": "remote-ssh"},
)
@agentic.variant(
    "update-from-laptop",
    change="""
        Once the crew works, update the laptop to a newer build. The crew, installed with the
        one-line install, must be offered the update over Session Manager and come back on the
        laptop's version.
    """,
    known_issues="#25246",
)
def test_remote_byo_ec2_ssm(tester):
    """Add my own EC2 instance as a remote crew over Session Manager

    As an engineer who already runs an EC2 instance with no inbound ports, I want to install Kiro
    Crew on it and add it to the dashboard on my laptop over Session Manager, so that I manage it
    like any other crew without an SSH key or an open port.
    """
    tester.play("""
        Before the story: the instance runs in the same disposable test account the laptop's AWS
        profile signs in to, and the laptop's Kiro Crew is installed and signed in.
    """)
    tester.play("""
        Find the project's guide for a remote crew on EC2 (docs/guides/remote-crew-on-ec2.md) from
        the README, the docs index or the dashboard, and follow "Way 2 — AWS SSM Session Manager",
        the manual path for a box you already have.
    """)
    tester.play("""
        From the laptop, open a Session Manager shell on the instance. Switch to the instance's
        normal user, run the README's one-line install, and install the gateway as a service the way
        the installer suggests.
    """)
    tester.play("""
        On the laptop dashboard, go to Settings → Remote Crew, turn remote crew management on if
        needed, and choose Add remote crew. Pick "AWS SSM Session Manager" and fill in the instance
        id, the test profile, the Region, the remote user and the remote port.
    """)
    tester.play("Save, then Connect. If it fails, press Diagnose and do what it says.")
    tester.play("""
        Open the crew, sign it in when asked, and send "Say hello and tell me one thing you can do
        for me."
    """)
    tester.play("""
        End the Session Manager shell, log out of the instance, and check from the laptop that the
        crew still answers.
    """)

    tester.check("""
        The form says what each field is for and which value fits this image (the remote user for
        this AMI, the port the gateway really listens on).
    """)
    tester.check("""
        Connect needs no SSH key, no ssh config edit and no inbound port, and opens the crew's
        dashboard without the user typing a token.
    """)
    tester.check("""
        When something on the instance is wrong (no gateway, wrong port, no agent sandbox, a service
        that stops at logout), Diagnose names it and the fix from the EC2 guide.
    """)
    tester.check("""
        When the laptop profile lacks a Session Manager permission, the message names the missing
        permission.
    """)
    tester.check("""
        Sign-in uses a code approved in the laptop browser, and the first reply arrives within 60 s.
    """)
    tester.check("""
        The crew keeps running after the Session Manager shell ends and the user logs out.
    """)

    tester.look_for("""
        Today the connection method's hint reads "Tunnels via aws ssm start-session — no inbound SSH
        port or key needed. Requires the AWS CLI, the session-manager-plugin, and ssm:StartSession
        permission."; minting the dashboard token also needs ssm:SendCommand and
        ssm:GetCommandInvocation, so record what a profile with only StartSession sees.
    """)
    tester.look_for("""
        Whether the README or the dashboard leads a new user to the EC2 guide at all.
    """)
    tester.look_for("""
        Whether the gateway's boot output inside the Session Manager shell tries to open a browser
        on the instance.
    """)
