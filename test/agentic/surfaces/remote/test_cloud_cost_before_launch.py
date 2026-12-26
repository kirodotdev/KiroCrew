"""Story remote-cloud-cost-before-launch, for an AI tester. It has no gate, so it only reports. ../../README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic


@agentic.story(priority="P1", sign_in="any", also={"tier": "nightly", "placement": "cloud"})
@agentic.machines("laptop-linux-aws", "laptop-macos-aws", "laptop-windows-aws")
@agentic.budget(minutes=15)
@agentic.variant(
    "pricier-region",
    change="""
        Use a Region where EC2 costs more than in us-east-1 (for example sa-east-1). The figure must
        be that Region's, or say plainly which Region it is for.
    """,
)
@agentic.variant(
    "x86-sizes",
    change="""
        Compare an arm64 size with its x86_64 counterpart (`--size balanced` and `--size
        balanced-x86`). Both figures must be shown, so the difference is clear before choosing.
    """,
)
def test_remote_cloud_cost_before_launch(tester):
    """See what a cloud crew will cost before I launch it

    As someone deciding whether to run a crew in my AWS account, I want to see, before I confirm,
    roughly what it costs per hour and per month for the size and Region I picked and what still
    costs money while it is stopped, so that my AWS bill holds no surprise.
    """
    tester.play("""
        In Settings → Remote Crew → Set up a new one, enter the test profile and Region. Read
        everything the form says about cost for each size it offers, including "Smaller and x86_64
        sizes", and follow any pricing link it gives.
    """)
    tester.play("""
        Do not press Launch. In a terminal, run `kirocrew cloud launch --profile <the test profile>
        --size <size>` once per size, read the price line, and answer no at the account
        confirmation.
    """)
    tester.play("""
        Run `kirocrew cloud list --profile <the test profile>` to confirm nothing was created.
    """)

    tester.check("""
        Before confirming, the user sees an approximate hourly and monthly cost for the chosen size,
        marked as an estimate and naming the Region it is for.
    """)
    tester.check("""
        The dashboard and the terminal show the same figures for the same size and Region.
    """)
    tester.check("""
        Both say what keeps billing while a crew is stopped (its disk) and anything else the launch
        creates that may bill.
    """)
    tester.check("Answering no creates nothing in AWS, and says so.")

    tester.look_for("""
        Today the dashboard shows no figure, only "This runs in your AWS account and is billed to
        you — one EC2 instance, its disk, and a small S3 bucket used during setup. Charges depend on
        your region, size, and any discounts." and a link, "Open the AWS Pricing Calculator".
    """)
    tester.look_for("""
        Today the terminal shows one fixed figure per size whatever the Region (for the default size
        "~$0.33/hr · ~$235/mo if left running (approx)"), and "Aborted — nothing was created." after
        a no.
    """)
    tester.look_for("""
        Whether the small S3 bucket the dashboard mentions is created at all for a launch from a
        desktop or wheel install.
    """)
