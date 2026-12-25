"""Story apps-aws-control, for an AI tester. It has no gate, so it only reports. README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic

from .presets import linux_and_mac


@agentic.story(
    priority="P2",
    sign_in="builder_id",
    operator_steps=[
        """
        Make an AWS CLI profile for an empty, disposable AWS account (never a personal or shared
        account) before the story, and leave the account empty afterwards.
        """,
    ],
    known_issues="#7184 #7825 #7983 #8116 #8456 #8475 #12159 #12381 #12473",
)
@linux_and_mac
@agentic.budget(minutes=35)
@agentic.variant(
    "shared-backup-account",
    change="""
        Point two installs at the same backup account and let the second overwrite one archive. The
        restore list labels each install, and restoring the overwritten archive shows a
        foreign-content confirm strip.
    """,
    known_issues="#9686 #10128",
)
def test_apps_aws_control(tester):
    """Use AWS Control to browse, back up and restore with my own AWS profile

    As someone who keeps files in my own AWS account, I want AWS Control to start from my existing
    profiles, move and upload files, and back up and restore safely, so that I can manage my storage
    from the dashboard without surprises on my bill.
    """
    tester.play("""
        Open AWS Control on a machine with no AWS profile; then register the staged profile under
        Add accounts.
    """)
    tester.play("""
        In the drive, drag a file onto a folder, drop a file from the OS, press Load more, and
        delete an object that is shared.
    """)
    tester.play("Queue a bucket confirmation, then disable the app before it runs.")
    tester.play("Set a backup keep count and let the nightly backup run with the drive unchanged.")
    tester.play("Open /aws-control/library on a phone browser and go into a folder and back.")

    tester.check("""
        It says "No accounts yet" and lets you register one of this machine's profiles on the same
        page.
    """)
    tester.check("""
        The file moves, the OS file uploads, the list appends, and the share is flagged before
        delete.
    """)
    tester.check("The queued action returns 403 and no bucket is created.")
    tester.check("""
        retentionUnclaimed is shown, old versions are retired, and nothing is uploaded for the
        unchanged drive.
    """)
    tester.check("Navigation pushes, and one back returns.")

    tester.look_for("Any AWS resource left in the test account after the story.")
