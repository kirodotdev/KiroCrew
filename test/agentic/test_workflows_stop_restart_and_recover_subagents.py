"""Story workflows-stop-restart-and-recover-subagents, for an AI tester. It has no gate, so it only reports. README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic

from .presets import linux


@agentic.story(
    priority="P1",
    sign_in="idc",
    operator_steps=[
        """
        Before the story, sign Kiro Crew in with a working model backend, and give the user a small
        project folder at ~/projects/demo with a README and a few text files.
        """,
        """
        Be able to restart the gateway, and to send an HTTP DELETE to the dashboard's local address
        with its access token.
        """,
        "For the Slack variant, connect a Slack conversation that can message the crew.",
    ],
    known_issues="""
        #208 #8327 #16390 #25057 #25014 #24714 #13317 #17735 #18078 #25193 #298 #15670 #19095 #20456
        #7477 #7325 #26021 #15962 #20675
    """,
)
@linux
@agentic.budget(minutes=50)
@agentic.variant(
    "restart-from-slack-conversation",
    change="""
        Repeat the restart steps from a Slack conversation connected to the crew (the same works for
        a Discord channel). The "cut off by restart" notice must land in that Slack conversation's
        tab, with its result path or resume handle, and not in the dashboard's own chat.
    """,
)
def test_workflows_stop_restart_and_recover_subagents(tester):
    """I stop, restart and recover running sub-agents without losing their results

    As someone who sometimes has to stop work or restart the gateway while sub-agents run, I want
    stops to be clean and results to survive a restart, so that nothing starts later by surprise and
    nothing finished is lost.
    """
    tester.play("""
        Ask the chat for 3 sub-agents that each wait about 2 minutes. When they run, click Stop on
        one of them.
    """)
    tester.play("""
        Ask for enough sub-agents to fill the cap and leave a few queued. Click Stop all, then wait
        2 minutes and check that no queued row starts later.
    """)
    tester.play("""
        Ask for a queued wave again. In the Subagents panel, release one queued spawn (ask the chat
        to call spawn_release with its id). For another queued one, the operator sends DELETE
        /api/spawn/{id} to the dashboard's local address.
    """)
    tester.play("""
        Ask for a sub-agent that needs your approval to start, and leave the approval unanswered for
        several minutes. Read its status and chip, and the elapsed time on its row. Send an ordinary
        message to the chat in the meantime.
    """)
    tester.play("""
        Close the dashboard tab and the other tabs, ask the operator to trigger a spawn from the CLI
        (kirocrew spawn run) with no tab open, and read the answer.
    """)
    tester.play("""
        Start two sub-agents that share a run. Press the hard Stop on the parent chat and read the
        sub-agent cards.
    """)
    tester.play("""
        Start a sub-agent that works for about 3 minutes from a dashboard chat. Restart the gateway
        while it runs. Open the chat's own tab after the dashboard returns.
    """)
    tester.play("Restart the gateway a second time and check the tab again.")
    tester.play("""
        Start 3 sub-agents that finish while the gateway is down. The operator stops the gateway as
        soon as they all finish but before their results are delivered, then starts it again.
    """)
    tester.play("""
        Fail one sub-agent by retrying a bad request, then click "Retry failed" on it, and
        double-click that button.
    """)

    tester.check("""
        Stop on one sub-agent cancels only that one, and its card says "Cancelled by user". The
        others keep running.
    """)
    tester.check("""
        Stop all stops the running and the queued sub-agents, with a neutral "stopped" status, and
        no queued row starts afterwards.
    """)
    tester.check("""
        A released spawn and a deleted spawn are both cancelled, and neither ever starts.
    """)
    tester.check("""
        An unanswered spawn approval shows "waiting for approval" in the status and the chip, never
        "running". The row's elapsed clock still shows. When it is cleaned up, the message says the
        approval was never answered and the sub-agent never started. Ordinary messages sent in the
        meantime are answered, not held.
    """)
    tester.check("""
        With no dashboard tab open, the spawn is refused at once and the message says there is
        nobody to approve it.
    """)
    tester.check("""
        The hard Stop stops the shared runs too, and the sub-agent cards show "interrupted".
    """)
    tester.check("""
        After the restart, the chat's own tab shows a notice that the sub-agent was "cut off by
        restart", with the result path or a resume handle. The parent is told it can continue the
        work.
    """)
    tester.check("The same notice is not announced again after the second restart.")
    tester.check("""
        After the restart the user gets one digest of the orphaned results, and every result is
        delivered once, never twice and never dropped.
    """)
    tester.check("""
        "Retry failed" retries the sub-agent once. A double-click does not start two retries and
        does not show a false error toast.
    """)

    tester.look_for("""
        Whether the "cut off by restart" notice lands in the tab that started the sub-agent and not
        in another chat.
    """)
    tester.look_for("""
        Whether the resume handle in the notice can be pasted into a new message and works.
    """)
