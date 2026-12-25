"""Story apps-dev-fleet-and-code-review, for an AI tester. It has no gate, so it only reports. README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic

from .presets import linux_and_mac


@agentic.story(
    priority="P1",
    sign_in="builder_id",
    operator_steps=["Sign a disposable GitHub account in (gh auth login) before the story."],
    known_issues="""
        #1588 #2174 #2275 #2309 #2482 #2510 #2537 #2613 #3094 #3866 #3907 #4064 #4565 #4845 #4907
        #5102 #5106 #5111 #5669 #8728 #8999 #9227 #10059 #10330 #10368 #14507 #18374 #19207 #19726
        #21831 #23690
    """,
    also={"persona": "contributor"},
)
@linux_and_mac
@agentic.budget(minutes=55)
@agentic.variant(
    "no-service-manager",
    change="""
        On a host without systemd or launchd running the gateway (started by hand), press Pull+Build
        and leave the page. The gateway restarts and the restart continues to the end.
    """,
    machines=["ubuntu-24.04-desktop"],
    known_issues="#2738 #4012",
)
def test_apps_dev_fleet_and_code_review(tester):
    """Run my dev fleet and review pull requests with the developer apps

    As a developer using Dev Fleet, Code Review Sage, Spec Builder and the other developer apps, I
    want long builds, reviews and specs to survive navigation and restarts and to refuse unsafe
    actions, so that I can trust them with real repositories.
    """
    tester.play("""
        Before the story clone several test repos into the Dev Fleet folder, some with merged
        branches and one with a dirty unmerged branch.
    """)
    tester.play("""
        In Dev Fleet press Prune merged on the large fleet; leave the page during Pull+Build; press
        Pull+Build twice.
    """)
    tester.play("In Prune, tick the dirty and unmerged kept row.")
    tester.play("Pull+Build a Python-only change; then one whose sync fails.")
    tester.play("Press Make Live, then Switch back.")
    tester.play("Open Dev Fleet at 390 px wide.")
    tester.play("Press Up and Open on a pod; then run pod up where the boot refuses.")
    tester.play("""
        In Code Review Sage, set github_hosts and review a test PR; after it finishes, Ask the
        reviewer a question.
    """)
    tester.play("Dismiss a finding with a reason, post the review, then undo.")
    tester.play('Filter by two labels; open the "Awaiting my review" tab.')
    tester.play("""
        In Spec Builder write a description in Chinese, approve the phases, run the tasks, then
        delete the spec.
    """)
    tester.play("Run Design Critique, restart the gateway, send again; make an Ask fail.")
    tester.play("In Research Lab run a campaign, fork it, delete one, and end one.")

    tester.check("""
        "Scanning for merged…" shows, progress reattaches after leaving, and the second press
        attaches to the running stepper (no 409).
    """)
    tester.check("Force is disabled for that row and the backend refuses it.")
    tester.check("No npm ci for the Python-only change; the failing sync shows the stderr reason.")
    tester.check("Switch back restores the previous target.")
    tester.check("Dev Fleet is usable at 390 px.")
    tester.check("A running pod is not reported failed; pod up ends early with the reason.")
    tester.check("The review runs and the reviewer answers with the PR's context.")
    tester.check("The dismissed finding is not posted and undo restores it.")
    tester.check("""
        The list narrows by either label (OR), and the tab shows PRs that request my review.
    """)
    tester.check("""
        The spec gets a valid name, the Tasks view updates, and only that spec is deleted, with
        errors shown in the dialog.
    """)
    tester.check("""
        The worker slot keeps its mode and stays out of the sidebar; the composer offers retry after
        the failed Ask.
    """)
    tester.check("""
        State badges show, the fork keeps its model, delete uses the in-app dialog, and ended reads
        ended, not failed.
    """)

    tester.look_for("Anything pushed to a remote that the user did not ask for.")
