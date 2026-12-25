"""Story monitors-watch-a-pull-request, for an AI tester. It has no gate, so it only reports. README.md says how to read it.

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
        Give the tester the full URL of PR A and PR B in the test repository and the second test
        account used to review.
        """,
        "For the GraphQL step, supply a token whose GraphQL quota is already used up.",
    ],
    known_issues="""
        #5886 #7634 #8326 #22299 #14733 #13394 #22624 #6071 #12499 #14480 #11455 #4386 #22200 #12033
        #263 #519 #8122 #8201 #13759 #22484
    """,
)
@linux
@agentic.budget(minutes=50)
@agentic.variant(
    "slack-thread-revise",
    change="""
        Instead of the dashboard chat, start from a Slack thread linked to a chat: ask the agent in
        the thread to babysit PR A, then ask it to change the interval and the wake criteria with
        `monitor_update`. The loop must keep firing in the same thread, the revision must show in
        the popover, and the cycle count must be the same as before the change (not back to 0).
    """,
)
@agentic.variant(
    "slack-pr-merges",
    change="""
        In a Slack-linked chat, babysit PR B, then merge PR B yourself. The final message in the
        thread must say that the PR was merged (not that the loop ran out of cycles), and the watch
        must end, with nothing re-armed.
    """,
)
@agentic.variant(
    "azure-devops-verdict-edit",
    change="""
        The operator provides a test Azure DevOps project with a pull request that carries a verdict
        comment from another account. Watch that PR in a chat, then edit the verdict comment in
        place. The chat must be woken by the edit and name the comment.
    """,
    known_issues="#22484",
)
def test_monitors_watch_a_pull_request(tester):
    """I ask the agent to watch my pull request and wake only when something real happens

    As someone who waits on a pull request, I want the agent to watch it cheaply and wake only for
    real changes, so that I get told when checks go green, a reviewer comments or the PR merges,
    without paying for a loop of empty turns.
    """
    tester.play("""
        Before the story, sign Kiro Crew in, make a test repository on GitHub with two open pull
        requests (PR A with a check that passes after about 5 minutes, PR B that nobody touches),
        and sign the gateway in to GitHub. Open a chat in a local clone of the repository.
    """)
    tester.play("""
        Ask the agent: "Babysit PR A <its full URL> every 2 minutes." Name the PR by its full web
        address, not a number. Then leave PR A untouched for at least 5 intervals. Note the chat's
        turns and credit use before and after, and read the gateway log lines for the probes.
    """)
    tester.play("""
        In a second chat, ask the agent to watch PR A with a plain PR watch and no wake criteria.
        Let its checks finish green.
    """)
    tester.play("""
        On PR A, cancel one running check and re-run it (for example from the Actions page, "Cancel
        workflow" then "Re-run all jobs"). Look at the chat and the watch after the cancelled row
        appears.
    """)
    tester.play("""
        On PR A write a comment as a person (not the bot). Then have the bot edit one of its own
        comments on PR A in place, without posting a new one. Look at the chat after each.
    """)
    tester.play("""
        In a third chat ask the agent to call `monitor_start` where the PR's full URL is given only
        in `judge.targets`, with the criteria "wake me when a reviewer asks for changes". Then, on
        PR A, submit a "Request changes" review as a second test account.
    """)
    tester.play("""
        In a fourth chat ask the agent to start a structured monitor on PR B, which nobody touches.
        Leave it for the full time the watch allows.
    """)
    tester.play("""
        In a fifth chat ask the agent to babysit PR B with a runtime budget of 10 minutes, and wait
        for it to end.
    """)
    tester.play("""
        As the operator, give the gateway the GitHub token whose GraphQL quota is already used up,
        then ask the agent to watch PR A.
    """)

    tester.check("""
        While the PR does not change, the chat has no new agent turns, no judge calls and no credits
        spent. Only the quiet probe lines appear in the gateway log.
    """)
    tester.check("""
        With no wake criteria, the plain PR watch still wakes the chat when the checks settle green,
        and the message says so (the PR is green).
    """)
    tester.check("""
        A check that was cancelled and then re-run is not treated as a failure: no "checks failed"
        wake appears for the cancelled row, and the watch waits for the re-run.
    """)
    tester.check("""
        The chat is woken by the human's comment and again by the in-place edit of the bot's
        comment; each wake names the comment it is about.
    """)
    tester.check("""
        A monitor whose PR is only in `judge.targets` still observes that PR and wakes the chat
        according to its criteria when the review asks for changes.
    """)
    tester.check("""
        A PR that never changes is retired by the monitor with the verdict_stall reason and the chat
        is told it stopped watching and why. It is not left armed forever.
    """)
    tester.check("""
        The babysit loop on an unchanged PR stops on its own with a message that says whether it
        ended for no progress or because the runtime budget ran out.
    """)
    tester.check("""
        With the GraphQL quota exhausted, the probes carry on through the REST API; the watch stays
        armed and still notices a change on the PR.
    """)

    tester.look_for("""
        How much each idle interval costs, from the gateway log counts and the credit display
        together.
    """)
    tester.look_for("""
        Whether the wake message names the PR by its full URL and the kind of change.
    """)
