"""Story remote-cloud-crew-sign-in, for an AI tester. It has no gate, so it only reports. ../../README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic


@agentic.story(
    priority="P1",
    sign_in="builder_id",
    operator_steps=[
        """
        Approve each sign-in code with the test identity the variant names (a second test identity
        for the account switch).
        """,
    ],
    also={"placement": "cloud"},
)
@agentic.machines("laptop-macos-aws", "laptop-linux-aws", "laptop-windows-aws")
@agentic.budget(minutes=50)
@agentic.variant(
    "company-sso-inherited",
    change="""
        The laptop's kiro-cli is signed in with a company Identity Center user. The launch should
        preselect company SSO from it and ask only for the Identity Center Region; the remote
        approval happens on the company portal and is the only sign-in.
    """,
    sign_in="idc",
    preconditions={"kiro_cli": "signed-in"},
    known_issues="#11395",
)
@agentic.variant(
    "social-google",
    change="""
        Sign the crew in with Google. The provider's page must return to the crew through the laptop
        without the user opening a port or a tunnel by hand.
    """,
    sign_in="google",
)
@agentic.variant(
    "code-expired",
    change="Let the code expire before approving, then recover from the same screen.",
)
@agentic.variant(
    "launched-unsigned",
    change="""
        Launch with `kirocrew cloud launch -y`, so nobody approves a code. Then open the laptop
        dashboard and finish the sign-in from the crew's row ("Get a sign-in code"), with no
        terminal.
    """,
)
@agentic.variant(
    "wrong-identity",
    change="""
        The crew is signed in with Builder ID but should use company SSO. Run `kirocrew cloud login
        --identity-provider <start URL> --idp-region <Region>`. Today it refuses because the
        instance "is signed in to a DIFFERENT Kiro identity" and names `kirocrew cloud logout`
        first; follow it to the end.
    """,
    sign_in="idc",
)
@agentic.variant(
    "laptop-crew-sign-in-only",
    change="""
        The laptop has no kiro-cli; its Kiro Crew is signed in with its own sign-in. Check what the
        launch preselects for the crew and whether it can use the same account.
    """,
)
def test_remote_cloud_crew_sign_in(tester):
    """Sign my cloud crew in to Kiro, and switch the account it uses

    As someone who just launched a cloud crew, I want to sign it in to Kiro from my laptop with the
    same kind of account I use locally, and switch it to another account later, so that its chats
    work and run on the subscription I expect, without ever opening a shell on the instance.
    """
    tester.play("""
        In Settings → Remote Crew → Set up a new one, read the "Kiro sign-in for the crew" choice
        and what it says is preselected, then launch with defaults.
    """)
    tester.play("""
        When the launch shows "Approve your sign-in code", open the sign-in page from the screen and
        hand approval to the operator.
    """)
    tester.play("""
        Watch the crew's row in Your crews until it no longer needs sign-in. Open the crew and send
        "Say hello and tell me one thing you can do for me."
    """)
    tester.play("Find out from the dashboard which Kiro account the crew is signed in as.")
    tester.play("""
        Switch the crew to the second test identity, using whatever way the dashboard or the EC2
        guide offers. Send "Say hello." again and check which account answered.
    """)

    tester.check("""
        The identity choice is preselected from the laptop's own Kiro sign-in and says so; changing
        it is one click and needs nothing typed for Builder ID.
    """)
    tester.check("""
        The code and the sign-in link are on screen together with a copy button, and the screen says
        the code expires after a few minutes.
    """)
    tester.check("""
        Once approved, the row stops saying "Needs sign-in" within 30 s without a reload.
    """)
    tester.check("""
        The first chat on the crew works and runs as the chosen identity, and the crew's dashboard
        shows which account and organisation that is.
    """)
    tester.check("""
        Switching account needs no shell on the instance, warns that running chats and scheduled
        jobs on the crew stop, and the next chat runs as the new account.
    """)

    tester.look_for("""
        Record which way the user finds to switch: the crew's own sign-in card inside its pane, or
        `kirocrew cloud logout` then `kirocrew cloud login` from the EC2 guide, and whether both end
        on the same account.
    """)
    tester.look_for("""
        Whether a code that expired during a slow approval can be replaced from the same card
        ("Start over with a new code").
    """)
    tester.look_for("""
        Whether stopping a sign-in ("Stop sign-in, keep the crew") leaves a crew that can still be
        signed in later from its row.
    """)
