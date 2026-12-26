"""Story err-cloud-launch-fails, for an AI tester. It has no gate, so it only reports. ../../README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic


@agentic.story(priority="P1", sign_in="any", also={"tier": "nightly", "placement": "cloud"})
@agentic.machines("laptop-linux-aws", "laptop-macos-aws")
@agentic.budget(minutes=60)
@agentic.variant(
    "missing-permission",
    change="""
        The test profile can read but not create (a read-only policy instead of the launcher
        policy). The pre-flight's reachability rows pass. The launch must stop at the first denied
        action, name it, and point back to the policy (today "Grant `<action>` (see `kirocrew cloud
        iam-policy`) and retry.").
    """,
)
@agentic.variant(
    "no-default-vpc",
    change="""
        The test Region has no default VPC and more than one other VPC. Today the CLI says "no
        default VPC found — create one (`aws ec2 create-default-vpc`) or pass `--subnet
        <subnet-id>`, then retry."; check the dashboard says the same and points at its Subnet ID
        field.
    """,
)
@agentic.variant(
    "subnet-no-egress",
    change="""
        Enter a subnet with no route to the internet in the Subnet ID field (or `--subnet`). It must
        be refused before the stack is created, not after a long wait.
    """,
)
@agentic.variant(
    "wrong-arch-ami",
    change="""
        Run `kirocrew cloud launch --ami <an x86_64 Amazon Linux 2023 image>` with the default arm64
        size. The stack fails when the instance is created; the launch must name the architecture
        mismatch as the cause and roll back.
    """,
)
@agentic.variant(
    "region-not-enabled",
    change="""
        Choose a Region that is not enabled for the test account. The message must say the Region is
        not enabled for this account, not that the credentials are wrong.
    """,
)
@agentic.variant(
    "vcpu-quota",
    change="""
        The account's On-Demand vCPU quota for the size's instance family is lower than the size
        needs (a new test account and the Power size). The message must name the quota and how to
        raise it or pick a smaller size.
    """,
    also={"tier": "manual"},
)
@agentic.variant(
    "cancel-mid-launch",
    change="""
        While "Create the instance and install Kiro Crew" is running, press "Cancel and remove the
        crew…" and confirm. The crew must be removed, and the screen must say so only once AWS
        confirms.
    """,
)
@agentic.variant(
    "ctrl-c-in-terminal",
    change="""
        Run `kirocrew cloud launch` and press Ctrl+C while the instance is being created. The
        terminal must say whether the stack is still being created in AWS and how to remove it;
        check `kirocrew cloud list` agrees.
    """,
)
@agentic.variant(
    "laptop-gateway-stops",
    change="""
        Launch from the dashboard, then quit the laptop's Kiro Crew while the instance is being
        created, and start it again. The dashboard must show the half-made crew with a way to finish
        or delete it; nothing may be left billing without a row that says so.
    """,
)
@agentic.variant(
    "single-custom-vpc",
    change="""
        The test Region has no default VPC and exactly one other VPC. Today the launcher then uses
        that VPC on its own; the launch should say which VPC and subnet it picked before anything is
        created.
    """,
)
@agentic.variant(
    "type-not-offered-in-az",
    change="""
        Pin the launch (Subnet ID field, or `--subnet`) to a subnet in an Availability Zone that
        does not offer the size's instance type. Today the CLI refuses with "subnet <id> is in
        <zone>, which does not offer <type> — pick a subnet in one of <zones>, or a different
        size."; the dashboard must say the same before anything is created.
    """,
)
@agentic.variant(
    "capacity-error",
    change="""
        AWS answers the launch with an insufficient-capacity error for the size in that Availability
        Zone. This cannot be forced: run it when a launch of a large size in a small Region hits it,
        and keep the record. The message must say AWS has no capacity for that size right now (not a
        permission or quota problem), remove the stack, and suggest another size, zone or Region.
    """,
    also={"tier": "manual"},
)
@agentic.variant(
    "org-policy-deny",
    change="""
        The test account belongs to an AWS organization whose service control policy denies
        launching the size's instance type. The message must say an organization policy blocks it
        and that the user's own IAM policy cannot fix it; advice to grant the action is the wrong
        cause here.
    """,
    also={"tier": "manual"},
)
@agentic.variant(
    "sso-expires-mid-launch",
    change="""
        The test profile is an Identity Center profile. While "Create the instance and install Kiro
        Crew" is running, end the session with `aws sso logout` in another terminal. The launch must
        say the AWS sign-in ended, whether the stack is still being created and billing, and how to
        clean up after `aws sso login`; it must not report "removed" for a stack it could not
        delete.
    """,
)
@agentic.variant(
    "laptop-sleeps-mid-launch",
    change="""
        Launch from the dashboard, close the laptop lid while the instance is being created, and
        open it 15 minutes later. The launch must carry on to the end or say what happened; no
        half-made crew may be left without a row.
    """,
    machines=["laptop-macos-aws"],
    also={"tier": "manual"},
)
@agentic.variant(
    "relaunch-after-interrupt",
    change="""
        Press Ctrl+C during `kirocrew cloud launch` while the instance is being created, then run
        `kirocrew cloud launch` again at once. The second run must find the stack the first one
        started and offer to resume or remove it, not quietly create a second crew.
    """,
)
@agentic.variant(
    "vpc-with-private-endpoints",
    change="""
        Launch into a company-style VPC whose subnets reach AWS services through interface VPC
        endpoints with private DNS on (for Systems Manager, and for the Region's Amazon Q / Kiro
        service names), as many company networks are built. The instance's install step must still
        download everything it needs and the crew must answer its first chat, or the launch must
        stop before billing starts and say which endpoint blocks which download, never a bootstrap
        failure with garbled AWS text.
    """,
    known_issues="#7522 #5597",
    also={"tier": "manual"},
)
def test_err_cloud_launch_fails(tester):
    """My cloud launch fails after I confirm it

    As someone launching a cloud crew, I want a launch that cannot finish to tell me why in plain
    words and remove whatever it already created, so that I know what to fix and am not billed for a
    broken crew.
    """
    tester.play("Set up the condition the variant names before the story starts.")
    tester.play("""
        Launch a crew from Settings → Remote Crew → Set up a new one, with the test profile and
        defaults, unless the variant names `kirocrew cloud launch`. Confirm the account, Region and
        size.
    """)
    tester.play("""
        When the launch stops, read the whole message and do what it says, then launch again. At the
        end delete every crew you launched; a running crew bills your AWS account.
    """)
    tester.play("""
        After each failed attempt, look at Your crews and run `kirocrew cloud list --profile <the
        test profile>` to see whether anything was left behind.
    """)

    tester.check("""
        A launch that cannot work is refused before any AWS resource is created whenever Kiro Crew
        can know (a Region the account has not enabled, a subnet with no internet route, no VPC to
        use).
    """)
    tester.check("""
        A failure after the stack exists names the cause in plain words (the missing permission, the
        quota, the architecture), not only that a CloudFormation deploy failed.
    """)
    tester.check("""
        Whatever the failed launch created is removed by itself, and the screen says it was removed
        only after AWS confirms; if it could not be removed, the screen says it may still bill and
        gives a way to delete it from the dashboard.
    """)
    tester.check("""
        Following the message's advice leads to a launch that works, without editing a file by hand.
    """)
    tester.check("No failure leaves a crew row that looks healthy.")

    tester.look_for("""
        Today a failed deploy is reported as "cloudformation deploy failed: …" followed by up to
        four resource lines and an `aws cloudformation describe-stack-events` command; record
        whether the first line a user reads names the cause.
    """)
    tester.look_for("""
        Today a provision failure that was cleaned up ends with "… was removed so it stops billing."
    """)
    tester.look_for("Seconds from confirming to the failure message, per variant.")
