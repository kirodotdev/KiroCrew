"""Story login-idc, for an AI tester. It has no gate, so it only reports. ../../README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic


@agentic.story(
    priority="P0",
    sign_in="idc",
    preconditions={"machine": "crew-installed"},
    operator_steps=["Approve the device code on the Identity Center portal with the test user."],
    also={"tier": "rc", "persona": "new-user"},
)
@agentic.machines("macos-arm64", "ubuntu-24.04-desktop", "windows-11")
@agentic.budget(minutes=15)
@agentic.variant("us-east-1", change="Identity Center instance and Kiro profile both in us-east-1.")
@agentic.variant(
    "eu-west-1",
    change="Identity Center instance in eu-west-1.",
    known_issues="#26201",
)
@agentic.variant(
    "profile-region-differs",
    change="The Kiro profile is in a different region than the Identity Center instance.",
    known_issues="#28904",
)
@agentic.variant("several-profiles", change="The test user is assigned more than one Kiro profile.")
@agentic.variant(
    "remote",
    change="The gateway is on a headless box; approve from a Windows laptop browser.",
    machines=["remote-linux-ssh", "laptop-windows"],
    also={"placement": "remote-ssh"},
)
@agentic.variant(
    "cli",
    change="""
        Sign in with `kirocrew kas login --provider idc --start-url … --region …` instead of the
        dashboard. There is no form then, so leave out the check on it. On Windows with the desktop
        app call the `kirocrew.cmd` that the Windows install guide names.
    """,
)
def test_login_idc(tester):
    """Sign in with my company's IAM Identity Center

    As an employee whose company gives me Kiro through AWS IAM Identity Center, I want to enter my
    company's start URL and sign in, so that my agents run on my company's Kiro subscription.
    """
    tester.play("Open the dashboard and find where to sign in.")
    tester.play("""
        Choose "Company SSO — I have an …awsapps.com/start URL". Enter the test start URL and, if
        asked, its region.
    """)
    tester.play("Open the link the dashboard shows and hand approval to the operator.")
    tester.play("""
        Come back to the dashboard. Check what it says about who is signed in and which
        organisation. Send "Say hello."
    """)

    tester.check("""
        The form says what a start URL looks like and where to find it, and whether the region is
        needed.
    """)
    tester.check("""
        After approval, the dashboard shows the account and the Identity Center portal it came from.
    """)
    tester.check("""
        If the user has access to more than one Kiro profile, the dashboard asks which one to use.
        `kirocrew kas login` does not ask: it names the profile that it took.
    """)
    tester.check("The first chat works and uses the company subscription.")

    tester.look_for("""
        How long the begin step takes (up to two 30 s requests today) and whether progress is shown.
    """)
    tester.look_for("Whether the region field accepts what users copy from the portal page.")
