"""Story err-cloud-preflight, for an AI tester. It has no gate, so it only reports. ../../README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic


@agentic.story(priority="P1", sign_in="any", also={"tier": "nightly", "placement": "cloud"})
@agentic.machines("laptop-linux-aws", "laptop-macos-aws", "laptop-windows-aws")
@agentic.budget(minutes=25)
@agentic.variant(
    "no-aws-cli",
    change="""
        The AWS CLI is not installed. Today `cloud doctor` reads "aws CLI not found — install it
        (https://aws.amazon.com/cli/)".
    """,
)
@agentic.variant(
    "no-plugin",
    change="""
        The Session Manager plugin is not installed. On macOS and Linux the launch offers to install
        it ("Install session-manager-plugin now?", with sudo); on Windows the user installs it from
        AWS's page, and the screen must say so and link it.
    """,
)
@agentic.variant(
    "plugin-refused-ownership",
    change="""
        The plugin is installed from AWS's macOS package, whose install folder is owned by the
        package's build account. Today the row reads "Found at <path>, but Kiro Crew will not run
        it: <reason>." and offers a `sudo chown` command; check it says what the command changes and
        when not to run it.
    """,
    machines=["laptop-macos-aws"],
)
@agentic.variant(
    "aws-cli-other-owner",
    change="""
        The only AWS CLI on the laptop comes from a Homebrew that a second macOS account owns. Today
        the credentials row starts "Your AWS credentials were not checked."; check it says why and
        that the fix is a separate copy from AWS's installer, not a chown.
    """,
    machines=["laptop-macos-aws"],
)
@agentic.variant(
    "sso-session-expired",
    change="""
        The test profile is an IAM Identity Center profile whose session has ended (run `aws sso
        logout` before the story). The fix the user should be given is `aws sso login --profile
        <name>`.
    """,
)
@agentic.variant(
    "credential-process-helper",
    change="""
        The profile gets its credentials from a credential_process helper named by bare name and
        installed in ~/.local/bin, and the laptop's Kiro Crew was started from the Dock, the app
        menu or a service, not from a terminal.
    """,
    machines=["laptop-macos-aws", "laptop-linux-aws"],
    known_issues="#19457",
)
@agentic.variant(
    "env-var-keys-only",
    change="""
        There is no profile; the credentials are only in AWS_ACCESS_KEY_ID and AWS_SECRET_ACCESS_KEY
        in the environment Kiro Crew started from. Today the note starts "Detected AWS credentials
        in environment variables" and asks for a profile; check the dashboard says the same.
    """,
)
@agentic.variant(
    "no-credentials",
    change="The AWS CLI is installed but has no profile and no default credentials at all.",
)
@agentic.variant(
    "wrong-account",
    change="""
        The AWS CLI default profile points at a second disposable test account, not the one the user
        means. Leave the profile field empty. The screen must name the account it would use before
        anything is created, so the user can notice and stop.
    """,
    also={"tier": "manual"},
)
@agentic.variant(
    "no-sudo-for-plugin",
    change="""
        The Linux laptop user cannot use sudo, and the Session Manager plugin is not installed. The
        offered install cannot work; the screen must say so before trying, and give a way that needs
        no sudo or say what to ask an admin for.
    """,
    machines=["laptop-linux-aws"],
)
@agentic.variant(
    "laptop-sandbox-unavailable",
    change="""
        The laptop is stock Ubuntu 24.04, whose AppArmor setting restricts unprivileged user
        namespaces, with no profile set up for Kiro Crew, so the agent sandbox cannot start (Kiro
        Crew runs its AWS calls for the launch inside that sandbox). The pre-flight must name this
        as the blocker, with the fix the install guide gives, before Launch is enabled, and
        `kirocrew cloud launch` must stop with the same short message and no traceback. If the
        message offers a way to run without the sandbox, following it exactly must work.
    """,
    machines=["laptop-linux-aws"],
    known_issues="#29780",
)
def test_err_cloud_preflight(tester):
    """My laptop is missing something the cloud launch needs

    As a Kiro Crew user about to launch a cloud crew, I want the launch screen and `kirocrew cloud
    doctor` to find every missing tool or broken AWS credential on my laptop before anything is
    created, and give me the one fix for each, so that I never pay for a half-made crew or decode
    AWS errors.
    """
    tester.play("Put the laptop in the state the variant names before the story starts.")
    tester.play("""
        Open the dashboard and go to Settings → Remote Crew. If remote crew management is off, turn
        it on and do whatever the screen says to apply it.
    """)
    tester.play("""
        Open "Set up a new one". Enter the test profile name and the test Region, and read every row
        under "Before you start — your AWS setup".
    """)
    tester.play("""
        For each row that is not fine, do what it says, using only the screen and any guide it
        links. Then press Re-check.
    """)
    tester.play("""
        In a terminal, run `kirocrew cloud doctor --profile <the test profile>` and compare each
        line with the dashboard.
    """)
    tester.play("""
        Stop before pressing Launch. Run `kirocrew cloud list --profile <the test profile>` to
        confirm nothing was created.
    """)

    tester.check("""
        Each row names the missing or broken piece in the user's words and gives the fix for this
        OS; a fix Kiro Crew can do itself is offered as a button.
    """)
    tester.check("""
        Launch stays disabled while a check that would make it fail is red, and says which one.
    """)
    tester.check("""
        After the fix, Re-check turns the row green without restarting Kiro Crew or the browser.
    """)
    tester.check("""
        The dashboard and `cloud doctor` agree on every row, and `cloud doctor` exits non-zero when
        something is missing.
    """)
    tester.check("No check creates anything in AWS.")

    tester.look_for("""
        Today an unresolvable profile shows the AWS CLI's own error, then "Profile did not resolve —
        run `aws configure sso --profile <name>` (or `aws configure --profile <name>`) and retry.";
        the dashboard row reads "Could not reach AWS with this profile. Check your credentials, then
        re-check." Record which one names the real fix for this variant.
    """)
    tester.look_for("Today `kirocrew cloud doctor` exits 0 whatever it found.")
    tester.look_for("""
        Whether "Ask the agent" on a failed row gives advice that works, given the agent cannot run
        the launch verbs itself.
    """)
    tester.look_for("""
        Today remote crew management that was just turned on can need a restart: "Remote crew
        management is on, but not active yet. Run kirocrew restart in a terminal on the computer
        this dashboard runs on, not on a remote crew."
    """)
