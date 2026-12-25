"""Story workflows-subagent-results-and-other-surfaces, for an AI tester. It has no gate, so it only reports. README.md says how to read it.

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
        Connect a Telegram chat, a Discord channel, and a second backend (Claude or Codex) before
        the story. Have kiro-cli at version 2.21 for the kiro-cli step.
        """,
        "Have a host where /home is a symbolic link for the symlink step.",
    ],
    known_issues="""
        #13816 #18414 #4862 #4335 #14913 #13443 #2352 #4047 #11966 #8914 #16357 #23726 #3786 #3889
        #9640 #23773
    """,
)
@linux
@agentic.budget(minutes=55)
@agentic.variant(
    "telegram-and-discord",
    change="""
        Run the Telegram step once on Telegram and once on Discord. Both must return the result to
        their own channel.
    """,
)
def test_workflows_subagent_results_and_other_surfaces(tester):
    """I read sub-agent results in full, and they work from chat apps and other backends

    As someone who works from chat apps and from different model backends, I want results to be
    readable in full, failures to be explained, and completions to return to where I asked, so that
    sub-agents behave the same everywhere.
    """
    tester.play("""
        Ask the chat for a sub-agent that writes a very long report (about 20 pages). When it
        finishes, ask the parent to read the result with spawn_status using offset and limit, then
        with a grep word. Repeat while a second sub-agent is still running.
    """)
    tester.play("""
        Make one sub-agent fail (ask it to call a model that does not exist). Read its card. Restart
        the gateway and open the Subagents panel.
    """)
    tester.play("""
        Ask a chat connected to Telegram or Discord to start a sub-agent, and wait for it to finish.
    """)
    tester.play("""
        On a headless install with no Telegram surface connected, ask a Telegram chat to run
        spawn_run.
    """)
    tester.play("""
        On a machine where /home is a symbolic link, ask the parent to read the path of a sub-agent
        result.
    """)
    tester.play("""
        Pick a non-Kiro backend (Claude or Codex) for a chat, ask for a running sub-agent, and close
        the parent chat while it runs.
    """)
    tester.play("Ask a sub-agent to run a tool that the host refuses (a path outside its folder).")
    tester.play("""
        Switch the chat to kiro-cli and ask for its native subagent tool in Normal mode; then turn
        on trust-all.
    """)
    tester.play("Switch the chat to the Claude backend and ask for a subagent.")

    tester.check("""
        The whole result can be read in pieces. A running sub-agent shows a partial transcript with
        secrets redacted. Failed and cancelled sub-agents keep their transcripts.
    """)
    tester.check("""
        The failed sub-agent's card shows the exception type, the request id, and the credits used
        and elapsed time. After the restart, the Subagents panel still lists the runs.
    """)
    tester.check("""
        The completion returns to the same Telegram or Discord channel that asked for it.
    """)
    tester.check("""
        The headless install refuses at once, and the message names the surface that is missing. It
        does not wait.
    """)
    tester.check("""
        The result path is written with the `$HOME` spelling, and the parent can read it.
    """)
    tester.check("""
        The child sub-agent ends when the parent chat is closed, on every backend. No process stays
        running.
    """)
    tester.check("""
        The sub-agent sees that the host denied the tool (not a "User denied" message), and its turn
        resumes with a deny notice.
    """)
    tester.check("""
        The kiro-cli approval prompt reaches the user and does not hang. With trust-all no
        "UNVERIFIED" card is shown.
    """)
    tester.check("The Claude backend shows a native activity card for the subagent.")

    tester.look_for("Whether secrets in a running transcript stay redacted for every offset.")
    tester.look_for("Whether the failure card names the model that failed.")
