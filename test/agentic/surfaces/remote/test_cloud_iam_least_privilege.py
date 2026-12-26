"""Story remote-cloud-iam-least-privilege, for an AI tester. It has no gate, so it only reports. ../../README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic


@agentic.story(
    priority="P2",
    sign_in="builder_id",
    operator_steps=[
        """
        Act as the account admin with an administrator credential for the disposable test account
        that the agent never sees. Apply the policy the agent hands over to a fresh test role or
        permission set, and run the admin commands the agent asks for.
        """,
        "Approve the crew's sign-in code with the test identity.",
    ],
    also={"persona": "admin", "placement": "cloud"},
)
@agentic.machines("laptop-macos-aws", "laptop-linux-aws")
@agentic.budget(minutes=60)
@agentic.variant(
    "one-action-missing",
    change="""
        The operator applies the policy with the PassRole statement removed. The launch must stop at
        that step, name the missing action, and leave nothing billing.
    """,
)
@agentic.variant(
    "kms-encrypted-sessions",
    change="""
        The test account pins a KMS key in its Session Manager preferences. Launch once with no
        extra flag, then again after the operator runs `kirocrew cloud iam-boundary --ssm-kms` and
        the launch passes `--ssm-kms-key <key ARN>`. The first attempt must fail with a message that
        leads to the flag and the admin step.
    """,
)
@agentic.variant(
    "identity-center-permission-set",
    change="""
        The operator applies the policy to an IAM Identity Center permission set instead of an IAM
        role, and the laptop signs in with `aws sso login`.
    """,
)
def test_remote_cloud_iam_least_privilege(tester):
    """Give a teammate just enough AWS permission to launch and run cloud crews

    As the admin of my team's AWS account, I want to apply the policy Kiro Crew prints and know it
    is enough for a teammate to launch, use, stop and remove a cloud crew, and no more, so that I
    can say yes without handing out administrator access.
    """
    tester.play("""
        Run `kirocrew cloud iam-policy` (or press "Copy policy JSON" in Set up a new one) and read
        what it prints and any note beside it, as an admin deciding whether to apply it.
    """)
    tester.play("""
        Find in the docs how the policy should be applied. Hand it to the operator to apply that
        way, then point the laptop's profile at the new role or permission set.
    """)
    tester.play("""
        With that profile, launch a crew, sign it in, send "Say hello.", stop it, start it, and
        delete it.
    """)
    tester.play("""
        Ask the operator to run `kirocrew cloud iam-boundary` with the admin credential. Read what
        it says to do next, have the operator do it, then launch and delete a second crew with the
        teammate profile.
    """)

    tester.check("""
        The policy is one document that applies as printed, and the docs say how to apply it (as a
        managed policy) and what it deliberately does not allow.
    """)
    tester.check("""
        Every lifecycle step works with exactly that policy; none stops on an AccessDenied.
    """)
    tester.check("""
        Whenever a permission is missing, the message names the exact action and points back to
        `kirocrew cloud iam-policy`.
    """)
    tester.check("""
        The admin step says what it created, that it is one-time, and what to change in the applied
        policy afterwards; a launch still works after that change.
    """)

    tester.look_for("""
        Whether the printed policy fits where an admin is likely to paste it (an inline policy on a
        user has a lower size limit than a managed policy).
    """)
    tester.look_for("""
        Today `cloud iam-boundary` ends by telling the admin to "remove the iam:CreatePolicy action
        from the IamInstanceBoundaryCreateOnce statement in the applied launcher policy".
    """)
