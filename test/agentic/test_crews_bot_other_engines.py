"""Story crews-bot-other-engines, for an AI tester. It has no gate, so it only reports. README.md says how to read it.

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
        Before the story, install Claude Code and Codex on the machine and sign both in with test
        accounts, and make a Bot "Scout".
        """,
        """
        Before the last step, make a Bot named "plan" and a Bot named "default" in the dashboard
        (the seeded names the Kiro engine reserves), both with a few messages of history.
        """,
    ],
    known_issues="#20998 #12789 #12795 #12841 #19053 #19243 #12889",
)
@linux
@agentic.budget(minutes=45)
@agentic.variant(
    "opencode-engine",
    change="""
        Install OpenCode, set Scout's engine to it, and repeat the Codex step. The worker tools must
        work and the Bot's panel must be available.
    """,
)
@agentic.variant(
    "goose-engine",
    change="""
        Install Goose, set Scout's engine to it, and repeat the Codex step. The worker tools must
        work and the Bot's panel must be available.
    """,
)
@agentic.variant(
    "deepseek-engine",
    change="""
        Set Scout's engine to the DeepSeek route with a test key, and repeat the Codex step. The
        worker tools must work and the Bot's panel must be available.
    """,
)
@agentic.variant(
    "switch-back-to-kiro",
    change="""
        After the Claude Code step switch Scout back to the Kiro engine. The picker must list the
        Kiro models again, with the earlier chat history intact.
    """,
)
def test_crews_bot_other_engines(tester):
    """My Bot runs on Claude Code, Codex or the Kiro engine and keeps working like a Bot

    As a user who prefers another coding agent for some Bots, I want a Bot to run on that engine and
    still offer its models, its worker tools and its panel, so that changing engine does not turn my
    Bot into a different product.
    """
    tester.play("""
        Set Scout's engine to Claude Code in its profile, open its chat and open the model picker.
    """)
    tester.play("""
        Set Scout's engine to Codex, open its chat and send "Start a worker to count the files in my
        home folder, wait for it, and tell me the count." Open the Bot's side panel.
    """)
    tester.play("""
        Switch the engines of the Bots "plan" and "default" to the Kiro engine (KAS) one after the
        other, open each chat and send "hello".
    """)

    tester.check("The model picker lists only Claude Code models, none from other engines.")
    tester.check("""
        The worker tools work on the Codex engine: Scout starts the worker, waits and reports the
        count, and the Bot's panel is available with its session controls.
    """)
    tester.check("""
        Both Bots start on the Kiro engine and answer "hello"; neither switch is refused with a
        message about renaming a seeded Bot.
    """)

    tester.look_for("A Bot on another engine that loses its panel or its worker tools.")
    tester.look_for("A model name from the old engine left in the picker after switching.")
