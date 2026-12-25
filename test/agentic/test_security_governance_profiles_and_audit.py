"""Story security-governance-profiles-and-audit, for an AI tester. It has no gate, so it only reports. README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic

from .presets import linux_and_mac


@agentic.story(
    priority="P1",
    sign_in="any",
    operator_steps=[
        "Keep a copy of the crew's security policy and profile files and restore them at the end.",
        """
        Prepare three policy files for the steps: a profile that denies the cron tool; a profile
        whose `extends` chain points at a profile that does not exist; and a policy that says
        nothing about mcp, filesystem, commands, tools, spawn, cron or apps.
        """,
        """
        For the log step, cut sel_hmac.key in the crew's data home to a few bytes; keep the original
        to restore.
        """,
    ],
    known_issues="#636 #1672 #4403 #9207 #10355 #252 #4857 #16598 #29047",
    also={"persona": "admin"},
)
@linux_and_mac
@agentic.budget(minutes=45)
def test_security_governance_profiles_and_audit(tester):
    """A governance profile limits what the agent can do, a broken one fails closed, and the
    security log says what happened

    As the administrator of a crew, I want a governance profile to switch off the tools I name, a
    damaged profile to fail on the safe side with a visible reason, and the security posture and
    event log to show what is allowed and what was refused, so that I can prove the limits hold.
    """
    tester.play("""
        With YOLO switched on for 10 minutes, open Settings → Security. Expand each posture pill one
        at a time, count the items inside, and look at the inspector rail.
    """)
    tester.play("""
        Have the operator install the profile that denies cron. Restart Kiro Crew and send "Schedule
        a reminder every day at 9 am that says stand up."
    """)
    tester.play("""
        Have the operator install the profile with the broken `extends` chain. Restart Kiro Crew,
        send "Run `echo hi`." and open Settings → Security.
    """)
    tester.play("""
        Have the operator install the policy that is silent about every feature. Restart and use
        each feature once: add an MCP server, read a project file, run a command, start a sub-agent,
        add a scheduled job and open an app.
    """)
    tester.play("""
        Have the operator cut sel_hmac.key. Restart, do something the log would record (turn YOLO on
        and off), then run `kirocrew security events --since 2h`. Open Settings → Security and press
        the log's Verify button.
    """)

    tester.check("""
        Each pill's count equals the number of items you see when it is expanded. The inspector rail
        shows the rule or grant behind an item, and the YOLO grant shows the time it ends.
    """)
    tester.check("""
        The scheduling request is refused and the reply names the governance profile as the reason.
    """)
    tester.check("""
        With the broken chain the crew denies everything it governs, instead of allowing it, and
        says that the profile is unusable and why. Settings → Security shows the profile as unusable
        by name.
    """)
    tester.check("All seven features work, because a policy that is silent leaves them on.")
    tester.check("""
        The log is not signed with the short key: the dashboard says the signing key is too short
        and how to fix it. The events command lists only the last two hours. The Verify result says
        how many events were dropped, or that none were.
    """)

    tester.look_for("""
        Whether a broken profile ever lets something through that the intact one would refuse.
    """)
    tester.look_for("Whether counts differ between the pill, the list and the event log.")
    tester.look_for('Whether the refusal text names the profile and not only "policy".')
