"""Story workflows-run-save-and-cancel, for an AI tester. It has no gate, so it only reports. README.md says how to read it.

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
        Be able to restart the gateway and to send a request to the workflow start endpoint and to a
        webhook, with the dashboard's access token.
        """,
    ],
    known_issues="""
        #245 #91 #12180 #5951 #16215 #18964 #10573 #1624 #10751 #26280 #26081 #26085 #26257 #25889
        #26088 #26013 #11795 #26019
    """,
)
@linux
@agentic.budget(minutes=55)
def test_workflows_run_save_and_cancel(tester):
    """I run a saved workflow from chat, watch it, cancel it and survive a restart

    As someone who automates multi-agent jobs as workflows, I want to start one from chat, see it
    live, cancel it, and keep its results across a restart, so that I can trust workflows with real
    work.
    """
    tester.play("""
        Ask the chat to run a small workflow that starts two agents (for example "Run a workflow
        that has one agent list ~/projects/demo and one summarise the README"). Reload the page when
        it is running.
    """)
    tester.play("""
        Click the launch card in the chat. Look at the Workflows panel and switch it to Graph mode
        while the run is going.
    """)
    tester.play("""
        Save the workflow. In a new message type `/workflow ` and read the menu. Type the first
        letters of the saved name, pick it from the menu, and send.
    """)
    tester.play("""
        Start a long workflow (agents that wait 2 minutes). Cancel it from the Workflows panel while
        the agents are running.
    """)
    tester.play("After it has finished, open the run tree of a finished workflow.")
    tester.play("""
        Start a long workflow, then restart the gateway while it runs. Open the chat that launched
        it and the run.
    """)
    tester.play("""
        Restart the gateway and, while it is still booting, immediately start a workflow from a
        terminal (the operator calls the workflow start endpoint in the first seconds).
    """)
    tester.play("""
        Write a workflow whose result is more than 4000 characters long (it returns a long report)
        and run it.
    """)
    tester.play("""
        Write a workflow that returns ctx.budget.remaining() with no budget set, once on its own and
        once inside a tuple, and run it.
    """)
    tester.play("""
        Write a workflow that calls ctx.agent with effort "high", and another with effort "extreme".
    """)
    tester.play("""
        Try to save a workflow that uses `"{0.__class__}".format`, one that rebinds its budget, and
        one declared as `async def workflow(ctx, x)`.
    """)
    tester.play("""
        Write a workflow that calls send_to_session with the id of one of your own chat tabs and run
        it.
    """)
    tester.play("""
        Trigger a workflow from a webhook with a title and a folder in the request (the operator
        sends it). Look for the new session in the chat list.
    """)

    tester.check("""
        The launch card and the completion card persist after the reload. Clicking a card opens the
        Workflows panel, and Graph mode lights up live as the agents work.
    """)
    tester.check("""
        Typing `/workflow ` lists the saved workflows, filtered by the letters typed. Picking one
        fills the message with `/workflow <slug> `, and sending it runs the workflow.
    """)
    tester.check("""
        Cancelling the workflow shows its agents that were running as stopped, not as still running.
    """)
    tester.check("The finished run tree shows the time each agent took.")
    tester.check("""
        After the restart, the chat that launched the workflow is told the run was interrupted. The
        results of the agents that had finished are kept.
    """)
    tester.check("""
        A workflow started while the gateway is booting gets an HTTP 503 with
        `workflow_initializing`, not a hang and not a lost run.
    """)
    tester.check("""
        A result of more than 4000 characters is shown as a labelled text preview with a pointer to
        workflow_result, where the whole text can be read.
    """)
    tester.check("""
        The run opens normally and the value is null, both on its own and inside a tuple. It does
        not fail.
    """)
    tester.check("""
        Effort "high" runs at high effort. The value "extreme" fails that step with a clear message.
    """)
    tester.check("""
        All three workflows are rejected when saved, and the error for the async def names the extra
        argument `x`.
    """)
    tester.check("send_to_session to a tab the user opened is refused with `not_creator`.")
    tester.check("""
        The fallback session named `workflow-<run_id>` has the title and is in the folder that the
        webhook asked for.
    """)

    tester.look_for("""
        Whether the cancelled run can still be opened and shows what ran before the cancel.
    """)
    tester.look_for("Whether the launch card shows the right state after a restart.")
