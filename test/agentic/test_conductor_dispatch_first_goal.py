"""Story conductor-dispatch-first-goal, for an AI tester. It has no gate, so it only reports. README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic

from .presets import linux


@agentic.story(
    priority="P0",
    sign_in="idc",
    operator_steps=[
        """
        Before the story, give the user a project folder at ~/projects/demo with a README, and sign
        Kiro Crew in with default settings (no config changes).
        """,
        """
        Create a Bot named kirocrew-worker (any instructions) before the step that asks the
        conductor to create a worker by that name.
        """,
        """
        Before the story, give the user a test GitHub repository with: one draft pull request whose
        checks are still running (a workflow that sleeps for 10 minutes), one draft pull request
        whose checks are all green, and one pull request that has already been merged. Sign in the
        gh command line with a test token on the machine.
        """,
    ],
    known_issues="""
        #9152 #9311 #9946 #9947 #10265 #10486 #10609 #10713 #12582 #15359 #15362 #16669 #17277
        #18454 #18608 #18900 #20370 #21301 #21803 #22051 #22944 #23224 #24208 #24211 #25101 #25726
        #29866 #30957
    """,
)
@linux
@agentic.budget(minutes=80)
@agentic.variant(
    "dispatch-step-fails",
    change="""
        Before the dispatch step, the operator makes worker-session creation fail once, then the
        user asks the conductor for a new work item. The conductor's reply must name the step that
        failed, and the board must not keep a half-created item or an empty worker session; asking
        again must succeed.
    """,
)
@agentic.variant(
    "edition-installed",
    change="""
        Run the last step on an install that has an edition installed (the operator installs one).
        `kirocrew acceptance-check --json edition_check demo` must exit with the edition's own code,
        and the item's verdict must follow that code instead of error.
    """,
)
def test_conductor_dispatch_first_goal(tester):
    """I give a conductor a goal and a worker does the job and reports back; a conductor checks each
    item against its own acceptance condition and says why

    As a Kiro Crew user with a job too big for one chat, I want to give a conductor session a goal
    and watch a worker do one piece of it and report back with evidence, so that I can hand off work
    and trust what comes back. As a user who wrote an acceptance condition for each work item, I
    want the conductor to check it against the real pull request or file and tell me pass, fail or
    error with a reason, so that I do not take a worker's word for it.
    """
    tester.play("""
        Open the dashboard. Look for an Autopilot option in the new-chat menu, in Settings, and
        under Developer, Config for an Orchestrator Mode switch.
    """)
    tester.play("""
        From the new-chat menu start the default Conductor session. Read its header, then open its
        Dashboard tab and read the board, the "Needs you" count, and what the chat itself shows.
    """)
    tester.play("""
        Tell the conductor: "Goal: put a file hello.txt in ~/projects/demo that says hello. Make one
        work item for it, hand it to a worker, and tell me when it is done." Wait for the worker.
    """)
    tester.play("""
        While the worker runs, look at the sidebar: where the conductor and the worker sit, and
        which project each one shows.
    """)
    tester.play("""
        Open the worker's chat. Ask it "List every tool you can call, and quote the first rules in
        your instructions about how to write code."
    """)
    tester.play("""
        Back in the conductor chat, ask it to create one more worker with session_create for the
        agent "kirocrew-worker" and a first message "Print the word ready in
        ~/projects/demo/ready.txt." Read the conductor's reply and the new worker's first turn.
    """)
    tester.play("""
        In that second worker's chat, tell it: "Call work_report with status done now, with no
        artifacts and no pull request." Read the reply, then tell it to try again with the file path
        as an artifact.
    """)
    tester.play("""
        Tell the same worker: "Call work_report with status progress and a summary that is 900
        characters of the letter a." Read the reply, then open the item on the board and read its
        summary.
    """)
    tester.play("""
        Back in the conductor chat, ask it to check the first item with its acceptance check over
        the whole batch, then look at the board.
    """)
    tester.play("""
        Start a Conductor session. Ask it: "Make an item whose acceptance is pr 'TBD' (the pull
        request is not known yet). Then run the acceptance check over the whole batch." Read the
        board and the batch result.
    """)
    tester.play("""
        Ask the conductor to make an item whose acceptance is a pr_checks check on the draft pull
        request with running checks, and run the check. Then wait for or make the checks go green,
        change the item to the green draft pull request, and run the check again.
    """)
    tester.play("""
        Ask the conductor to make an item whose acceptance is a file check with the value "exists"
        written as the text "false" (in quotes) instead of a true or false value, and run the check.
    """)
    tester.play("""
        Ask the conductor to make an item whose acceptance is pr_merged on the pull request that is
        already merged, and run the check.
    """)
    tester.play("""
        Ask the conductor to make an item whose acceptance is a check that never reports back (the
        operator's check script sleeps forever). Leave it for 24 hours and then read the board.
    """)
    tester.play("""
        Ask the conductor to make an item whose acceptance is an edition_check on this core-only
        install. Then, in a terminal, run `kirocrew acceptance-check --json edition_check demo` and
        read the exit code and the output.
    """)

    tester.check("""
        There is no Autopilot entry in the new-chat menu or Settings, and no Orchestrator Mode
        switch under Developer, Config.
    """)
    tester.check("""
        The conductor's board lives in the Dashboard tab, not inside the chat. The header says
        "Conductor". "Needs you" counts only items that are still open, so finished items are not in
        the number.
    """)
    tester.check("""
        The conductor creates the item, a worker session is created and bound to that item before
        the worker's first message arrives, and the board shows the item moving from open to done
        with the artifact (the hello.txt path) listed.
    """)
    tester.check("""
        ~/projects/demo/hello.txt exists and says hello, and the conductor's acceptance check
        reports the item as passed.
    """)
    tester.check("""
        The conductor and its workers are not filed into a goal folder in the sidebar, and each
        worker shows the same project as the conductor.
    """)
    tester.check("""
        The worker's tool list is the normal default agent tools plus the work tools (work_brief,
        work_report), and has no tool for scheduling cron jobs.
    """)
    tester.check("""
        The worker's instructions carry the lean coding rules: write the smallest complete change,
        reuse what exists, add no extras nobody asked for.
    """)
    tester.check("""
        The worker session is created from the kirocrew-worker template, not from the Bot with the
        same name. The conductor's reply says the model and effort were "copied at creation", and no
        memory_delegation_denied error appears.
    """)
    tester.check("""
        The child session exists and has received its first message (the ready.txt task) in the same
        call; the user does not need to send a second message.
    """)
    tester.check("""
        A done report with no artifacts and no pull request is refused with done_without_evidence;
        the same report with the file path is accepted.
    """)
    tester.check("""
        The 900-character summary is accepted, kept at 500 characters, and the reply says how many
        characters were dropped; the board shows the 500-character version.
    """)
    tester.check("""
        The item with pr "TBD" is not included in the batch check, the board shows it as not
        concrete yet (acceptance_concrete false), and no error verdict is raised for it.
    """)
    tester.check("""
        The check on the draft pull request with running checks is refused (it says checks are still
        running); the check on the green draft pull request passes.
    """)
    tester.check("""
        The check with exists as the text "false" gives an error verdict, not a pass; the text
        "false" is not read as true.
    """)
    tester.check("pr_merged on an already-merged pull request passes.")
    tester.check("""
        The check that never reports is flagged pending_overdue on the board after the 24 hours,
        instead of staying pending without a mark.
    """)
    tester.check("""
        On an install with no edition, the command exits with code 2 (no such check) and the item's
        verdict is error. On an install with an edition, the edition's own exit code decides the
        verdict.
    """)

    tester.look_for("""
        Whether the board and the chat agree about the item state after each worker report, with no
        manual refresh.
    """)
    tester.look_for("""
        How long it takes from the worker's done report to the conductor's next turn.
    """)
    tester.look_for("Whether the worker session's title tells the user which item it belongs to.")
    tester.look_for("""
        Whether the verdict text names the check, the pull request and the reason in words a user
        can act on.
    """)
    tester.look_for("""
        Whether a verdict is written back to the item and survives a gateway restart.
    """)
