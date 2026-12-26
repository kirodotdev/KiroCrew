"""Story providers-switch-harness, for an AI tester. It has no gate, so it only reports. ../../README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic

from ...presets import linux_mac_and_windows


@agentic.story(
    priority="P0",
    sign_in="builder_id",
    preconditions={"machine": "crew-installed", "kiro_cli": "signed-in"},
    operator_steps=[
        """
        Before the story sign Kiro CLI in with the test identity, and install Claude Code and sign
        it in with its own test account. Approve the Kiro sign-in in the dashboard with the same
        test identity.
        """,
        "Do not change any Kiro Crew setting before the story starts.",
    ],
    known_issues="#20359 #9871 #11930 #6516 #11714 #19071 #10093 #22882 #10244 #24564 #26123",
    also={"persona": "returning-user"},
)
@linux_mac_and_windows
@agentic.budget(minutes=45)
@agentic.variant(
    "stored-kiro-backend-with-v3",
    change="""
        The config file holds `agent.acp_backend: "kiro"` (set by an older release) and the
        installed Kiro CLI offers its v3 agent. Restart Kiro Crew, open a chat, then run `kirocrew
        chat` in a terminal. Both must use Kiro Agent, with one short bell note per install about
        the change (not one per restart). Repeat with a Kiro CLI that only has v2: that one stays on
        Kiro CLI with no note.
    """,
    machines=["ubuntu-24.04-desktop"],
    known_issues="#25350 #25808",
)
def test_providers_switch_harness(tester):
    """Switching the coding agent: Kiro Agent, Kiro CLI and Claude Code, models and failover

    As someone who tries more than one coding agent, I want to switch the harness in Settings and
    see each one's own models, name and needs at once, so that I never run a chat on a model the new
    agent cannot serve.
    """
    tester.play("""
        Install Kiro Crew the README way for this OS and sign in with the test identity. Do not
        touch Settings. Open Settings → Agent Harness and read which harness is selected and in what
        order the choices are listed. Open a chat and send "Say hello and tell me which agent is
        answering."
    """)
    tester.play("""
        In Settings → Agent Harness choose Kiro CLI explicitly and save. Restart Kiro Crew the way
        the dashboard offers (or quit and reopen the app). Open Settings → Agent Harness again, then
        a new chat.
    """)
    tester.play("""
        Open the Agent Harness detail page. Choose Claude Code and press Re-check. Read the
        capability card (how many of 7 it says the harness supports), the Kiro sign-in card, the
        harness name and its logo. Then choose Kiro Agent and read the same things.
    """)
    tester.play("""
        In a chat, choose Kiro Agent in Settings → Agent Harness, open the chat's model picker and
        pin one model. Then switch to Kiro CLI, save, and open the picker again without restarting.
        Then switch to Claude Code, save, open the picker again. After each switch note which models
        are listed and which one the chip shows.
    """)
    tester.play("""
        On Claude Code, start a new chat and send "Say hello." Wait for the chat to get a title in
        the chat list.
    """)
    tester.play("""
        Open the model picker and hide one model you are not using (the hide control next to it).
        Then hide the model that is currently active as well. Switch the harness to Kiro CLI and
        back, and open the picker again. Read how the effort level is shown for the models.
    """)
    tester.play("""
        Open Kiro Crew's config file in its data folder and set an `agent.acp_failover` chain that
        lists a second harness that is installed. Restart. Ask the agent "Start a sub-agent on
        OpenCode and have it say hello" when OpenCode is not installed. Then empty the chain (the
        default) and ask again. Finally add a trigger that is only transient (a network blip) to the
        chain and restart Kiro Crew.
    """)

    tester.check("""
        A fresh install with no choice made has Kiro Agent selected and listed first, and the first
        chat works on it.
    """)
    tester.check("""
        The explicit Kiro CLI choice is kept after the restart and is not changed back to Kiro
        Agent; the new chat runs on Kiro CLI.
    """)
    tester.check("""
        The harness page shows one capability card that reads like "supports N of 7"; Re-check runs
        a probe and updates it within 30 s. The Kiro sign-in card shows only when Kiro Agent is
        offered. The default engine is called "Kiro Agent" and each harness has its own logo.
    """)
    tester.check("""
        After each switch the picker lists the new harness's own models within a few seconds, with
        no restart. A model pinned on the previous harness is not carried over, and the first chat
        and its title generation work on every harness.
    """)
    tester.check("""
        A hidden model stays hidden after switching harness and back, the model that is active is
        always shown even if it was hidden, and the effort level is shown inline in the picker
        rather than in a separate menu.
    """)
    tester.check("""
        With a chain set, the sub-agent runs on the next harness in it and says so. With no chain it
        fails with a clear error as before and never silently runs on Kiro. The transient trigger is
        refused when the config loads, with a message naming it.
    """)

    tester.look_for("""
        Whether the capability card's count changes between Re-check presses on the same harness.
    """)
    tester.look_for("""
        Whether switching harness ever leaves the model chip showing a model the new harness does
        not offer.
    """)
    tester.look_for("Seconds between saving a harness choice and the picker showing its models.")
