"""Story security-enterprise-policy-locks, for an AI tester. It has no gate, so it only reports. README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic


@agentic.story(
    priority="P2",
    sign_in="any",
    preconditions={"machine": "crew-installed", "kiro_cli": "signed-in"},
    operator_steps=[
        """
        Use the enterprise edition of Kiro Crew and a disposable test organisation policy. Keep the
        original policy and restore it after each step.
        """,
        """
        Prepare policy variants, each set one at a time: one that limits the regions where an app
        may be published to a short list and names the sites for sharing; one that turns off the
        commands feature only; and one that sets updates.unattended_apply to false.
        """,
        """
        Have a test update ready that the crew can see as newer than the installed build, and
        auto-update switched on.
        """,
    ],
    known_issues="#23968 #24499 #23703 #24370 #24343 #24498 #23718 #24340 #26850 #30825",
    also={"persona": "admin"},
)
@agentic.machines("ubuntu-24.04-server")
@agentic.budget(minutes=45)
@agentic.variant(
    "container-without-user-namespaces",
    change="""
        Run the enterprise edition in a container that has no user namespaces (the operator provides
        it) with no sandbox.min_level in the policy. It must boot and say in the log and Settings
        that it runs through an audited carve-out. Add sandbox.min_level to the policy: it must
        refuse to boot and say why.
    """,
    known_issues="#25885 #23700",
)
@agentic.variant(
    "organisation-sandbox-floor",
    change="""
        Where the organisation's reply to the crew sets crew_sandbox_min_level, check that the floor
        is applied and a user can tighten the level but not loosen it. Then set an unknown value for
        it: no floor may be set, and a warning must say the value was not understood.
    """,
    known_issues="#30635",
)
def test_security_enterprise_policy_locks(tester):
    """In a managed (enterprise) install my organisation's policy locks the settings it names and
    nothing else

    As an employee using Kiro Crew that my organisation manages, I want the settings the
    organisation controls to show as locked with the reason, the rest of the product to keep
    working, and updates to follow the rules it set, so that I know what I can change and nothing is
    silently turned off or on.
    """
    tester.play("""
        On a machine where kiro-cli is not signed in, start the enterprise edition from a terminal
        and read what it prints. Run `echo $?`. Then sign in, open the dashboard, open any dialog,
        and have the operator sign kiro-cli out so the policy locks again while the dialog is open.
    """)
    tester.play("""
        In Settings try to turn on the local tunnel, the app developer mode and any remote placement
        choice and the update simulator. Then stop Kiro Crew, set the environment variable
        KIROCREW_DEV_MODE=1 and start it again.
    """)
    tester.play("""
        With the publish-region policy in place, deploy an app to a region that is not in the list.
        Then deploy it to a different kind of target. Open the app's share menu.
    """)
    tester.play("""
        With the commands feature turned off by policy, ask the agent to read a project file and to
        call a read-only MCP tool.
    """)
    tester.play("""
        With updates.unattended_apply set to false and auto-update on, let the test update appear.
        Wait 10 minutes. Read the update badge, then press Update. Open About and look at the
        auto-update switch.
    """)

    tester.check("""
        Without a sign-in the enterprise edition stops at boot with exit status 1 and a message that
        says how to fix it (sign in with kiro-cli). When the policy relocks with a dialog open, a
        notice appears above the dialog, cannot be clicked through and gives the fix, and the page
        does not go blank.
    """)
    tester.check("""
        The tunnel, the developer mode and the remote and update-simulator choices show as locked
        with the words "locked by policy" and the reason. Setting KIROCREW_DEV_MODE=1 does not turn
        developer mode on.
    """)
    tester.check("""
        The deploy to the unlisted region and the deploy to another target are refused while the
        list is set, and the share menu offers only the sites the policy names.
    """)
    tester.check("""
        Reading a file and calling a read-only tool work even though commands are off, and the
        Settings page says only commands are restricted.
    """)
    tester.check("""
        No update is installed by itself. The badge lights up when the update is ready, pressing
        Update applies it, the About switch is disabled with a note, and the notice names the policy
        file that holds the rule.
    """)

    tester.look_for("Whether a locked setting says who locked it and why.")
    tester.look_for("Any feature that turns off although the policy did not name it.")
    tester.look_for("Whether the page ever blanks when the policy changes under an open dialog.")
