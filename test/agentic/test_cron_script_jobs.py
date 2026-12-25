"""Story cron-script-jobs, for an AI tester. It has no gate, so it only reports. README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic

from .presets import linux_and_mac


@agentic.story(
    priority="P1",
    sign_in="idc",
    preconditions={"kiro_cli": "signed-in"},
    known_issues="#4865 #14721 #17639 #5574 #4915 #3287",
)
@linux_and_mac
@agentic.budget(minutes=40)
@agentic.variant(
    "one-mcp-server-per-run",
    change="""
        Write a script that calls one MCP tool from a configured test server three times in one run,
        where the second call returns an error. Run it twice. In each run the server must start once
        (not once per call), must still be running after the error, and the next run must start a
        fresh one.
    """,
    known_issues="#16661 #16905",
)
@agentic.variant(
    "trust-session-mode",
    change="""
        Write a script that seeds a session with `ctx.set_session_mode(slot, "trust")` and then asks
        it to create the file ~/projects/demo/trusted.txt. Run it. The session must run its tools
        with no approval prompt anywhere, and the file must exist afterwards.
    """,
    known_issues="#16681",
)
@agentic.variant(
    "state-changing-mcp-tool-with-path",
    change="""
        Write a script that calls an MCP tool that changes something (for example creates a record
        in a throwaway test server) and needs a program that is only on the user's PATH (for example
        `node`). The call must succeed under the cron identity with that PATH, and the job must not
        be auto-paused after the run.
    """,
    known_issues="#8232 #2602",
)
def test_cron_script_jobs(tester):
    """I write a small script as a scheduled job, test it first, and it runs the way it did when I
    tried it

    As a developer who writes cron jobs as short Python scripts, I want to try a script before
    scheduling it, have it deliver to the chat I made it in, and see a useful failure message, so
    that a script job behaves like the code I wrote and not like a surprise at midnight.
    """
    tester.play("""
        Before the story, make ~/projects/demo and sign Kiro Crew in. Write the file
        ~/.kiro/crew/crons/hello.py with a function `check(ctx)` that calls `ctx.notify("hello from
        the script", session="origin")` and returns `Report("checked")` (import Report from the cron
        script module the dashboard's script example shows).
    """)
    tester.play("""
        In a dashboard chat ask "Schedule the script ~/.kiro/crew/crons/hello.py:check to run every
        10 minutes." Press Run now on the new job and look at the chat that created it.
    """)
    tester.play("""
        In a terminal run `kirocrew cron preview ~/.kiro/crew/crons/hello.py:check -m test` and read
        the output; then look at the dashboard and Slack for any new message.
    """)
    tester.play("""
        Make a second script ~/.kiro/crew/crons/tmpdir.py:check that prints the value of the TMPDIR
        environment variable, and a third, ~/.kiro/crew/crons/typed.py:check, whose first line is
        `from __future__ import annotations` and which defines a `@dataclass` with one field and
        prints it. Schedule both as jobs and press Run now on each.
    """)
    tester.play("""
        Make a fourth script that prints 60 lines of warning text and then exits with `sys.exit(2)`.
        Schedule it, press Run now, then open the job.
    """)

    tester.check("""
        The message "hello from the script" lands in the chat that created the job, not in another
        chat or only on the bell.
    """)
    tester.check("""
        `kirocrew cron preview` prints the outcome (Done, Report or Skip) with its text, finishes
        without a TypeError or a traceback, and nothing is delivered to any chat or channel.
    """)
    tester.check("""
        The TMPDIR script prints a per-run folder like `scratch/cron-<job id>-<8 characters>`,
        different on each run; the dataclass script runs and prints its field without an annotation
        error.
    """)
    tester.check("""
        The failing script produces a failure notification, and the job's last error shows the end
        of the script's error output (the tail) with any secrets masked, not all 60 lines.
    """)
    tester.check("""
        Opening the script job on the Schedule page shows its source as read-only highlighted code
        that can be expanded and cannot be edited there.
    """)

    tester.look_for("""
        Whether the preview and the real run give the same outcome for the same script.
    """)
    tester.look_for("Whether the scratch folder is removed after the run, and by whom.")
    tester.look_for("Whether the notification for the failing script says which line failed.")
