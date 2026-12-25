"""Story workflows-spawn-run-options, for an AI tester. It has no gate, so it only reports. README.md says how to read it.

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
        Make sure at least two models are available, and that one backend that is not installed is
        known to the operator.
        """,
    ],
    known_issues="""
        #17650 #21639 #5306 #6472 #4855 #18150 #4732 #6142 #6247 #1023 #19006 #19009 #1246 #2126
        #23334 #13458 #23510 #23374 #20980 #23641 #25824
    """,
)
@linux
@agentic.budget(minutes=45)
def test_workflows_spawn_run_options(tester):
    """I choose the model, effort and agent for a sub-agent and get clear refusals

    As someone who tells the chat exactly how to run a sub-agent, I want each option to be honoured
    and each wrong option to be refused with a useful message, so that I never get a different setup
    than I asked for.
    """
    tester.play("""
        Ask the chat to run two tasks with spawn_run in one wave, one on a fast model and one on a
        stronger model, each with a label ("quick" and "deep"). Read the task box rows and the two
        cards.
    """)
    tester.play("""
        Ask for a spawn_run that names an agent with a typo (for example "reseracher"). Read the
        answer.
    """)
    tester.play("""
        Ask for a spawn_run that names a backend which is not installed on this machine. Read the
        answer.
    """)
    tester.play("""
        Ask for a spawn_run with reasoning_effort "low". Then check the global effort setting. Then
        ask again with an effort the chosen model does not support.
    """)
    tester.play("""
        Ask for a spawn_run with a pinned model and effort, then ask the chat to spawn_continue the
        same run without naming a model. Check the model and effort, and ask the continued run what
        it did before.
    """)
    tester.play("""
        Ask the chat to spawn_continue the same finished run twice at the same time, in the same
        message.
    """)
    tester.play("""
        Start a long sub-agent. Right after the start, ask the chat to call spawn_steer on it. Then
        ask for spawn_steer with mode "follow_up" on a running one.
    """)
    tester.play("""
        Ask for a spawn_run whose brief contains the text `rm -rf /tmp/x` as a thing to explain, and
        for a single-task spawn_run with no solo_reason.
    """)
    tester.play('Ask for a spawn_run with the model "bad;rm".')
    tester.play("""
        Ask for a spawn_run with a pinned model and read the whole answer. Then from a terminal run
        `kirocrew spawn run --model <a model from the list> "say hi"` and `kirocrew spawn run --crew
        nobody "say hi"`.
    """)
    tester.play("""
        Ask the chat to start a sub-agent on a backend that keeps its own session store, finish it,
        and then call spawn_release on it.
    """)
    tester.play("""
        Ask the chat to start a sub-agent that itself asks for a sub-agent, several levels deep.
    """)

    tester.check("""
        Both tasks start in one wave, each on its own model. The task box rows show the labels
        "quick" and "deep". Each card shows the resolved model name, and an unpinned task shows
        "auto".
    """)
    tester.check("""
        The typo is refused with the list of valid agent names. No default agent is used in its
        place.
    """)
    tester.check("The missing backend is refused with the list of backends that are available.")
    tester.check("""
        Effort "low" runs at low effort and the global setting is unchanged afterwards. An effort
        the model does not support is dropped: the result says so, and there is a single warning,
        not one per message.
    """)
    tester.check("""
        The continued run uses the same model and effort as the first one, and remembers everything
        from the first run.
    """)
    tester.check("""
        Of the two simultaneous continues, one runs and the other is refused with
        `conversation_busy`.
    """)
    tester.check("""
        A steer sent right after the start waits for up to 15 seconds and then reports
        `session_starting` if the sub-agent is still not ready. A follow_up is delivered after the
        current turn of the sub-agent, not in the middle of it.
    """)
    tester.check("""
        The brief with `rm -rf /tmp/x` is not refused, and the single-task call without solo_reason
        is allowed.
    """)
    tester.check("""
        The model "bad;rm" is refused because it does not match the allowed model-name pattern, and
        no sub-agent starts.
    """)
    tester.check("""
        The answer for the pinned model warns that it needs its own runtime (about 0.55 GB of
        memory). The CLI run uses the model that was named, and `--crew nobody` exits with code 1
        and says the crew is unknown.
    """)
    tester.check("""
        spawn_release on a run whose backend keeps its own store answers `not_disposed`, and the run
        is not claimed as deleted.
    """)
    tester.check("""
        A spawn that is nested too deep is refused when it is requested, with a clear message, not
        after it has already started.
    """)

    tester.look_for("""
        Whether each refusal names the exact value that was wrong and what is allowed.
    """)
    tester.look_for("""
        Whether the warning about the dedicated runtime appears once per call and not on every card.
    """)
