"""Story remote-cloud-bring-my-crew, for an AI tester. It has no gate, so it only reports. ../../README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic


@agentic.story(
    priority="P2",
    sign_in="builder_id",
    operator_steps=["Approve the cloud crew's sign-in code with the test identity."],
    known_issues="#20254 #18593",
    also={"placement": "cloud"},
)
@agentic.machines("laptop-macos-aws", "laptop-linux-aws")
@agentic.budget(minutes=45)
def test_remote_cloud_bring_my_crew(tester):
    """Move the crew I already use on my laptop to a cloud crew

    As someone who has used Kiro Crew on my laptop for a while, I want my new cloud crew to start
    with my memory, agents, skills and settings, so that moving to the cloud does not mean starting
    over.
    """
    tester.play("""
        On the laptop crew, send "Remember that I deploy on Fridays.", add a custom agent and a
        skill, and schedule a daily job.
    """)
    tester.play("Launch a cloud crew from Settings → Remote Crew with defaults and sign it in.")
    tester.play("""
        Look for a way, in the launch screens, the crew's row or the guides, to bring what the
        laptop crew has to the cloud crew. Use it.
    """)
    tester.play("""
        On the cloud crew, ask "When do I deploy?" and check the custom agent, the skill and the
        scheduled job.
    """)

    tester.check("""
        The launch, or the crew's row afterwards, offers to bring over memory, agents, skills and
        settings, and says what it does not copy (secrets, channel tokens) and why.
    """)
    tester.check("""
        The way it offers works for a crew reached only through Session Manager, with no SSH.
    """)
    tester.check("""
        A scheduled job is not left running in both places without the user being asked.
    """)

    tester.look_for("""
        Today the guide's state-copy helper (scripts/sync-to-remote.sh) takes an SSH target, which a
        launched crew does not have; record what the user does instead.
    """)
