"""Story remote-cloud-launch, for an AI tester. It has no gate, so it only reports. ../../README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic


@agentic.story(
    priority="P1",
    sign_in="builder_id",
    operator_steps=[
        """
        Provide AWS credentials for a disposable test account with the policy `kirocrew cloud
        iam-policy` prints.
        """,
        "Approve the remote crew's device code with the test identity.",
    ],
    known_issues="#19457",
    also={"persona": "admin", "placement": "cloud"},
)
@agentic.machines("laptop-macos")
@agentic.budget(minutes=60)
@agentic.variant(
    "company-sso",
    change="""
        Sign the remote crew in with company SSO (Identity Center start URL and region) instead of
        Builder ID.
    """,
    sign_in="idc",
    known_issues="#11395",
)
@agentic.variant(
    "windows-laptop",
    change="""
        Launch from a Windows laptop. The Session Manager plugin is a manual install there; check
        the screen says so.
    """,
    machines=["laptop-windows"],
)
@agentic.variant(
    "fargate",
    change="""
        Fargate is reachable only through the API and a hand-edited cloud config today, with no form
        or command. The story records what a new user can and cannot do from the docs, and whether
        the data-loss-on-stop warning is shown before launch.
    """,
)
@agentic.variant(
    "microvm",
    change="""
        MicroVM is reachable only through the API today and lives for one hour. The story records
        whether the guide alone is enough to launch one and whether the lifetime is shown before
        launch.
    """,
)
@agentic.variant(
    "linux-laptop",
    change="""
        Launch from an Ubuntu laptop where Kiro Crew came from the one-line install and the AWS
        profile is already staged.
    """,
    machines=["laptop-linux-aws"],
)
@agentic.variant(
    "desktop-app-laptop",
    change="""
        The laptop runs the macOS desktop app, so its gateway was started from the Dock with a
        minimal PATH. The AWS CLI, the Session Manager plugin and the profile's credential source
        must still be found, or the check must say which one is missing and why.
    """,
    machines=["laptop-macos-aws"],
)
@agentic.variant(
    "feature-off",
    change="""
        Remote crew management is off on the laptop. The user must find it, turn it on and apply it
        before "Set up a new one" appears; check whether applying it needs a terminal.
    """,
    machines=["laptop-macos-aws", "laptop-linux-aws"],
)
@agentic.variant(
    "members-page-entry",
    change="""
        Start from the Members page, where "Your crew in the cloud" says "Right now your crew runs
        only on this computer.", and follow "Open Remote Crew in Settings". It should land on the
        launch form, not a generic settings page.
    """,
    machines=["laptop-macos-aws"],
)
@agentic.variant(
    "launch-another",
    change="""
        While the first crew is still being set up, try to launch a second one; today the form says
        "A crew setup is running below. You can launch another crew once it finishes." When the
        first is done, use "Launch another crew". The two rows must be easy to tell apart, and the
        screen must say each crew bills on its own.
    """,
    machines=["laptop-macos-aws"],
)
@agentic.variant(
    "close-tab-mid-launch",
    change="""
        Close the browser tab while "Create the instance and install Kiro Crew" is running, wait 5
        minutes, then open the dashboard again. The launch must still be running or finished, with
        its progress in Settings → Remote Crew (today the form says "Keeps running if you leave this
        page.").
    """,
    machines=["laptop-macos-aws", "laptop-linux-aws"],
)
@agentic.variant(
    "x86-size",
    change="""
        Open "Smaller and x86_64 sizes" and pick the x86_64 Development size instead of the default
        arm64 (Graviton) one. The size line must name the x86_64 instance type, and the crew must
        behave the same.
    """,
    machines=["laptop-macos-aws"],
)
@agentic.variant(
    "static-keys-profile",
    change="""
        The test profile holds a disposable IAM user's access keys written by `aws configure`, not
        an Identity Center profile. Launch, use and delete the crew with it.
    """,
    machines=["laptop-macos-aws", "laptop-linux-aws"],
)
@agentic.variant(
    "ask-the-agent",
    change="""
        Before opening Settings, ask the laptop crew in chat "Launch a Kiro Crew on AWS EC2 for me."
        The agent must not start a launch itself; it should say a person starts cloud launches and
        point to Settings → Remote Crew → Set up a new one.
    """,
    machines=["laptop-macos-aws"],
)
@agentic.variant(
    "windows-desktop-app",
    change="""
        The laptop runs the Windows desktop app, with the AWS CLI and the Session Manager plugin
        installed from AWS's pages. Launch from its dashboard. The tunnel to the crew must open with
        no console window flashing up, and work again after the app restarts.
    """,
    machines=["laptop-windows-aws"],
)
def test_remote_cloud_launch(tester):
    """Launch a crew in my own cloud account from my laptop

    As someone with an AWS account, I want Kiro Crew on my laptop to launch a crew in that account
    for me, sign it in, and open it, so that I get an always-on agent without setting up a server by
    hand.
    """
    tester.play("""
        On the laptop, with Kiro Crew already installed and signed in, find how to launch a cloud
        crew from the dashboard or the install guide.
    """)
    tester.play("""
        Install whatever laptop prerequisites the guide or the launch screen names (AWS CLI, Session
        Manager plugin), and point it at the test account.
    """)
    tester.play("Launch a crew with defaults. Wait for it to come up.")
    tester.play("Sign the new crew in when asked, and open it.")
    tester.play('Send "Say hello and tell me one thing you can do for me." to the remote crew.')
    tester.play("""
        Stop or delete the crew from the same place you launched it, and check nothing is left
        running in the account.
    """)

    tester.check("""
        The launch screen checks the laptop's prerequisites and AWS access before creating anything,
        and names each missing one with how to fix it.
    """)
    tester.check("Progress is shown through the launch, with a time estimate.")
    tester.check("""
        Sign-in of the remote crew is a device code approved in the laptop browser, and the crew's
        row stops saying it needs sign-in once approved.
    """)
    tester.check("Opening the crew works without the user typing a port forward.")
    tester.check("The first reply arrives within 60 s of opening.")
    tester.check("Teardown removes what the launch created, and says so.")

    tester.look_for("""
        Whether the laptop-side checks refuse because kiro-cli is not signed in on the laptop, when
        the laptop uses Kiro Crew's own sign-in.
    """)
    tester.look_for("""
        Whether a wheel install can launch at all, or the path needs a source checkout.
    """)
