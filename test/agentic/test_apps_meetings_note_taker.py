"""Story apps-meetings-note-taker, for an AI tester. It has no gate, so it only reports. README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic

from .presets import linux_and_mac


@agentic.story(
    priority="P2",
    sign_in="builder_id",
    operator_steps=["Play a recorded test meeting into the machine's microphone input."],
    known_issues="""
        #1949 #2195 #2268 #2425 #3576 #4380 #5739 #5740 #5741 #6927 #9300 #9660 #9717 #10312 #10445
        #14429 #19948 #23335
    """,
)
@linux_and_mac
@agentic.budget(minutes=40)
def test_apps_meetings_note_taker(tester):
    """Take meeting notes with the Meetings app and keep the transcript

    As someone who lets the agent take notes in meetings, I want the note-taker to capture, pause,
    translate and keep transcripts reliably, so that I can trust the minutes afterwards.
    """
    tester.play("Start the note-taker; then start one with agents_enabled: [].")
    tester.play('Add a dictionary term with an emoji and an alias "C++", then say both.')
    tester.play("Press Pause, then broadcast from another tab.")
    tester.play("Start a second meeting while another is in review.")
    tester.play("Translate a typed line, edit the minutes, press Cancel, then revert.")
    tester.play("Click the title, rename, then Esc; rename again and Enter; make one save fail.")
    tester.play("Paste a screenshot into a meeting note, then ask the agent to change it.")
    tester.play("""
        Delete an ended meeting, reload; add an all-day event in the Los Angeles time zone.
    """)
    tester.play("Import a long audio file.")

    tester.check("It runs with the newest captions first; the second has no agents.")
    tester.check("The emoji term stays intact and the alias matches.")
    tester.check('No agent receives the broadcast, and "Pausing…" shows.')
    tester.check("The start is refused with 409 naming the blocking meeting and its status.")
    tester.check("No [chat] prefix appears, Cancel asks to confirm, and revert restores.")
    tester.check("Esc cancels, Enter saves, and a failed save keeps the draft.")
    tester.check("The screenshot is autosaved inline, and the agent cannot modify it.")
    tester.check("""
        The meeting is deleted, the transcript persisted before that, and the event shows the right
        date.
    """)
    tester.check("Transcript lines appear, split automatically, with no 413.")

    tester.look_for("Transcript lines lost across a reload.")
