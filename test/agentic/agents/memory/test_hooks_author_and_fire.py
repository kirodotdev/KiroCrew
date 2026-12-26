"""Story memory-hooks-author-and-fire, for an AI tester. It has no gate, so it only reports. ../../README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic

from ...presets import linux_and_mac


@agentic.story(
    priority="P1",
    sign_in="idc",
    known_issues="""
        #13193 #13893 #13174 #3952 #4011 #2065 #7422 #15923 #5664 #5661 #21198 #21817 #4710 #97
    """,
)
@linux_and_mac
@agentic.budget(minutes=45)
@agentic.variant(
    "invalid-matcher-via-api",
    change="""
        Call `POST /api/hooks` with a regular-expression matcher that is not valid. The answer must
        be a 400 whose body names the matcher, and the hooks file on disk must not change.
    """,
    known_issues="#4011",
)
def test_memory_hooks_author_and_fire(tester):
    """I write hooks on the Hooks page and see them fire, block, fail and time out in plain words

    As someone who automates my agent with hooks, I want to write a hook in the Hooks page, test it,
    and see clearly what it did and why it failed, so that a hook that runs a script never leaves me
    guessing or stuck.
    """
    tester.play("""
        Before the story, create ~/projects/demo, make sure a chat can run on the KAS engine, and
        open the Hooks page. Read the list of triggers. Create a hook for the FileCreated trigger
        that writes one line to ~/hook-log.txt, read what the form says about when it fires, save
        it, and press Test. Then create a PostToolUse hook that appends a line to the same file and
        run any tool (for example ask the agent to list the files) in a KAS chat.
    """)
    tester.play("""
        Create a PreToolUse hook with a regular-expression matcher `^fs_(write|read)$` and a script
        that writes a line. Ask the agent to write a file and to run a shell command. Then try to
        save a second hook whose matcher is `fs_(write` (invalid). Using the terminal, call `POST
        /api/hooks` with `matcher_mode` set to "regexp", and again with a `timeoutSeconds` value
        that is infinite.
    """)
    tester.play("""
        Create a Stop hook whose script prints `{"decision":"block","reason":"go on"}` the first
        time and nothing after that. Ask the agent for a one-line answer. Then change the hook to
        look for the text `[OPTIONS:` at the very end of the agent's reply, and ask for a very long
        reply (about 3,000 words) that ends with an options line.
    """)
    tester.play("""
        Create a PreToolUse hook whose script crashes (exit with an error code) and another whose
        script prints nothing and exits normally. Ask the agent to run a shell command each time and
        look at the tool call line.
    """)
    tester.play("""
        Open a hook in the editor and press Test with a script that fails. Then add a startup hook
        whose script sleeps for 10 minutes and restart the gateway.
    """)
    tester.play("""
        Create a script hook that fails on purpose (exit 3 and write "boom" to stderr), fire it, and
        look at the hook's row on the Hooks page. Do the same with a script that runs longer than
        its time limit.
    """)

    tester.check("""
        The list names 11 triggers; the FileCreated form says the hook never fires on its own and
        only the Test button runs it, and it is saved switched off; Test runs it and writes the
        line; the PostToolUse hook fires after a tool call in the KAS chat.
    """)
    tester.check("""
        The regular-expression hook fires for the file write and not for the shell command; the
        invalid expression is refused at save time with an error that names the problem.
    """)
    tester.check("""
        `matcher_mode: "regexp"` and an infinite `timeoutSeconds` are both refused with 400; no hook
        is created.
    """)
    tester.check("""
        The turn does not end when the Stop hook blocks it: the agent carries on with "go on" as the
        reason it was told to continue.
    """)
    tester.check("""
        The Stop hook sees `[OPTIONS:` at the end of the long reply, even when the reply is long,
        and fires.
    """)
    tester.check("""
        A PreToolUse hook that crashes or returns nothing makes the tool call refused, and the tool
        call line shows a readable reason (which hook, and that it crashed or gave no answer).
    """)
    tester.check("""
        A failing Test shows the error inline in the editor, and the hanging startup hook times out
        so the gateway still starts and the dashboard opens within the usual time.
    """)
    tester.check("""
        The hook's row has a "Show last error" expander that shows the stderr text ("boom"), the
        timeout, or a policy denial; the badge itself has no tooltip.
    """)

    tester.look_for("How long the hanging startup hook delays gateway start (it must be bounded).")
    tester.look_for("Whether the 11 triggers each have a one-line description of when they fire.")
    tester.look_for("Whether the list orders hooks the same way they run.")
