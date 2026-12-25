"""Story cron-schedule-expressions-and-time-zones, for an AI tester. It has no gate, so it only reports. README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic

from .presets import linux_and_mac


@agentic.story(
    priority="P1",
    sign_in="idc",
    preconditions={"kiro_cli": "signed-in"},
    operator_steps=[
        """
        For the first step only, a person sets the test machine's time zone to America/Los_Angeles
        and its clock to Friday 2026-10-30 21:50 local time, with automatic time sync off, and
        restores both after the story.
        """,
    ],
    known_issues="#24718 #24084 #9850 #335 #9773 #331",
)
@linux_and_mac
@agentic.budget(minutes=40)
@agentic.variant(
    "host-without-tzdata",
    change="""
        Use a machine with no OS time-zone database (remove the tzdata package or its
        /usr/share/zoneinfo folder). Create a job with the time zone America/Los_Angeles: it must be
        accepted and must fire at the right local time, because the zone rules ship with Kiro Crew.
        Then put back an old tzdata package and run `kirocrew doctor`: it must print a warning that
        the time-zone data is old, and name how to update it, while the job still works.
    """,
    machines=["ubuntu-24.04-min", "debian-12"],
    known_issues="#22931 #19888",
)
def test_cron_schedule_expressions_and_time_zones(tester):
    """A schedule I type in is understood the way I meant it, checked when I save it, and keeps its
    wall-clock time through a clock change

    As a user who types cron expressions, time zones and delays through the agent, the terminal and
    the API, I want wrong input refused with a clear message and right input to keep firing at the
    local time I meant across daylight-saving changes, so that a job set for 22:00 does not quietly
    move to 21:00 or never run.
    """
    tester.play("""
        Before the story, make ~/projects/demo and sign Kiro Crew in. Open the dashboard on the
        Schedule page.
    """)
    tester.play("""
        Create a job with the cron expression `0 22 * * 1-5` and the time zone America/Los_Angeles,
        with the message "Say the time". Read its next run time, let it fire at 22:00 on Friday
        2026-10-30, set the clock to Sunday 2026-11-01 at 23:50 (after the clocks went back that
        morning) and read the next run time, then set the clock to Monday 2026-11-02 21:55 and let
        it fire.
    """)
    tester.play("""
        In a dashboard chat ask the agent to create a job with the cron expression `0 * * * * *`
        (six fields, with seconds). Then ask for one with `@daily`.
    """)
    tester.play("""
        In a terminal run `kirocrew cron add --cron "99 * * * *" --message "x"`. Then send the same
        expression to the gateway with `curl -i -X POST http://localhost:5476/api/crons`, using the
        same JSON body the dashboard sends and the same session header, with the cron field set to
        "99 * * * *".
    """)
    tester.play("""
        In the chat ask the agent to create a job with the time zone "Mars/Phobos", and then one
        that runs once "at 2020-01-01 09:00".
    """)
    tester.play("""
        Send `POST /api/crons` with the one-shot body the dashboard sends but with `"delay": 120`
        and a message "say hi once". Wait 3 minutes and read the Schedule page.
    """)

    tester.check("""
        The job fires at 22:00 wall-clock time on the Friday and again at 22:00 on the Monday, and
        the next run time shown on the Sunday night is Monday 22:00 (not 21:00 or 23:00, and not
        Saturday or Sunday).
    """)
    tester.check("""
        The six-field expression is refused with a message that says the expression must have five
        fields; `@daily` is accepted and shows a next run of the next midnight.
    """)
    tester.check("""
        The terminal command prints a clean one-line error that the minute field is out of range,
        with no Python traceback, and the REST call answers with a 400 status and the same message.
    """)
    tester.check("""
        The bad time zone and the past time are both refused, each with a message that says what was
        wrong (an unknown zone name; a time already past), and no job is created.
    """)
    tester.check("""
        The delay job fires once, about 2 minutes after the request, and is gone from the Schedule
        page after it ran.
    """)

    tester.look_for("""
        Whether the same expression gives the same next run in the dashboard, `kirocrew cron list`
        and the REST response.
    """)
    tester.look_for("""
        Whether the clock change makes the job fire twice or not at all on the night it moves.
    """)
    tester.look_for("Whether the job shows its own zone or the machine's zone in the list.")
