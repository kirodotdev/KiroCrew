"""Story err-login-input, for an AI tester. It has no gate, so it only reports. ../../README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic


@agentic.story(
    priority="P0",
    sign_in="idc",
    preconditions={"machine": "crew-installed"},
    also={"tier": "rc", "persona": "new-user"},
)
@agentic.machines("macos-arm64", "windows-11", "ubuntu-24.04-min")
@agentic.budget(minutes=10)
@agentic.variant("wrong-start-url", change="A start URL that is well-formed but not a real portal.")
@agentic.variant("start-url-typo", change="The real start URL with a typo in the subdomain.")
@agentic.variant("wrong-region", change="The right start URL with a real but wrong region.")
@agentic.variant(
    "malformed-region",
    change="""
        A region that is not a region name ("us-east1", "Virginia"). Today this says "Not a valid
        AWS region name."
    """,
)
@agentic.variant("cli", change="Same mistakes through `kirocrew kas login --provider idc`.")
@agentic.variant(
    "pasted-start-url-shapes",
    change="""
        A start URL that exists, pasted the ways a browser or an email shows it: with a trailing
        slash, with the portal's "#/" ending, without "/start", with "//start", with upper-case
        letters in the host, and with spaces around it, through `kirocrew kas login --provider idc`.
        Each shape must start the same sign-in as the plain URL (a code to approve), or say which
        part of the URL to fix.
    """,
)
def test_err_login_input(tester):
    """I type my company's start URL or region wrong

    As an employee entering my company's sign-in details for the first time, I want a mistake in the
    start URL or region to be named as that mistake, so that I fix the field instead of checking my
    network.
    """
    tester.play('Open the dashboard sign-in and choose "Continue with company SSO".')
    tester.play("Enter the value the variant names and submit.")
    tester.play("""
        Read the message. Fix the field as the message suggests and submit again with the correct
        test values.
    """)

    tester.check("""
        The message is about the field that is wrong (rubric M3); it does not say "Check your
        connection".
    """)
    tester.check("It shows what a correct value looks like.")
    tester.check("""
        The form keeps what the user typed, and a corrected submit starts the sign-in without
        reloading.
    """)

    tester.look_for("""
        Today the AWS refusal text is good ("AWS did not accept the start URL '…'. Use your
        company's AWS access portal URL, which looks like https://your-company.awsapps.com/start.")
        but it sits under the title "Could not start the sign-in. Check your connection and try
        again."
    """)
