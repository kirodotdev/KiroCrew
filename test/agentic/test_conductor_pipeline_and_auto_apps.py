"""Story conductor-pipeline-and-auto-apps, for an AI tester. It has no gate, so it only reports. README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic

from .presets import linux


@agentic.story(
    priority="P2",
    sign_in="idc",
    operator_steps=[
        """
        Before the story, give the user a test GitHub repository with: a labelled issue that is
        mentioned in an open pull request without the words Fixes or Closes; a small Python project
        with a pytest suite; and a security scan result file that has one known false positive
        recorded. Sign in the gh command line with a test token. Install the pipeline apps from the
        Apps page.
        """,
        "Make a second Python install with no pytest in it, for the Auto-improvement gate step.",
    ],
    known_issues="#12560 #14589 #9146 #9332 #11917 #6701 #8112 #16860 #24783 #4360 #4964 #30772",
    also={"persona": "contributor"},
)
@linux
@agentic.budget(minutes=60)
def test_conductor_pipeline_and_auto_apps(tester):
    """Pipeline conductors, Auto-improvement and Task Runner do the right thing with edge inputs

    As a contributor who runs the fix pipeline, the security conductor, Auto-improvement and Task
    Runner on a repository, I want each to skip what it should, refuse what it cannot do safely and
    say why, so that I can leave them running.
    """
    tester.play("""
        Start a pipeline conductor from the Apps page on the test repository, with the fix pipeline
        pointed at the labelled issue that an open pull request already mentions without "Fixes".
        Run one scan.
    """)
    tester.play("""
        Ask the worker (a worker session the pipeline made) to run these three commands and nothing
        else: `grep pytest.log build.log`, `pytest -n auto` and `pytest -n 8`. Then open the fleet
        probe or the worker's resource note and read what it flagged.
    """)
    tester.play("""
        In the pipeline's settings set the verifier repro gate to pod_required. Ask a worker to
        claim an issue and give it only a written explanation, with no pod (cluster test
        environment) evidence.
    """)
    tester.play("""
        Run the security conductor on the test repository. Run it a second time after you have
        changed the repository so that a known false positive appears again, and after a worker has
        proposed a fix that makes the policy result worse.
    """)
    tester.play("""
        Open the Auto-improvement app, start a run, and while it runs turn the Auto-improvement app
        off. Then stop the runner (the operator stops the worker process that executes runs) and
        start a second run.
    """)
    tester.play("""
        Point the Auto-improvement gate at the Python install that has no pytest, and start a run.
    """)
    tester.play("""
        Open Task Runner. Write a plan of three tasks, and make the model add a sentence of text
        before the plan. Tick Auto-approve and press Run.
    """)
    tester.play("""
        Have one sub-agent finish its task and another fail it (ask it to call a tool that does not
        exist). Open the crew log and read the entries for both.
    """)

    tester.check("""
        The issue that an open pull request only mentions (with no Fixes or Closes) stays in the
        queue, and the pipeline does not treat it as taken.
    """)
    tester.check("""
        Only `pytest -n 8` is flagged by the fleet probe as a heavy test run; `grep pytest.log` and
        `pytest -n auto` are not.
    """)
    tester.check("""
        The claim with no pod evidence is refused, and the refusal says a pod run is required.
    """)
    tester.check("""
        The known false positive is skipped on the re-run and not reported again. A fix that makes
        the policy result worse fails verify_fix and is not accepted.
    """)
    tester.check("""
        Turning the app off stops the run and its workers. With no runner the run shows as failed
        instead of staying queued, and after a gateway restart it is still shown as failed.
    """)
    tester.check("""
        The run is refused before it starts and the message names the interpreter that has no
        pytest.
    """)
    tester.check("""
        Auto-approve is accepted on the Run press, so the plan runs without asking again, and the
        plan's tasks are found even though the model's reply had a preface sentence.
    """)
    tester.check("""
        Both closing entries in the crew log (the finished sub-agent and the failed one) carry the
        child's session id.
    """)

    tester.look_for("""
        Whether the pipeline tells the user why an issue was skipped, not only that it was.
    """)
    tester.look_for("Whether a refused run leaves any half-made worker sessions behind.")
