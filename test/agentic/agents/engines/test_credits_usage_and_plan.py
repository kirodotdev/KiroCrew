"""Story providers-credits-usage-and-plan, for an AI tester. It has no gate, so it only reports. ../../README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic

from ...presets import linux_mac_and_windows


@agentic.story(
    priority="P1",
    sign_in="builder_id",
    operator_steps=[
        """
        Approve the Kiro sign-in with the test identity. For the credit-error step, have a second
        test identity with no credits left, and the means to give it credits (or the first identity
        back) during the story.
        """,
    ],
    known_issues="""
        #17659 #24914 #25637 #4058 #2799 #12982 #21755 #22497 #17159 #2039 #7628 #11665 #13924
        #13373 #10483
    """,
)
@linux_mac_and_windows
@agentic.budget(minutes=50)
@agentic.variant(
    "api-key-credits",
    change="""
        Sign in with an API key instead of the browser sign-in. Open the credits pill and the
        account panel. Credits must still show under API-key sign-in.
    """,
    machines=["ubuntu-24.04-desktop"],
    sign_in="api_key",
    known_issues="#25434",
)
@agentic.variant(
    "windows-unc-home-usage",
    change="""
        Install Kiro Crew with the user's home folder on a network (UNC) path, such as a home folder
        redirected to a share. Open the Usage page on a fresh install. It must show a banner that
        says why usage cannot be read, and zeros, not an error screen or a crash.
    """,
    machines=["windows-11"],
    known_issues="#9254 #9305",
)
@agentic.variant(
    "several-profiles-usage",
    change="""
        Sign in with Identity Center on an account that has more than one Kiro profile. Open the
        Kiro usage page. It must use the profile Kiro Crew is configured for, and say which one.
    """,
    machines=["ubuntu-24.04-desktop"],
    sign_in="idc",
    known_issues="#10209",
)
def test_providers_credits_usage_and_plan(tester):
    """Credits, the account panel and the Usage pages: do the numbers add up and recover

    As someone on a Kiro plan, I want the account panel, credits pill and Usage pages to show what I
    really used and to recover when sign-in or the network does, so that I can plan my month without
    guessing.
    """
    tester.play("""
        Open the account menu and the Kiro Account panel. Read the plan, the Resets date, the
        Overage setting, the email, the link to the portal, and the line about whether your credits
        last to the reset or when they run out.
    """)
    tester.play("""
        Send five short messages on the default model. Open Usage → Daily History and read the
        table. Open a chat that ran on the default model and open its Usage tab.
    """)
    tester.play("""
        Open the spend-over-time chart on the Usage page and group it by channel, then by agent,
        then by model.
    """)
    tester.play("Open Telemetry → Spend and read how spend is split.")
    tester.play("""
        Open the Overview page and read the usage. Navigate to Settings and back to Overview, then
        wait six minutes and look again.
    """)
    tester.play("""
        Leave the dashboard tab open for 30 minutes without sending anything, with the periodic
        usage check turned off in Settings (or its config entry). Look at the credits pill during
        the time and at the Usage page afterwards.
    """)
    tester.play("""
        Sign in with the identity that has no credits and send "Say hello." to get the credit error.
        Then give that identity credits (or sign in with the one that has some) and sign in again
        from the sign-in card. Do not reload the page. Watch the credits pill.
    """)
    tester.play("""
        Turn the network off and open the Usage page. Turn it on again and press the retry control.
    """)

    tester.check("""
        The panel shows the plan, the date credits reset, whether overage is on, the signed-in email
        and a working link to the portal. It says in plain words that credits last to the reset, or
        on which day they run out (in a warning tone).
    """)
    tester.check("""
        Daily History has a credits column. The Usage tab shows the real backend model that
        answered, not "default", and it never shows estimated token numbers presented as real.
    """)
    tester.check("""
        Each chart layer matches the channel, agent or model it is named after, and the layers add
        up to the same total as the table.
    """)
    tester.check("""
        Spend shows an origin (who asked) and a model split, and the two splits have different
        headers.
    """)
    tester.check("""
        Coming back to Overview is instant from a cached view. The numbers refresh at most every 5
        minutes, not on every visit.
    """)
    tester.check("""
        No credit is spent by the meter while the tab sits idle. The pill is dimmed and says why.
        When the sign-in has expired it says that instead of showing zeros.
    """)
    tester.check("""
        The pill recovers on the next poll after the new sign-in, with no reload, and no old value
        from the other identity is shown.
    """)
    tester.check("""
        The Usage page shows an error state with a retry control, not a spinner that never ends, and
        recovers once the network is back.
    """)

    tester.look_for("""
        Whether the credits shown in the panel and in the Usage page agree after every turn.
    """)
    tester.look_for("""
        Whether any page shows credits of a previous account for a moment after a re-sign-in.
    """)
    tester.look_for("How long the pill takes to update after a turn.")
