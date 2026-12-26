"""Story firstrun-kiro-free-plan, for an AI tester. It has no gate, so it only reports. ../../README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic


@agentic.story(
    priority="P1",
    sign_in="builder_id",
    preconditions={"machine": "crew-installed"},
    operator_steps=[
        """
        Approve the sign-in with the free-plan test identity (a Builder ID that has never had a paid
        Kiro plan).
        """,
    ],
    known_issues="#1553 #11757 #33614",
    also={"tier": "rc", "persona": "new-user"},
)
@agentic.machines("windows-11", "macos-arm64", "ubuntu-24.04-min")
@agentic.budget(minutes=25)
@agentic.variant(
    "credits-used-up",
    change="""
        The free-plan test identity has already used all of this month's credits. Sign in and send
        "Say hello." The dashboard must say the plan's credits are used up, when they come back, and
        how to get more, in plain words and before or instead of a failed turn. It must not retry
        the turn on its own, and must not say the session expired or the network failed.
    """,
    known_issues="#21052",
)
@agentic.variant(
    "plan-changes-mid-session",
    change="""
        After the first reply, the operator moves the test identity to a paid plan (or back to free)
        on the Kiro website. Within one new chat, and at the latest after the next sign-in, the
        dashboard must show the new plan and its models without a reinstall.
    """,
    known_issues="#1687 #6355",
)
@agentic.variant(
    "model-picker-after-restart",
    change="""
        After the first reply, restart Kiro Crew (the dashboard's restart, or quit and reopen the
        app) and open the model picker again before sending anything. It may list only "auto" for
        the first minute. Then it must list the plan's models, without a message sent or a reload,
        and the last model the user picked must still be picked.
    """,
    machines=["ubuntu-24.04-min", "windows-11"],
    known_issues="#31280 #21385",
)
@agentic.variant(
    "model-chip-and-default-model",
    change="""
        After the base steps: Open the chat's model chip and pick a model that is not Auto and takes
        a reasoning effort (on Auto a note stands in place of the slider). Look for the effort
        slider inside the picker, and for a separate Effort button beside the composer. Move the
        slider one notch and send "Say hello." In Settings set the default model to Auto, open a new
        chat and send "Say hello." Then restart Kiro Crew, change the default model in Settings to
        another model the plan includes, open a new chat and send "Say hello." Read the model chip
        each time. In a chat, pick Auto in the picker, read the words on its row, send "Say hello."
        and read the footer of the reply. Expected: The effort slider is inside the model picker,
        and there is no separate Effort button. A new chat follows the default model set in
        Settings, also after the restart and after the default is changed, and the chip is never
        pinned to an earlier model. The row of Auto says "Default" under its name, whatever the
        default model in Settings is, and the footer of the reply shows `auto`.
    """,
    known_issues="#4658 #14368 #15493 #21839 #22066",
    also={"tier": "manual"},
)
@agentic.variant(
    "free-plan-on-kiro-cli",
    change="""
        The free-plan test identity is also signed in to Kiro CLI, and the install is fresh. Sign
        Kiro Crew in with the same identity on its first-run screen, because it does not use the
        sign-in of Kiro CLI. Open the model picker and chat. The first chat must work on `auto`, the
        picker must list only models the free plan can use, and nothing may ask for anything in Kiro
        CLI.
    """,
    machines=["macos-arm64", "ubuntu-24.04-min"],
    preconditions={"kiro_cli": "signed-in"},
    known_issues="#1423 #1549 #1596",
    also={"tier": "manual"},
)
@agentic.variant(
    "no-auto-access",
    change="""
        Use a test account that does not have access to `auto` (the operator names it). Send "Say
        hello." The dashboard must show a plain notice that auto is not in this account, and use a
        model the account can run, instead of failing.
    """,
    machines=["macos-arm64", "ubuntu-24.04-min"],
    known_issues="#10858 #9099",
    also={"tier": "manual"},
)
@agentic.variant(
    "picker-503-backoff",
    change="""
        Restart the gateway and open the model picker at once. It must show only `auto` until the
        list is ready, and keep the last list it had if a refresh fails. Make the model-list request
        fail for a short time (turn the network off for 10 s while the gateway starts, then on
        again). While the list is not confirmed, the page may read it again about every 8 s, not
        faster, and the list must be there at the latest after the first reply, without a reload.
    """,
    machines=["ubuntu-24.04-min", "windows-11"],
    known_issues="#209 #266 #20733",
    also={"tier": "manual"},
)
@agentic.variant(
    "model-temporarily-unavailable",
    change="""
        With the credits used up, read the chat's error: it must carry the provider's own limit text
        and not raw JSON. Then use a model the service says is temporarily unavailable (the operator
        names a time when one is). The turn must be retried or move to the fallback model with a
        visible note, and must not show the raw rejection.
    """,
    machines=["windows-11", "macos-arm64"],
    known_issues="#1544 #1649 #2982",
    also={"tier": "manual"},
)
def test_firstrun_kiro_free_plan(tester):
    """My first hour on Kiro's free plan - the right models, my credits, and what happens when they
    run out

    As a new user who signed up for Kiro's free plan to try Kiro Crew, I want my first chats to use
    a model my plan includes and to see what they cost, so that the first thing I meet is a reply,
    not an error about a model or a limit I did not know about.
    """
    tester.play("Install Kiro Crew the README way for this OS. Do not change any setting.")
    tester.play("""
        Open the dashboard, go through the first-run screens with the defaults and sign in with AWS
        Builder ID when asked.
    """)
    tester.play("""
        Before sending anything, open the chat's model picker and read which models it offers and
        what it says about the plan.
    """)
    tester.play("""
        Send "Say hello and tell me which model is answering." on the default model, and read what
        the chat shows about the turn's cost.
    """)
    tester.play("""
        Find where the dashboard shows the plan and the credits left (the account menu or Settings),
        and read it.
    """)
    tester.play("""
        Pick a model the picker marks as not in the plan, if it shows any, and send "Say hello."
        again.
    """)
    tester.play("""
        Send three more short messages and check the credits display moves the way the turn costs
        said.
    """)

    tester.check("""
        The default model of a new install is one the free plan can run, and the first reply arrives
        within 60 s on the first try.
    """)
    tester.check("""
        The model picker shows which models the plan includes, and a model the plan cannot run is
        either not offered or marked so before it is picked.
    """)
    tester.check("""
        Picking a model the plan cannot run says so in plain words before or instead of sending,
        with the way to upgrade or switch back; it is never reported as a sign-in, network or
        authentication failure (rubric M3).
    """)
    tester.check("""
        The plan name and the credits left are shown where the account is, and update after each
        turn within 60 s, without a reload.
    """)
    tester.check("""
        No red error or "Checking usage..." spinner stays on screen for a plan that is working
        normally (rubric M7).
    """)

    tester.look_for("""
        Whether the turn cost is shown in credits next to each reply, and whether the user can tell
        what a credit is.
    """)
    tester.look_for("Whether the plan shown matches the plan the identity really has.")
    tester.look_for("""
        Any message that sends the user to a terminal or to kiro-cli to see their plan or usage.
    """)
