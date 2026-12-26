"""Story desktop-companion-mochi, for an AI tester. It has no gate, so it only reports. ../../README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic


@agentic.story(
    priority="P2",
    sign_in="builder_id",
    operator_steps=[
        "Plug in a second monitor where the step asks, and sleep and wake the computer.",
    ],
    known_issues="""
        #1258 #1468 #2151 #3114 #3125 #3188 #3325 #3341 #4928 #4935 #6417 #6421 #6423 #10799 #11945
    """,
)
@agentic.machines("macos-arm64", "windows-11")
@agentic.budget(minutes=25)
@agentic.variant(
    "windows-cursor",
    change="""
        On Windows, move the mouse across the pet overlay many times and over its edges. The cursor
        never flickers or changes shape on the overlay.
    """,
    machines=["windows-11"],
    known_issues="#24675",
)
def test_desktop_companion_mochi(tester):
    """I turn on the Crew Companion pet, live with it, and turn it off

    As a desktop app user who likes a little company on screen, I want to turn on the Crew Companion
    (Mochi), use it to reach my agent, and turn it off again, so that it helps without getting in my
    way or slowing my computer.
    """
    tester.play("""
        In the desktop app turn on Crew Companion. Start a long reply in a chat while the pet
        appears. Pick or upload a custom pet pack and save it.
    """)
    tester.play("""
        Look at the Dock icon, click the pet's speech bubble button, then drag the pet to a second
        monitor.
    """)
    tester.play("""
        Hide the dashboard window, click the pet, then close the chat it opened. Take a screenshot
        of one window (Cmd+Shift+4, then Space).
    """)
    tester.play("""
        In the Companion settings change a value, then close the settings window without saving.
    """)
    tester.play("Move the mouse back and forth across the pet.")
    tester.play("""
        Turn Crew Companion off. Then switch Spaces or virtual desktops, sleep and wake the
        computer, and plug in or unplug a monitor.
    """)

    tester.check("""
        A pet window appears, the agent's tools are found, the greeting waits until the running
        reply is done, and the custom pack is kept after a restart.
    """)
    tester.check("""
        The Dock icon stays, the bubble opens a chat session, and there is only one pet across all
        monitors.
    """)
    tester.check("""
        The dashboard stays hidden after the chat closes, and the pet overlay cannot be picked as a
        window in the screenshot.
    """)
    tester.check("The app asks whether to throw away the unsaved change.")
    tester.check("The mouse cursor does not flicker over the pet.")
    tester.check("""
        "Turn off" hides the pet at once, and it stays hidden through Space switches, sleep and
        monitor changes, with no overlay left behind and no background checks every few seconds.
    """)

    tester.look_for("CPU use of the app with the pet on and off, idle for 5 minutes.")
