"""Story chat-turn-tools-and-subagents, for an AI tester. It has no gate, so it only reports. README.md says how to read it.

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
        Before the story, prepare a disposable test project at ~/projects/demo that is a git
        repository with four small files: app.py, a.txt, b.txt and notes.md (a few lines each).
        """,
        """
        Use the real model backend for the steps about three tool calls, thinking and helper agents.
        Use a fixture model for the steps that say the operator must make the agent misbehave: it
        can answer with a given text, hang after answering, or call the nothing_to_do tool.
        """,
        """
        For the leaked-tool-call step, prepare two fixture replies: one that is only text containing
        a tool invocation block written out as plain text, and one that runs a real tool first and
        then writes such a block into its final text.
        """,
        """
        For the watchdog step, prepare a fixture turn that runs for 5+ minutes of tool calls, then
        answers, then hangs, so the gateway's watchdog recycles the session and appends its notice.
        """,
        """
        For the workflow steps, prepare a workflow named big-run with about 30 nodes that takes 2-3
        minutes, and a second, short workflow named quick-run, both runnable from chat.
        """,
    ],
    known_issues="""
        #20453 #5814 #4578 #19047 #19932 #19943 #9001 #23077 #23016 #20932 #8214 #12408 #8323 #4586
        #6130 #8352 #22927 #15120 #3334 #4973 #4980 #14248
    """,
)
@linux
@agentic.budget(minutes=45)
@agentic.variant(
    "thought-process-cjk",
    change="""
        Switch the dashboard language to Simplified Chinese, run the thinking step again, and read
        the Thought process row while the turn runs and after it ends. Repeat in Japanese and in
        Korean. The row must show its running and its finished label in that language each time,
        with one row per turn.
    """,
    known_issues="#19047",
)
@agentic.variant(
    "reopen-after-restart",
    change="""
        After the workflow step, restart the gateway while a second big-run is still running, reopen
        the chat, and expand the workflow card. The composer must be visible, the card must not stay
        stuck on running once the run has ended or been lost, and no message may be duplicated.
    """,
    known_issues="#4973 #4980",
)
def test_chat_turn_tools_and_subagents(tester):
    """Finished turns fold neatly: tool calls, thinking, file edits, helper agents and workflow
    cards

    As someone who lets my agent work for minutes at a time, I want each finished turn to fold into
    a short summary with the answer on top, and the running turn to stay readable, so that I can
    scan a long chat, open only the steps I care about, and never lose the real answer behind a pile
    of tool calls.
    """
    tester.play("""
        Open the dashboard, start a new chat in ~/projects/demo, and send "Create three files named
        x1.txt, x2.txt and x3.txt, each with one line of text, then list the folder and tell me what
        you made." Wait for the turn to finish.
    """)
    tester.play("""
        Send "Think about which file in this folder is the longest, run wc -c on all of them, think
        again, and tell me which one is longest." When the turn ends, read the thinking rows. Switch
        to another chat and back, then reload the page and read the thinking rows again.
    """)
    tester.play("""
        Send "Run these as 12 separate commands, one at a time: echo step N >> steps.log; sleep 3,
        for N from 1 to 12. Then tell me when you are done." While it runs, count the activity rows
        you can see and read the label next to the glyphs.
    """)
    tester.play("""
        Send "Run seq 1 30 and show me the output." Expand the tool pill for that command and look
        at its Input and Output, and at the pill's corners and bottom edge.
    """)
    tester.play("""
        Open Settings, find "Show Thinking Inline" and turn it off (this is the collapse-all
        setting). Back in the chat, send "Check that a.txt exists by running ls a.txt, then answer
        yes or no." Then ask the operator to make the next turn call only the nothing_to_do tool,
        and send "Is there anything to do right now?"
    """)
    tester.play("""
        Send "Edit app.py five times in this turn, one edit per call, each adding a comment line
        that says edit 1 to edit 5." Look at the file chips under the answer, and click the app.py
        chip twice. Then send "Add one line to each of a.txt, b.txt, notes.md and app.py, in one
        turn." and count the rows and chips.
    """)
    tester.play("""
        Send "Start two helper agents: one counts the lines in app.py, the other counts the lines in
        notes.md. Wait for both. Then start two more helper agents that each summarise a.txt and
        b.txt, wait for them, and combine everything in one answer." Wait until the combined answer
        shows.
    """)
    tester.play("""
        Ask the operator to answer the next message with only the plain-text invocation block, then
        send "Show me the folder." After that, ask the operator to run a real tool first and write
        the block into the final text, and send "Show me the folder again."
    """)
    tester.play("""
        Ask the operator to start the long watchdog turn, send "Analyse every file in the project."
        and wait for the watchdog notice at the end. Read the turn with collapse-all still on.
    """)
    tester.play("""
        Send "Run this exact command and wait for it: echo 'a -> b' && sleep 40 && echo 'x => y'."
        Watch the turn for 40 s and read any hint that appears about the running command.
    """)
    tester.play("""
        Open a second chat pane beside the first (split view) so that one pane is in the background.
        In the foreground pane, ask the operator to start the quick-run workflow so its workflow
        card shows in the background pane, then click that card in the background pane.
    """)
    tester.play("""
        In a chat, start the big-run workflow and expand its card. While it runs, close the chat
        tab, wait 20 s, and reopen the same chat from the chat list. Let the workflow finish.
    """)

    tester.check("""
        The three-tool turn folds into one row that reads "Worked through 3 steps" (or the count of
        steps it really had), and the conclusion text stays visible below it.
    """)
    tester.check("""
        The turn shows one "Thought process" row, not one per thinking pause, and it carries the
        finished label once the turn ends. The row is still there after the tab switch and after the
        reload. In Chinese, Japanese or Korean the label is translated, not English.
    """)
    tester.check("""
        While the turn runs, only the last 5 activity rows are visible, older ones are folded away,
        and a "Thinking…" label sits beside the glyphs.
    """)
    tester.check("""
        The main chat pill shows an Input part and an Output part, has no Copy button and no
        clipped-text cue, and all 30 lines fit in the box without a "Show more" control.
    """)
    tester.check("""
        With collapse-all on, both the one-tool turn and the nothing_to_do turn fold into a summary
        row.
    """)
    tester.check("""
        The five edits to app.py show one row for app.py, with each diff as a chip on it; the
        four-file turn shows four rows. Clicking a chip opens its diff, and clicking it again closes
        it.
    """)
    tester.check("""
        Both waves of helper agents are folded into the turn, and the synthesis that follows is
        shown as a system note and not as a bubble from the user.
    """)
    tester.check("""
        Each plain-text invocation block is replaced by a "leaked tool call" notice, both when it is
        the whole reply and when it comes after real tool calls, and the raw block is not shown as
        normal text.
    """)
    tester.check("""
        The turn's real answer is visible after the watchdog notice, and collapse-all does not hide
        it inside the folded steps.
    """)
    tester.check("""
        No hint tells you to "tail this file" or that the command seems stalled just because the
        command contains -> or =>.
    """)
    tester.check("Clicking the workflow card in the background pane opens that workflow run.")
    tester.check("""
        After the tab is reopened, the composer is visible and usable, and the workflow row shows
        finished, not running.
    """)

    tester.look_for("""
        Any turn that shows its tool calls twice, or shows the answer only inside a folded section.
    """)
    tester.look_for("""
        Counts that disagree with what happened ("Worked through 3 steps" for a turn with 5 tools).
    """)
    tester.look_for("A helper agent's hand-back that looks like something the user typed.")
    tester.look_for("Chips or rows that stay open or closed after you click them twice.")
    tester.look_for("A stall hint or notice that appears for a command that is running fine.")
