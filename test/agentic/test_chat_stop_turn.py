"""Story chat-stop-turn, for an AI tester. It has no gate, so it only reports. README.md says how to read it.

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
        Use the real agent backend and a disposable test project. Set the chat's trust level to
        Normal so that a file-writing shell command asks for approval.
        """,
        """
        For the retry step, be ready to end the chat's agent runtime process from a terminal on the
        test machine in the middle of a turn.
        """,
    ],
    known_issues="#18401 #18822 #29019 #23496 #6030",
)
@linux
@agentic.budget(minutes=45)
@agentic.variant(
    "stuck-idle-slot",
    change="""
        The operator leaves a chat slot idle but marked as busy. Press Stop on that chat. The reply
        must be an info line saying there is "no active turn", and the chat must be usable
        afterwards.
    """,
    known_issues="#15918",
)
@agentic.variant(
    "kiro-cli-compaction",
    change="""
        Use the Kiro CLI backend with auto-compaction set low (for example 15 %). End a turn so that
        the automatic compaction after the turn starts, and press Stop while it runs. The chat must
        say "Compacting context — Stop is unavailable until it finishes", Stop must answer that
        nothing is running, and the compaction must finish on its own within seconds. The default
        agent harness never compacts automatically, so this only applies to the Kiro CLI backend.
    """,
    sign_in="kiro_cli",
    preconditions={"kiro_cli": "signed-in"},
    known_issues="#18935",
)
@agentic.variant(
    "cron-tab-and-slack",
    change="""
        Do both of these. First, open the tab of a chat that a scheduled (cron) job started, while
        its turn is running, and press Stop. Second, link a chat to a test Slack channel, start a
        long turn from the dashboard, and press Stop in the dashboard. In both cases the turn must
        stop.
    """,
    known_issues="#3074 #2594",
)
@agentic.variant(
    "claude-background-command",
    change="""
        Use the Claude backend. Ask the agent to start a long command in the background (for example
        a script that sleeps 30 s and then prints done), let the turn end, and wait for the command
        to exit. The agent- started reply, and any permission card it needs, must appear at once and
        not under your next message.
    """,
    known_issues="#30092",
)
def test_chat_stop_turn(tester):
    """Stopping a turn: Esc, Stop on a cold session, on an approval and during a retry

    As someone who needs to cut an agent short, I want Esc and the Stop button to end the turn every
    time, without losing my queued messages or leaving the chat stuck, so that I stay in control of
    what the agent is doing.
    """
    tester.play("""
        Open the dashboard, start a new chat in the test project and send "Write a 1500-word essay
        about tides." Wait until text is streaming.
    """)
    tester.play("""
        Click into the composer and press Esc once. Note what happens. Wait until any "press Esc
        again" hint has gone, then press Esc a second time.
    """)
    tester.play("""
        Start another long essay. With the composer focused, hold Esc down for 5 s and let go.
    """)
    tester.play('Send "Say hello." and check the chat still answers.')
    tester.play("""
        Open a brand-new chat so its agent has not started yet. Send "Hello, who are you?" and press
        Stop at once.
    """)
    tester.play("""
        In the first chat send "Create a file called stop-test.txt in this project with the shell,
        containing the word hi." When the approval card appears, read the card, then press Stop
        without answering it.
    """)
    tester.play("""
        Start a long essay and queue "after the retry". The operator ends the chat's agent runtime
        process so the turn starts to retry. While the retry is showing, press Stop. Then start
        another turn and press Stop twice in quick succession while the message is still sending.
    """)
    tester.play('Send "Are you still there?" and check the reply.')

    tester.check("""
        One Esc cancels the turn softly and keeps the chat. A second Esc after the arm window has
        passed force-stops the agent. Holding Esc down never escalates to the force stop.
    """)
    tester.check("The cold session's turn never streams any text after Stop.")
    tester.check("""
        Stop ends the turn while the approval card is open, and "Stop Failed, Session Reset" never
        appears.
    """)
    tester.check('The pending approval card has no "Running:" label.')
    tester.check("""
        The interrupted message is not sent again. The queued "after the retry" message is kept and
        runs, and the double Stop causes no error.
    """)
    tester.check("""
        After every stop in this story the chat is usable at once and shows no stuck "stopping" or
        "thinking" state.
    """)

    tester.look_for("A turn that keeps streaming text after Stop was pressed.")
    tester.look_for('A stuck "stopping" state, or a "Stop Failed" or "Session Reset" message.')
    tester.look_for("A message that is sent twice after the agent runtime restarts.")
    tester.look_for("Queued messages that vanish when the turn is stopped.")
