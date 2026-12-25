"""Story monitors-other-watch-kinds, for an AI tester. It has no gate, so it only reports. README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic

from .presets import linux


@agentic.story(
    priority="P1",
    sign_in="idc",
    known_issues="""
        #5305 #5186 #15414 #12781 #19348 #10588 #9847 #9221 #10594 #8919 #19721 #2450 #24513 #28367
    """,
)
@linux
@agentic.budget(minutes=40)
@agentic.variant(
    "webex-monitor",
    change="""
        Link a test Webex space to a chat, arm a monitor from that space, then ask the agent to call
        `monitor_inspect` on it and `monitor_stop` on it. Inspect must report the Webex monitor's
        state and stop must stop it; neither may say "not found".
    """,
)
@agentic.variant(
    "edition-with-extra-kind",
    change="""
        On a machine with an edition installed that registers an additional PR-shaped monitor kind,
        ask the agent to call `monitor_watch` with that kind. The kind must be listed at runtime and
        arm, and the core kinds (the four PR and MR kinds) must still work the same as before the
        edition was installed.
    """,
    known_issues="#28367",
)
def test_monitors_other_watch_kinds(tester):
    """I watch more than one kind of thing: merge requests, the work ledger, other editions'
    monitors

    As someone who watches things besides GitHub pull requests, I want every kind of monitor to arm,
    wake and stop in the same way, so that I can trust one set of rules whatever I watch.
    """
    tester.play("""
        Before the story, sign Kiro Crew in, make a project folder ~/projects/demo, and open a chat
        in it. Have a test GitLab merge request URL and a test GitHub pull request (unchanged)
        ready.
    """)
    tester.play("""
        Ask the agent: "Watch this merge request <the GitLab MR's full URL>." Then ask it to watch
        the unchanged GitHub PR too and wait for 3 intervals. Look at the chat's turns.
    """)
    tester.play("""
        Ask the agent to start a structured monitor on the demo folder without setting
        `max_agent_turns`. Make the folder change enough that the monitor wakes the agent more than
        8 times (change a file, wait for the wake, repeat 9 times).
    """)
    tester.play("""
        In a conductor chat, ask the agent: "Arm a monitor on the work ledger." The agent calls
        `monitor_start` with `watch="work-ledger"`. Dispatch one worker and wait until the worker
        reports done.
    """)
    tester.play("""
        Ask the agent: "Which kinds of PR or MR can monitor_watch watch?" Then, as the operator, try
        to arm a `github_workflow_run` monitor through the dashboard's monitor endpoint. After that,
        arm a normal PR monitor on the unchanged PR and change the PR so that it wakes.
    """)
    tester.play("""
        In a chat that was started by an older version and still has a legacy timer loop, ask the
        agent to call `monitor_inspect`, then `monitor_stop`, on that legacy timer loop.
    """)
    tester.play("""
        In a chat of a crew member's own session, ask the agent to start its own loop. As the
        operator, then make a scheduled job (cron) and an app try to arm a loop for that same
        member.
    """)
    tester.play("""
        In a Research Lab (a crew with a conductor and workers), ask one worker to stop its own
        loop. Look at how that worker is shown afterwards.
    """)

    tester.check("""
        The GitLab merge request arms, and the answer says it is watching it. The unchanged GitHub
        PR spends no agent turn while nothing changes.
    """)
    tester.check("""
        The monitor without `max_agent_turns` is not stopped after the 8th wake; it carries on past
        8 wakes until something else ends it.
    """)
    tester.check("""
        The conductor wakes within a few seconds of the worker's "done" report. While nothing
        changes, the ledger monitor's ticks cost no agent turn and no credits.
    """)
    tester.check("""
        `github_workflow_run` is refused (the endpoint answers 400), and `monitor_watch` lists only
        the four PR and MR kinds. The PR monitor's wake names its kind: "[Monitor wake] … pull
        request <url>".
    """)
    tester.check("""
        `monitor_inspect` reports the legacy timer loop's state and `monitor_stop` stops it;
        afterwards inspect says it is stopped.
    """)
    tester.check("""
        The member's own loop answers "armed". The cron-started and app-started attempts are
        refused, and each refusal names where the attempt came from (cron or app).
    """)
    tester.check("""
        The worker that stops its own loop is not flagged unreachable, and keeps its normal state.
    """)

    tester.look_for("""
        Whether the list of kinds the agent reports matches the list the dashboard shows when arming
        by hand.
    """)
    tester.look_for("""
        Whether the wake text for a merge request says merge request, not pull request.
    """)
