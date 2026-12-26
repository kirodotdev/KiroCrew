"""Story providers-model-defaults-and-pins, for an AI tester. It has no gate, so it only reports. ../../README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic

from ...presets import linux_and_mac


@agentic.story(
    priority="P0",
    sign_in="builder_id",
    preconditions={"kiro_cli": "signed-in"},
    operator_steps=[
        """
        Approve the Kiro sign-in with the test identity. Sign Kiro CLI in with the same identity so
        the Kiro CLI harness can be chosen for two of the steps.
        """,
        """
        Link the test Slack channel to Kiro Crew before the story, and have a prompt ready that
        makes the agent work for about a minute.
        """,
        "For the throttling step, arrange a model the test identity is currently throttled on.",
        "For the refusal step, have a prompt ready that the pinned model is known to refuse.",
    ],
    known_issues="""
        #8834 #659 #9514 #9789 #4351 #23308 #14267 #1097 #19507 #21525 #21681 #843 #2643 #18037
        #5431 #14330 #25655 #1985 #1611 #8615 #17892 #1600 #29310
    """,
)
@linux_and_mac
@agentic.budget(minutes=60)
@agentic.variant(
    "sagemaker-decisions",
    change="""
        Open Settings → Decisions and pick "Your SageMaker endpoint". Enter an endpoint name, a
        Region and an AWS profile that exists in the test machine's AWS config, and save. It must be
        saved and shown in the audit list. Then repeat with a profile name that is not in the AWS
        config: the save must be refused with the profile named.
    """,
    machines=["ubuntu-24.04-desktop"],
    known_issues="#30747",
)
def test_providers_model_defaults_and_pins(tester):
    """Which model answers: the default, an agent's pin, an app's model, auto and fallback

    As someone who sets models in several places (Settings, an agent, an app, a scheduled job), I
    want the chip in the chat to always name the model that really answers, so that I know what I am
    paying for and which setting wins.
    """
    tester.play("""
        Open Settings → Chat → Model and set the global default model to one model other than the
        one shown (for example Sonnet 5.5). Open a new chat and read the model chip before typing.
        Send "Say hello and tell me which model you are."
    """)
    tester.play("""
        Make a custom agent that pins a different model. Open Settings → Chat → Default Model again
        and read the page. Start a chat with that agent and send "Say hello and tell me which model
        you are."
    """)
    tester.play("""
        Open an app's settings (an app from the Apps page) and set its model to a specific model.
        Start a session in the app and send "Say which model you are." Then set the app's model to
        Inherit and start a new session.
    """)
    tester.play("""
        In a terminal run `kirocrew agent update AGENT_NAME --model MODEL_ID`, replacing AGENT_NAME
        with your agent's name and MODEL_ID with a model id from the picker, then open a new chat
        with that agent and read the chip. Send "Say which model you are."
    """)
    tester.play("""
        In a chat pick Auto in the picker. Then pin a specific model on an agent spec that was made
        before, set the global default to `auto`, and open new chats with that agent and with the
        default agent.
    """)
    tester.play("""
        Set `agent.fallback_model` to auto in the config file and restart. Use the throttled model
        or the burst from the operator steps and send a message that gets the throttle error. Read
        the chat. Then set `agent.fallback_model` to an empty string, restart, and send the same
        message again.
    """)
    tester.play("""
        Start a long task from the linked Slack channel (the prepared prompt). While it is still
        running, switch the model in the dashboard for that chat.
    """)
    tester.play("""
        Choose the Kiro CLI harness. In the agent editor set the model field of an agent to `gpt-x`
        and save. Then pin Opus 5.5 on a Kiro CLI chat for a model that has no Kiro CLI id.
    """)
    tester.play("""
        Open the model picker and read the model names, the multiplier (for example ×1.3) next to
        each, and whether a model the plan no longer includes is listed.
    """)
    tester.play("""
        Choose Codex in Settings → Agent Harness. Set `agent.model` in the config file to a model id
        Codex does not serve, restart, and start a chat. Send "Say hello."
    """)
    tester.play("""
        Create a scheduled job (Schedule) and a sub-agent request whose model is written as
        `provider/model` and as a short name with effort, such as `sonnet[high]`. Run both once.
    """)
    tester.play("""
        Set `agent.role_models` in the config file so background work (titles, summaries) uses a
        cheap model. Remove any Haiku model from the choice. Start a new chat and send three
        messages. Look at the chat title and at which model the Usage page shows for the background
        calls.
    """)
    tester.play("""
        On the Kiro CLI harness pin the model chosen for the refusal step and send the prepared
        prompt it is known to refuse. Read the transcript, the chip and the Usage tab.
    """)

    tester.check("""
        The chip shows the global default before the first message, and the first turn answers with
        that model.
    """)
    tester.check("""
        Settings → Chat → Default Model shows a notice that an agent has its own pin which overrides
        this default. The chat with that agent answers with the agent's pin.
    """)
    tester.check("""
        The app session uses the app's model; after Inherit the new session uses the global default.
    """)
    tester.check("""
        The chip shows the model the session really runs, which is the one set from the command
        line, not the old one.
    """)
    tester.check("""
        Auto sticks when picked. Agents follow auto when the global default is auto, and the old
        per-agent pin is cleared rather than overriding auto.
    """)
    tester.check("""
        With fallback auto the turn is retried on the fallback model and the chat shows a visible
        note, and the effort is applied again. With an empty fallback the chat shows the throttle
        error and does not retry.
    """)
    tester.check("""
        The switch applies after the Slack-driven turn ends. The dashboard shows no error such as
        409 or "busy" and the Slack turn is not cut off.
    """)
    tester.check("""
        The gpt-x save is refused with invalid_model and a hint naming valid ids. The unsupported
        pin is refused in plain words and not run.
    """)
    tester.check("""
        The picker names the models (Opus 5.5, Sonnet 5.5, Fable 5.1) with a multiplier such as ×N
        next to each. A model that is no longer in the plan is hidden rather than listed.
    """)
    tester.check("""
        The session starts on a model Codex serves and answers, and does not stop with an error.
    """)
    tester.check("""
        Both runs resolve to the intended model and run; the effort in the short form is applied.
    """)
    tester.check("""
        Background calls use the role model, and the chat still gets a title with no Haiku model
        available.
    """)
    tester.check("""
        The transcript names the model that actually answered. The pin in the chip does not drift to
        it, and a turn that was recovered is not labelled a refusal.
    """)

    tester.look_for("Whether the chip ever shows a model for a moment that the turn did not use.")
    tester.look_for("""
        Whether the same setting is reachable from two places in Settings, and which one wins.
    """)
    tester.look_for("How long the fallback retry takes compared with a plain turn.")
