"""Story install-uninstall-reinstall, for an AI tester. ../../README.md says how to read it."""

from kiroagentic import agentic


@agentic.story(priority="P2")
@agentic.machines("ubuntu-24.04-desktop", "macos-arm64")
def test_install_uninstall_reinstall(tester):
    """Uninstall Kiro Crew, then install it again

    As someone who wants Kiro Crew off my machine, or a fresh start after a broken install, I want
    the uninstall to remove the program and what it runs in the background, and a later install to
    pick up my data or start clean as I choose, so that I stay in control of my machine.
    """
    tester.play("""
        On a machine without pipx, install Kiro Crew with the README's one-line install and run
        `kirocrew service install`. Open the dashboard, sign in and send "Remember that my favourite
        colour is teal."
    """)
    tester.play("""
        Follow "Uninstalling" in the install guide: first the steps for every install, then the part
        for the managed venv. Leave out each comment (from the "#" on), here and below.
    """)
    tester.play("Look for a process and a service of Kiro Crew, and for its command.")
    tester.play("""
        Install and start it again the same way. Open the dashboard and ask in a new chat "What is
        my favourite colour?"
    """)
    tester.play("""
        Follow "Clean reinstall" in the same guide. Its step 2 is the part for the managed venv once
        more. Then start Kiro Crew and open the dashboard in a new private window.
    """)

    tester.check("""
        After the uninstall nothing of Kiro Crew runs, no service of it is left, and there is no
        command `kirocrew`.
    """)
    tester.check("The guide says that the data home is kept, and where it is.")
    tester.check("""
        After the first reinstall the answer is teal, the old chat is there, and the first-run
        screens do not come back.
    """)
    tester.check(
        "After the clean reinstall the first-run screens appear, and no old chat is there."
    )

    tester.look_for("What the uninstall lists as left in place.")
    tester.look_for("A command of the guide that this system's default shell refuses.")
