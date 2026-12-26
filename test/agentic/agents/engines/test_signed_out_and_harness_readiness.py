"""Story providers-signed-out-and-harness-readiness, for an AI tester. It has no gate, so it only reports. ../../README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic

from ...presets import linux_and_mac


@agentic.story(
    priority="P0",
    sign_in="builder_id",
    preconditions={"machine": "crew-installed", "kiro_cli": "signed-in"},
    operator_steps=[
        """
        Before the story sign Kiro CLI in with the test identity and install a Kiro CLI release that
        offers its v3 agent.
        """,
        """
        For the lapse step the operator expires the Kiro sign-in on the box (a stored session that
        is past its end, or deleted) while Kiro Crew keeps running.
        """,
    ],
    known_issues="#19090 #19675 #606 #1944 #25350 #25808 #22161 #25552",
)
@linux_and_mac
@agentic.budget(minutes=40)
@agentic.variant(
    "kiro-cli-v2-only",
    change="""
        Install a Kiro CLI that only has the v2 agent and set `agent.acp_backend` to "kiro". Restart
        Kiro Crew and send "Say hello." The chat stays on Kiro CLI and no note about moving to Kiro
        Agent is shown.
    """,
    machines=["ubuntu-24.04-desktop"],
    known_issues="#25350 #25808",
)
@agentic.variant(
    "enterprise-kas-cannot-start",
    change="""
        On an enterprise build, leave the harness at its default (Kiro Agent). Make the engine
        unable to start by renaming its binary in Kiro Crew's data folder, then start the gateway.
        Kiro Agent must be the default, and the gateway must refuse to start with a message that
        names the fix. It must not fall back to Kiro CLI on its own.
    """,
    machines=["ubuntu-24.04-desktop"],
    known_issues="#29284",
)
def test_providers_signed_out_and_harness_readiness(tester):
    """Signed out or half set up: what the Kiro Agent and Kiro CLI harnesses tell me

    As someone whose Kiro sign-in lapsed or who never signed in, I want every page and every harness
    to say plainly what is wrong and how to fix it, so that I am not left with a timeout, a tab
    storm or a vague error.
    """
    tester.play("""
        Install Kiro Crew and sign in with the test identity. With the default Kiro Agent as the
        harness, have the operator expire the Kiro sign-in. Open the Chat, Schedule, Usage and
        Settings pages one by one and read any banner. Dismiss the banner on one page, reload it,
        and look again. Look for an "Ask the agent" button on the banner.
    """)
    tester.play("""
        Sign out of Kiro completely (a fresh profile that has never signed in) and start Kiro Crew
        with the Kiro CLI harness chosen. Read the screen. Count how many browser tabs open during
        the next minute. Read the commands the gate shows.
    """)
    tester.play("Do the same with the default Kiro Agent harness chosen.")
    tester.play("""
        Sign in again. In a terminal run `kiro-cli logout`, so that Kiro CLI's own sign-in is gone
        while Kiro Crew is on the Kiro CLI harness. Open Settings → Chat and open the model picker.
    """)
    tester.play("""
        Sign in with Kiro CLI again. In the config file set `agent.acp_backend` to "kiro" with a
        Kiro CLI that offers its v3 agent. Restart Kiro Crew, send "Say hello." in the dashboard,
        then run `kirocrew chat` in a terminal and send "Say hello." there. Restart once more.
    """)
    tester.play("""
        Make a custom agent spec file that sets both `includeMcpJson` and `useLegacyMcpJson` to
        true. On the Kiro CLI harness start a chat with that agent.
    """)

    tester.check("""
        Every page shows a banner that says to sign in again in Settings. Dismissing it hides it on
        that page for that cause only. It returns for a different cause, and there is no "Ask the
        agent" button, because the agent cannot run without a sign-in.
    """)
    tester.check("""
        With the Kiro CLI harness there is one sign-in flow and no burst of browser tabs. The gate
        shows `kiro-cli login` and `kiro-cli login --use-device-flow --license pro`.
    """)
    tester.check("""
        With the default Kiro Agent harness there is no Kiro CLI gate and no tab storm; the screen
        leads straight to the in-app sign-in.
    """)
    tester.check("""
        The picker says to run `kiro-cli login`, in those words, rather than staying empty or
        showing a generic error.
    """)
    tester.check("""
        The dashboard and `kirocrew chat` both use Kiro Agent. A short bell note says so once for
        the install and does not come back on the second restart.
    """)
    tester.check("""
        The error says that Kiro CLI refused the agent file and suggests `kiro-cli agent validate`,
        and not just "failed to start".
    """)

    tester.look_for("How many seconds pass between the sign-in expiring and the first banner.")
    tester.look_for("Whether the banner's wording changes between pages for the same cause.")
    tester.look_for("Whether any page still spins instead of showing the banner.")
