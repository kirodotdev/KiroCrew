"""Story chat-errors-and-retries, for an AI tester. It has no gate, so it only reports. README.md says how to read it.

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
        Before the story, point the dashboard at a stand-in for the model: a fake model service that
        answers normally until you tell it to misbehave. Apply the fault a step names when the
        tester asks for it, and remove it after the step.
        """,
        """
        For the timeout step, turn on the browser's own network throttling (offline, or slow enough
        that a request to /api/chat times out) on request, and turn it off again.
        """,
        """
        For the sign-in-proxy step, expire the session of the test proxy in front of the gateway on
        request, so a send to /api/chat is answered with the proxy's login page instead of the
        gateway.
        """,
        r"""
        Before the paste step, put text on the tester's clipboard that contains a lone UTF-16
        surrogate (for example "before \uD83D after", with no low surrogate after it), using a
        prepared test page or script.
        """,
        """
        For the retry step, stop the fake model service's process on request and keep it stopped
        until the tester says the chat has given up retrying.
        """,
    ],
    known_issues="#14699 #12968 #18733 #19133 #375 #212 #2696 #25561 #20490 #4487 #21836",
)
@linux
@agentic.budget(minutes=40)
@agentic.variant(
    "kiro-cli-missing-feature-request",
    change="""
        Set `agent.acp_backend` to the kiro-cli harness on a host where kiro-cli is not installed,
        open a new chat and send "Hello." The chat must show the kiro-cli-not-found error with a
        Request a Feature choice that opens a GitHub issue form (do not submit it). Then set the
        backend back to the default harness on the same host, still not signed in to Kiro, and send
        "Hello." again: a Kiro sign-in card must show instead of the GitHub issue form.
    """,
    sign_in="github",
    preconditions={"machine": "crew-installed"},
    known_issues="#21774",
)
@agentic.variant(
    "content-filter-refusal",
    change="""
        Use the Kiro backend with kiro-cli signed in, and send a prompt that the model service's
        content filter blocks (the operator supplies a harmless test prompt that always trips it). A
        refusal card must show the refusal category and a suggested model, and a hint about the
        setting `agent.refusal_fallback_model`. Then set `agent.refusal_fallback_model` to a second
        available model and send the same prompt: the chat must retry once on the fallback model,
        and the next normal turn must use the primary model again.
    """,
    preconditions={"kiro_cli": "signed-in"},
    known_issues="#9147 #19904 #11240",
)
@agentic.variant(
    "transient-5xx-zh-cn",
    change="""
        Switch the dashboard language to Simplified Chinese (zh-CN), then ask the operator to make
        the model service answer one request with a 503 and succeed after that. Send "你好". The chat
        must show a warning in Chinese about the temporary failure, then a Chinese "Connection
        restored" notice, then the normal reply, with no English text in either notice.
    """,
    known_issues="#9793",
)
@agentic.variant(
    "claude-fails-to-start",
    change="""
        Select the Claude Code harness on a host where Claude Code is installed but cannot start
        (the operator makes its launch command exit with an error), using the real harness and not
        the fixture, then send "Hello." The chat must show the harness's own start error, and must
        not show a looping "Connection lost - retrying…" notice.
    """,
    known_issues="#30982",
)
@agentic.variant(
    "restart-drops-slack-attachments",
    change="""
        Connect the crew to a disposable test Slack workspace. While the gateway is shutting down
        and refusing new messages, post one Slack message to the crew that carries 12 small
        attachments with distinct file names, then start the gateway again. The restart notice must
        list the names of the dropped files and, past its cap, say "and N more" with the correct N.
    """,
    known_issues="#30718",
)
def test_chat_errors_and_retries(tester):
    """Chat errors and retries: failed sends, empty replies, lost connections and error cards

    As someone who sends messages to my agent over a network that sometimes fails, I want every
    failed send, empty reply and broken connection to show a calm, accurate notice and keep my text,
    so that I know whether to wait, retry or ask for help and never lose what I typed.
    """
    tester.play("""
        Open Settings, find the turn time limit, enter 7200 and save. Reload the page and read the
        value again. Then open a chat, set a per-session turn time limit of 600 for that chat only,
        and open a second new chat and read its limit.
    """)
    tester.play("""
        Open a new chat and send "Say hello." to confirm replies work. Ask the operator to throttle
        the network so the request to /api/chat times out, then send "Write a haiku about rain."
        Wait for the failure to show.
    """)
    tester.play("""
        Ask the operator to restore the network and to expire the sign-in-proxy session. Send "Write
        a haiku about snow." and read the notice and the composer.
    """)
    tester.play("""
        Ask the operator to restore the proxy session, then to make the model service return two
        empty responses in a row. Send "List three colours."
    """)
    tester.play("""
        Ask the operator to make the model service answer once with only "I'll do that now" and no
        tool call. Send "Create a file named notes.txt in the project folder that contains the word
        hello."
    """)
    tester.play("""
        Paste the clipboard text the operator prepared (it holds a lone surrogate) into the composer
        after the words "Repeat this back to me:", and send it.
    """)
    tester.play("""
        Send "Count slowly from 1 to 20, one number per line." While the chat shows a retrying
        notice, ask the operator to stop the model service and keep it stopped. Wait until the chat
        stops retrying.
    """)
    tester.play("""
        Ask the operator to restart the model service, then to make every new session start fail
        with the same error. Start a new chat and send "Hello" until the same session-start error
        card has shown twice.
    """)
    tester.play("""
        On the error card, choose Restart gateway, read the second step it asks for, and confirm it.
    """)
    tester.play("""
        After the page reloads, make the same error happen again and, on the error card, choose Ask
        the agent. Read the first message of the chat that opens.
    """)
    tester.play('Ask the operator to remove every fault. Send "Say hello." in a new chat.')

    tester.check("""
        The turn time limit still reads 7200 after the reload, the per-session limit of 600 applies
        only to the chat it was set in, and the second chat shows 7200.
    """)
    tester.check("""
        A send whose request to /api/chat timed out leaves the message bubble pending, and no Resume
        button is offered for it.
    """)
    tester.check("""
        When the sign-in proxy has expired, the typed text is back in the composer, nothing is
        stored in the chat, and the notice reads "Send failed" with no hint about signing in.
    """)
    tester.check("""
        Two empty model responses trigger exactly one automatic continuation, and the user sees a
        calm info notice, not a red error card.
    """)
    tester.check("""
        When the agent says it will do something but makes no tool call, one automatic continuation
        follows and carries it out: notes.txt exists and contains hello.
    """)
    tester.check("""
        Text with a lone surrogate sends and gets a normal reply, with no error card and no failed
        send.
    """)
    tester.check("""
        When the retries give up because the backend stays down, the pending message shows the
        notice "Connection interrupted".
    """)
    tester.check("""
        The repeated session-start error card offers a two-step Restart gateway, and the page
        reloads when the restart finishes.
    """)
    tester.check("""
        Ask the agent opens a new chat session whose first message holds the error report from the
        card.
    """)
    tester.check("""
        Every notice and card above says in plain words what happened, and once the faults are
        removed a new chat answers "Say hello." normally.
    """)

    tester.look_for("Whether any failure leaves the composer disabled or the typed text gone.")
    tester.look_for("""
        Notices that read like a sign-in problem when the cause was a network timeout, or the
        reverse.
    """)
    tester.look_for("Whether the same failure shows both a toast and an error card, or two cards.")
    tester.look_for("Retry or reconnect notices that never clear after the connection is back.")
