"""Story workflows-fan-out-and-synthesis, for an AI tester. It has no gate, so it only reports. README.md says how to read it.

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
        Before the story, sign Kiro Crew in with a working model backend, and give the user a small
        project folder at ~/projects/demo with a README and a few text files.
        """,
        "For the Slack variant, connect a Slack conversation that can message the crew.",
    ],
    known_issues="""
        #50 #4586 #16012 #13725 #25040 #752 #68 #179 #751 #402 #275 #23797 #7476 #4017 #21579 #11774
    """,
)
@linux
@agentic.budget(minutes=45)
@agentic.variant(
    "slack-message-during-run",
    change="""
        Connect a Slack conversation to the crew, start three sub-agents from the dashboard, and
        send a normal question from Slack while they run. The question must be answered in Slack at
        once, and the sub-agents must carry on.
    """,
)
def test_workflows_fan_out_and_synthesis(tester):
    """I ask the chat to fan out work to sub-agents and get one combined answer

    As someone who hands a big job to the chat, I want it to fan the work out to several sub-agents,
    ask me before it starts them, and give me one combined answer, so that I can step in only where
    I need to.
    """
    tester.play("""
        Open the dashboard in Normal approval mode (not trust mode) and start a chat in slot A. Ask:
        "Start one sub-agent to count the files in ~/projects/demo." Look at what the chat shows
        before anything runs, and approve it inline.
    """)
    tester.play("""
        Switch slot A to trust mode and ask for one more sub-agent: no prompt should appear. Then
        open a second chat slot B, still in Normal mode, and ask for a sub-agent there.
    """)
    tester.play("""
        In slot A, ask: "Fan out 3 sub-agents: one counts the files in ~/projects/demo, one reads
        its README, one lists the 5 newest files. Then give me one summary." Watch the chat until
        the summary arrives.
    """)
    tester.play("""
        While the sub-agents are still running, send a second message in the same chat ("What is 2 +
        2?") from the dashboard. Do not wait for the sub-agents.
    """)
    tester.play("""
        Open the Tasks & capacity card and read the sub-agent cap. Ask the chat for 3 more
        sub-agents than the cap, each told to wait about 30 seconds and then reply "done". Then ask
        the chat to call spawn_list and read the answer.
    """)
    tester.play("""
        In Normal mode, ask for a sub-agent that must create the file ~/projects/demo/out.txt (a
        tool that needs approval). Look at the parent slot and at the message box while the
        sub-agent waits.
    """)
    tester.play("""
        Approve the request from the card in the parent slot and watch the sub-agent carry on.
    """)
    tester.play("""
        Ask the chat for a sub-agent that works for about a minute. While it runs, reload the page,
        then turn the network off for 10 seconds and on again. Read the sub-agent card each time.
    """)
    tester.play("""
        Ask the chat to write a 500-word answer about the demo project and, in the same message, to
        start a sub-agent that finishes in a few seconds. Let the child finish while the parent is
        still writing.
    """)
    tester.play("""
        Start a sub-agent that works for about a minute. After it has started, open the same chat in
        a second browser tab, so that tab never saw the start of the sub-agent.
    """)

    tester.check("""
        In Normal mode the chat shows a spawn approval prompt before the sub-agent starts, and
        approving it inline starts the sub-agent.
    """)
    tester.check("""
        In trust mode the sub-agent starts with no prompt. Trust set in slot A does not approve a
        spawn in slot B: slot B still asks.
    """)
    tester.check("""
        The parent ends its turn after starting the three sub-agents. There is one card per
        sub-agent, and after the last child finishes exactly one summary message appears. That
        message is not shown as a user bubble, because it comes from a system note.
    """)
    tester.check("""
        The message sent while sub-agents run is processed normally and answered; it is not held
        until the sub-agents finish.
    """)
    tester.check("""
        The extra sub-agents show as "queued" with a reason and real ids, not placeholders.
        spawn_list lists them. The parent and its summary wait for the queued ones, and all of them
        deliver a result.
    """)
    tester.check("""
        The sub-agent's approval shows as a card in the parent slot and as a reminder banner above
        the message box, so the user sees it even when scrolled away.
    """)
    tester.check("""
        Approving from the card lets the sub-agent continue and finish; it does not stay stuck.
    """)
    tester.check("""
        After the reload and the reconnect the progress is restored: the card keeps its tool
        timeline, and the retry cue and idle time are correct, not reset to zero and not showing a
        retry that never happened.
    """)
    tester.check("""
        The parent's reply that is being written is not cancelled or cut short when the child
        finishes. The completion follows after the reply.
    """)
    tester.check("""
        The second tab shows a card for the running sub-agent as soon as its next update arrives,
        even though it missed the start.
    """)

    tester.look_for("""
        Whether the approval card and the reminder banner disappear on their own once answered.
    """)
    tester.look_for("""
        Whether the queued reason names the cap or memory, and matches the Tasks & capacity card.
    """)
