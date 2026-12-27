"""Story firstrun-chapters-first-mate, for an AI tester. ../../README.md says how to read it."""

from kiroagentic import agentic


@agentic.story(priority="P0", preconditions={"machine": "crew-installed"})
@agentic.variant(
    "reload-mid-tour",
    change="""
        Reload the browser on the screen about you, after you chose a role there. The same screen
        must come back, with the role still chosen.
    """,
    known_issues="#20581",
)
@agentic.variant(
    "replay",
    change="""
        After the last step, type `/onboarding` in a chat and go through the screens again. They must
        start again at "Pick your look", and Bots must still show one first mate.
    """,
)
def test_firstrun_chapters_first_mate(tester):
    """First start in the dashboard, then the first mate

    As a new user who has just installed Kiro Crew, I want the first-run screens to set it up for me
    and my first mate to introduce itself, so that I understand what it can do and end up in a
    working chat.
    """
    tester.play("Open the dashboard for the first time and sign in to Kiro on its first screen.")
    tester.play("""
        Go through the other first-run screens with the defaults and read each one: your look, about
        you, then a short tour of Schedule, Apps and Sessions. A screen to import comes before them
        only when the setup of another agent is on this machine.
    """)
    tester.play("""
        Open Bots in the left rail. The one Bot there, your first mate, opens by itself. When it
        greets you, give it a name.
    """)
    tester.play("Follow the tour of its tabs that it then starts.")
    tester.play('Ask it "What can you do for me today?" and read the reply.')

    tester.check("Every first-run screen can be skipped or finished, and none is a dead end.")
    tester.check("""
        The first mate speaks first. It asks what to call it, says in plain words what a Bot is, and
        says that it shows you how to work with it once it has a name.
    """)
    tester.check("It uses the new name from then on, and Bots shows that name too.")
    tester.check(
        "The tour stops at its Profile, its Schedules and its Goals, and says what each is."
    )
    tester.check("""
        The last reply answers the question: it names work that it can take on, or asks what this
        user does.
    """)

    tester.look_for("The time from the first page to the last reply.")
    tester.look_for('A word that a new user cannot know ("harness", "ACP") without an explanation.')
