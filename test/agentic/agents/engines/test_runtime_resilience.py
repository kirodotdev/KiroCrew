"""Story providers-runtime-resilience, for an AI tester. It has no gate, so it only reports. ../../README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic

from ...presets import linux_and_mac


@agentic.story(
    priority="P0",
    sign_in="builder_id",
    operator_steps=[
        "Approve the Kiro sign-in with the test identity.",
        """
        Before the story add three test MCP servers to Kiro Crew's tools. One has a tool that never
        returns. One needs an OAuth sign-in that nobody completes (leave it pending). The third is a
        plain working server.
        """,
        """
        For the macOS wait step, have a prompt ready that makes the model think for more than ten
        minutes without output (a big task with the effort set to max).
        """,
    ],
    known_issues="#17072 #16097 #15064 #8545 #2962 #3119 #2119 #15278 #8949 #24950 #5070",
)
@linux_and_mac
@agentic.budget(minutes=50)
@agentic.variant(
    "harness-process-killed",
    change="""
        During a long tool wait, kill the harness process from a terminal (find it with `ps` and end
        it). The chat must say the agent stopped, offer a restart, and recover on the next message
        with its history, and the other chats must not be affected.
    """,
    machines=["ubuntu-24.04-desktop"],
)
def test_providers_runtime_resilience(tester):
    """Slow, silent and huge: chats that wait, hang or print a lot

    As someone who gives agents long jobs, I want a slow tool, a silent command, a hung server or a
    huge output to hurt only that one chat, so that my other chats keep answering and nothing is
    cancelled that is still working.
    """
    tester.play("""
        Open two chats. In chat 1 send "Run `sleep 600` in a shell and wait for it." and approve it.
        Switch to chat 2 and send "Say hello." three times, one after the other.
    """)
    tester.play("""
        In a new chat send "Run `(sleep 120; echo data) | cat` and show me the output." Then send
        "Run `sleep 700` in a shell." and approve. Wait for both to finish. Then send "Call the tool
        that never returns." and wait. Finally send "Say hello."
    """)
    tester.play("""
        Quit and restart Kiro Crew. As soon as the dashboard loads click New chat and read the
        context bar before you type anything.
    """)
    tester.play("""
        With the OAuth-pending server still pending, start a new chat and send "Say hello." Time how
        long the first reply takes.
    """)
    tester.play("""
        Send "Run a command that prints 12 million characters of the letter a on one line, and show
        me the end of it." Approve it. Then send "Say hello." in the same chat.
    """)
    tester.play("""
        On the Mac, send the prepared prompt that needs a long silent model wait, and leave the chat
        alone for more than ten minutes.
    """)
    tester.play("""
        Send "Write a draft of a 100-line text in a scratch file before you answer, and tell me
        where the file is." Close the chat when it has answered, then look at the folder it named.
    """)

    tester.check("""
        Chat 2 answers all three messages in the usual time while chat 1 is still waiting on its
        long tool.
    """)
    tester.check("""
        The quiet producer and the 700 s silent command are not cancelled and finish. The server's
        tool that never returns is stopped by a time limit with a plain error, and the following
        "Say hello." is answered in the same chat.
    """)
    tester.check("A new chat from the warm pool starts at 0% context.")
    tester.check("""
        The chat starts and answers with no 30 s failure. The pending-OAuth server shows as waiting
        for sign-in and the other tools work.
    """)
    tester.check("""
        The session survives. The oversized reply fails fast with a plain message and does not hang
        the chat, and "Say hello." is answered.
    """)
    tester.check("""
        The silent wait is not treated as a stale or dead chat. It is not reaped, and the reply
        arrives when the model is done.
    """)
    tester.check("""
        The scratch file is under the folder named by `$KIROCREW_SCRATCH`, outside the project
        folder, and it is removed after the chat is closed.
    """)

    tester.look_for("How long a hung tool holds the chat before the time limit stops it.")
    tester.look_for("Whether the dashboard says a chat is waiting on a tool, or shows nothing.")
    tester.look_for("Whether the warm-pool chat ever shows a non-zero context bar.")
