"""Story workflows-task-runner-plans-and-runs, for an AI tester. It has no gate, so it only reports. README.md says how to read it.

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
        "Make ~/projects/demo a git repository with one commit.",
        "Be able to restart the gateway and to run git commands on the machine.",
        "For the last step, use a machine that has the KAS engine installed.",
    ],
    known_issues="""
        #175 #371 #7088 #7216 #19117 #19327 #11698 #10193 #3827 #5688 #265 #985 #17725 #29873 #19083
    """,
)
@linux
@agentic.budget(minutes=55)
def test_workflows_task_runner_plans_and_runs(tester):
    """I plan work in the Task Runner, run it unattended and recover when things go wrong

    As someone who gives the Task Runner a plan and goes away, I want it to run unattended inside a
    git worktree, report honestly what it checked, and recover from restarts and double clicks, so
    that I can come back to a result I can trust.
    """
    tester.play("""
        Open the Task Runner app. Pick the workspace folder ~/projects/demo (a git repository),
        write a plan of 3 steps, and click Export plan. Then import the exported file again.
    """)
    tester.play("""
        Turn on auto-approve and run the plan. In step 2 let the agent try a command that is on the
        deny list. Leave the screen.
    """)
    tester.play("While a plan is running, look at the progress rail after 1 of 3 steps is done.")
    tester.play("""
        Run a plan with no taskrunner.test_command set. Read what the report says about
        verification.
    """)
    tester.play("""
        When a run is finished, click "Continue in Chat", then go back and click it again.
    """)
    tester.play("""
        Double-click Execute on a new plan, and later double-click Restart and Discard on another.
    """)
    tester.play("""
        Start a run, restart the gateway while it works, and look at the run when the dashboard is
        back.
    """)
    tester.play("""
        Remove the run's worktree folder on disk (the operator runs git worktree remove), then click
        Restart on the run.
    """)
    tester.play("""
        Submit a plan with a folder that does not exist so that the submit fails. Look in the
        project folder for TASK_*.md files.
    """)
    tester.play("Open Settings, switch the Task Runner app off, and ask the chat to run task_run.")
    tester.play("""
        Set session.kas_delete_delay_secs to 120, run a task on the KAS engine, and read a finished
        step's session after 1 minute and after 3 minutes.
    """)

    tester.check("The exported plan is a YAML file that imports again and gives the same plan.")
    tester.check("""
        The run goes through unattended, and the denied command is still blocked and reported.
    """)
    tester.check('With 1 of 3 steps done the rail reads "1/3" and the bar shows 33%.')
    tester.check('With no test command, verification is reported as "skipped", never as passed.')
    tester.check("Both clicks open the same chat, and there is only one agent in it.")
    tester.check("""
        One click starts one run or one action. The buttons of that run are disabled until it
        settles.
    """)
    tester.check("After the restart the run keeps its worktree and the lessons it had learned.")
    tester.check("""
        The worktree is created again, or the restart is refused with a clear message. The run never
        goes on outside a git folder.
    """)
    tester.check("A failed submit leaves no TASK_*.md file in the project folder.")
    tester.check("""
        With the app off, the run does not start and the message says the Task Runner is disabled.
    """)
    tester.check("""
        The record of the finished step can still be read before the delay ends (2 minutes) and is
        deleted after it.
    """)

    tester.look_for("Whether the exported YAML has the same step order and names.")
    tester.look_for("""
        Whether the run stays on the branch it was given and leaves the main checkout clean.
    """)
