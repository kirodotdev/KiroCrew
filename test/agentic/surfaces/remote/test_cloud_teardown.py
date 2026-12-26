"""Story remote-cloud-teardown, for an AI tester. It has no gate, so it only reports. ../../README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic


@agentic.story(
    priority="P1",
    sign_in="builder_id",
    operator_steps=[
        """
        Before the launch and again after the story, list what is in the test account (stacks,
        instances, volumes, security groups, IAM roles and policies, S3 buckets and objects, open
        Session Manager sessions) and hand the agent the difference.
        """,
        "Approve the crew's sign-in code with the test identity.",
    ],
    also={"placement": "cloud"},
)
@agentic.machines("laptop-macos-aws", "laptop-linux-aws")
@agentic.budget(minutes=45)
@agentic.variant(
    "cli-destroy",
    change="""
        Remove the crew with `kirocrew cloud destroy` instead of the dashboard, then check the
        dashboard no longer lists it.
    """,
)
@agentic.variant(
    "remove-then-delete",
    change="""
        Press Remove first (the list-only choice). Then find and delete the instance that is still
        billing, using only Kiro Crew.
    """,
)
@agentic.variant(
    "delete-while-stopped",
    change="Stop the crew first, wait until it is stopped, then delete it.",
)
@agentic.variant(
    "new-laptop",
    change="""
        The laptop that launched the crew is gone. On a fresh laptop with Kiro Crew and the same AWS
        profile, find the crew and delete it.
    """,
    machines=["laptop-linux-aws"],
)
@agentic.variant(
    "source-checkout-launch",
    change="""
        Launch from a Kiro Crew source checkout, which uploads the source to an S3 bucket in the
        account. After deleting, check the uploaded object is gone and what the dashboard says about
        the bucket.
    """,
)
@agentic.variant(
    "delete-blocked",
    change="""
        The operator adds a rule to another security group that refers to the crew's security group,
        so AWS cannot finish deleting the stack. The dashboard and `cloud destroy` must say the
        delete did not finish, which resource is left and whether it bills; neither may say
        "removed".
    """,
)
def test_remote_cloud_teardown(tester):
    """Remove my cloud crew and leave nothing billing behind

    As someone who tried a cloud crew, I want to remove it from the place I launched it and be sure
    nothing is left running or billing in my AWS account, so that trying Kiro Crew in the cloud
    costs me only the hours I used it.
    """
    tester.play("Launch a crew from Settings → Remote Crew with defaults and sign it in.")
    tester.play("""
        In Your crews, open the crew's actions and read every choice for getting rid of it and what
        each says it does.
    """)
    tester.play("""
        Choose the one that removes the crew from AWS, read the confirmation, and confirm.
    """)
    tester.play("""
        Wait until the dashboard says it is finished. Check Your crews, the top tab bar, and "Your
        crew in the cloud" on the Members page.
    """)
    tester.play("In a terminal, run `kirocrew cloud list --profile <the test profile>`.")

    tester.check("""
        The row offers a clearly named way to delete the crew from AWS, and the list-only Remove is
        visibly different and says the instance keeps billing.
    """)
    tester.check("""
        The confirmation names what will be deleted (instance, disk, role, security group) and that
        the crew's data is lost.
    """)
    tester.check("""
        The dashboard says deleted only after AWS confirms it, and names anything it leaves on
        purpose (for example a shared permissions boundary policy) and why.
    """)
    tester.check("""
        Afterwards the crew is gone from every dashboard surface and from `cloud list`, and the
        operator's difference holds only what the dashboard said it leaves.
    """)
    tester.check("No tunnel or helper process for the crew is left running on the laptop.")

    tester.look_for("""
        Today `kirocrew cloud destroy` ends with "Removed '<tag>' — all AWS resources deleted. You
        won't be billed for it."; compare with the operator's difference (the shared
        kirocrew-ec2-boundary policy stays; a launch from a source checkout also leaves its
        kirocrew-src bucket).
    """)
    tester.look_for("""
        Today Remove warns "Remove only takes it off this list. If this is a cloud crew, its EC2
        instance keeps running and billing — delete it from the AWS console."
    """)
    tester.look_for("Time from confirming to the dashboard saying the crew is gone.")
