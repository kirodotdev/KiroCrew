"""Story chat-model-agent-and-slash, for an AI tester. It has no gate, so it only reports. README.md says how to read it.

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
        Use the real agent backend (not a canned reply) with at least two models and two agents
        available in the picker, and a disposable test project that holds a small file named
        notes.txt.
        """,
        """
        Keep a second workspace (another disposable test project) registered so the tester can
        switch workspace.
        """,
        """
        Leave Feature Preview settings at their defaults, with Ultra Mode off, for the first step.
        """,
        """
        For the variants, have the extra setups ready: a way to make a compaction fail, a model with
        a small context window, and a session on each of the other harnesses (KAS, codex, opencode,
        pi, deepseek) as the variant names them.
        """,
    ],
    known_issues="""
        #21799 #23380 #25308 #17591 #18657 #19046 #5504 #5148 #11157 #19786 #9449 #20867 #24761
        #14700 #5697 #8659 #16257 #449 #10157 #10647
    """,
)
@linux
@agentic.budget(minutes=50)
@agentic.variant(
    "context-window-full",
    change="""
        The operator picks a model with a small context window. The tester keeps sending long
        messages (paste a few thousand words of placeholder text each time) until the conversation
        is past the model window. The chat must not loop on retries. It shows one card that explains
        the context is full and offers to continue in a fresh session.
    """,
    known_issues="#19786",
)
@agentic.variant(
    "compact-failure",
    change="""
        The operator makes the next compaction fail. The tester runs `/compact`. The collapsed
        system card must show the failure with its reason, and the chat stays usable for the next
        message.
    """,
)
@agentic.variant(
    "clear-on-other-harnesses",
    change="""
        The tester runs `/clear` in a KAS session, then in one session each for codex, opencode, pi
        and deepseek. In every one a local "cleared" notice appears. The text `/clear` is not sent
        to the model as a message, and no model reply follows it.
    """,
    known_issues="#18657 #19046",
)
@agentic.variant(
    "tools-and-plain-on-kas",
    change="""
        The tester selects a KAS agent and runs `/tools`. The tool list is answered by the dashboard
        itself, starting with a line like "🔧 Tools for agent …", and not by kiro-cli. Then `/plain`
        returns a short "where we stand" summary.
    """,
)
@agentic.variant(
    "concise-on-channels",
    change="""
        With Concise Responses on, the tester sends the same question from a connected chat channel
        (for example a Slack or Telegram test conversation) as well as from the dashboard. Replies
        on both the dashboard and the channel are shorter than with the setting off.
    """,
)
def test_chat_model_agent_and_slash(tester):
    """Switching model, agent and effort, and the slash commands that manage the conversation: each
    change lands on the right turn and the right message

    As someone who changes models and agents mid-conversation and uses slash commands like /compact,
    /clear, /tools and /plain, I want each switch to apply at the right moment and each command to
    give a clear, local answer, so that my context, my history and my next turn never end up in a
    state I did not choose.
    """
    tester.play("""
        Open the dashboard and start a new chat in the test project. Open Settings, Feature Preview,
        and check that Ultra Mode is off. Then look above the composer for a Crew Mode or Ultra Mode
        toggle.
    """)
    tester.play("""
        In this brand-new chat, before sending anything else, send `/compact` as the very first
        message. Then close the chat, reopen it from the chat list so it is a restored chat with no
        turns yet, and send `/compact` as its first message again.
    """)
    tester.play("""
        Send "Say hello in one sentence." and wait for the reply. Then, with the agent idle, switch
        the agent in the picker to a different agent, then switch the model, then switch the effort
        level. Look at the transcript after each switch.
    """)
    tester.play("""
        Send "Write a 400-word story about a lighthouse." and note the context percentage in the
        chat header once it finishes. Switch to a different model and look at the context percentage
        again.
    """)
    tester.play("""
        Send "Write a 600-word story about a harbour." While it is still streaming, open the model
        picker and choose a different model. Let the turn finish, then send "Say which model you
        are."
    """)
    tester.play("""
        Type `/agent kirocrew` in the composer and send it. Then send "Say hello in one sentence."
        and look at which agent answers.
    """)
    tester.play("""
        Start a response, and while it is running switch the workspace to the second test project
        and the model to another one at the same time. Wait for the turn to finish.
    """)
    tester.play("""
        In Settings, set the verbosity to answer_only. Ask "What is 17 times 3?" and then ask "Why
        does a hash map lookup take constant time on average?" Read both replies.
    """)
    tester.play("""
        In Settings, turn on Concise Responses. Ask "Explain what a reverse proxy does." Compare the
        length of the answer with the same question asked before you turned it on.
    """)
    tester.play("""
        Build a short conversation of three turns (for example, ask for notes.txt to be summarised,
        then two follow-up questions). Run `/compact` and watch the transcript. Then send a long
        request ("Write a 600-word story about a market.") and run `/compact` while it is streaming.
    """)
    tester.play("""
        With a kiro-cli agent selected, send `/tools` and then `/plain`. Read both answers.
    """)
    tester.play("""
        Open the chat's context menu and choose Clear context. Read the dialog, confirm it, and look
        at the transcript.
    """)

    tester.check("""
        No Crew Mode or Ultra Mode toggle appears above the composer while the Ultra Mode preview is
        off.
    """)
    tester.check("""
        Both `/compact` messages get an immediate answer, in the new chat and in the restored chat,
        with no error and no "thinking" state left running.
    """)
    tester.check("""
        Switching the agent adds a "Switched to agent: …" row to the transcript. Switching the model
        or the effort while idle adds no row, because a row only appears when the switch resets the
        session.
    """)
    tester.check("""
        The context percentage keeps the last value after the model switch and does not drop to 0.
    """)
    tester.check("""
        The model choice is accepted while the response streams. The current turn completes with the
        old model, and the next turn runs on the newly picked one.
    """)
    tester.check("""
        The next turn after `/agent kirocrew` is answered by the kirocrew agent, and the switch
        shows in the transcript and the picker.
    """)
    tester.check("""
        The chat ends in one consistent state: the new workspace and the new model are both shown
        and used. At worst a warning appears, and the chat is neither stuck nor half-switched.
    """)
    tester.check("""
        The arithmetic question gets only the answer, kept short. The "why" question explains the
        mechanism rather than just stating the fact.
    """)
    tester.check("""
        With Concise Responses on, the replies are shorter than before. The wording still answers
        the question.
    """)
    tester.check("""
        `/compact` shows a collapsed system card. A reply that was running when compaction started
        is interrupted by the compaction and then continues afterwards.
    """)
    tester.check("With kiro-cli, `/tools` and `/plain` show the literal kiro-cli output.")
    tester.check("""
        An in-page confirm dialog says the messages are deleted. After you confirm, an
        acknowledgement appears and the earlier messages are gone from the transcript.
    """)

    tester.look_for("""
        A "Switched to agent" row that appears on an idle model or effort switch, or does not appear
        on an agent switch.
    """)
    tester.look_for("The context percentage dropping to 0 after a model switch.")
    tester.look_for("""
        A slash command that is sent to the model as ordinary text instead of being handled by the
        dashboard.
    """)
    tester.look_for("""
        A compaction card that never finishes, or a reply that is lost instead of continuing after
        `/compact`.
    """)
    tester.look_for('A "thinking" state that never ends after any switch or command.')
