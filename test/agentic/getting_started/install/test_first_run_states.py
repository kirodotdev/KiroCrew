"""Story install-first-run-states, for an AI tester. It has no gate, so it only reports. ../../README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic


@agentic.story(
    priority="P0",
    sign_in="builder_id",
    preconditions={"machine": "crew-installed"},
    operator_steps=[
        "Approve the sign-in with the test identity when the dashboard asks.",
        """
        Before step 7, put sample files from another AI tool in the user's home folder: a `.gemini`
        folder with a settings file that has two MCP servers (one named like a server Kiro Crew
        already has), and a `.quickwork` folder with two MCP servers (one switched on, one off) and
        one scheduled prompt. The memory or notes file in `.gemini` holds one line the tester can
        recognise.
        """,
    ],
    known_issues="""
        #1944 #1363 #23026 #556 #1188 #629 #16277 #10417 #530 #826 #3003 #3784 #23193 #30426
    """,
    also={"persona": "new-user"},
)
@agentic.machines("ubuntu-24.04-desktop", "windows-11")
@agentic.budget(minutes=50)
@agentic.variant(
    "windows-standard-user",
    change="""
        Sign in to Windows as a standard user (not in the Administrators group, no admin prompts
        accepted). Install the desktop app for this user only, then run the core flows: first run,
        sign in, a chat that writes a file in the Documents folder, a scheduled job, an MCP server
        added from the Popular list, a changed setting kept after quitting and reopening, and
        quitting the app from the tray. Nothing may fail with a permission error or work only some
        of the time, and no step may ask for an administrator password.
    """,
    machines=["windows-11"],
    known_issues="#1492 #1200",
)
def test_install_first_run_states(tester):
    """First run without Kiro CLI, setup screens that must close, and importing from other tools

    As someone opening Kiro Crew for the first time on a machine with no Kiro CLI, I want the
    first-run screens to explain what is needed, let me tell Kiro about myself, bring in my old
    tools' settings, and never trap me in a setup screen, so that I can reach a working chat in
    minutes.
    """
    tester.play("""
        On a machine with the one-line install and no Kiro CLI, start the gateway and open the
        dashboard. Read the first screen, go through every onboarding chapter with the defaults (try
        the Skip control on each one), and then open the first chat and type "Say hello." Afterwards
        type `/onboarding` in a chat.
    """)
    tester.play("""
        Open the "Set up Kiro" screen from the dashboard (Settings or the notice that links to it)
        and read the "Get Kiro CLI" card.
    """)
    tester.play("""
        In the onboarding chapter "Tell Kiro about you" choose a role and a level, but for each pick
        "Other" and type your own words (for example "park ranger" and "just started"). Finish the
        chapter, then open Settings → About you. Send "Explain what a pull request is."
    """)
    tester.play("""
        Finish setup and sign in. Close the browser tab, wait a minute, and open the dashboard
        address again five times in a row (a reload each time), watching the first second of each
        load.
    """)
    tester.play("""
        Stop the gateway. Open config.json in the data home and delete one comma so it is not valid
        JSON. Start the gateway and open the dashboard. On the first-run Import screen press "Skip
        all". Look at what is left on screen, then press "Close setup for now" and use the
        dashboard. Reload the page with the file still broken.
    """)
    tester.play("""
        Fix config.json. Find the lite agent's spec file in `~/.kiro/agents` (its name appears in
        Settings → Agents). Delete it, and when the dashboard shows the setup gate, press "Check
        again".
    """)
    tester.play("""
        With the sample `.gemini` and `.quickwork` folders in place, open the first-run Import step
        (or Settings → Import) and import from both. Where a name already exists, pick each choice
        once. Afterwards look at the imported MCP servers, the memory, and Schedule. Close the
        Import step only when you are done, then reopen the chapter.
    """)

    tester.check("""
        Where the default agent engine can start, onboarding opens and the first chat shows a clear
        sign-in screen (no 500 and no blank page). Where it cannot start, a screen detects that only
        and gives the commands to install Kiro CLI and to sign in as a personal or company user. The
        tour uses the Kiro theme, the Privacy chapter cannot be skipped, and `/onboarding` replays
        the tour.
    """)
    tester.check("""
        The "Get Kiro CLI" card does not carry a "Required" badge, because the default engine does
        not need it.
    """)
    tester.check("""
        The words typed under "Other" show up as typed in Settings → About you, and the answer about
        pull requests is pitched at a beginner.
    """)
    tester.check("""
        None of the five reloads shows the setup screen even for a moment: the dashboard opens
        straight to the chat list.
    """)
    tester.check("""
        With an unreadable config.json the dialog says that config.json cannot be read and names the
        file. "Skip all" leaves the Import screen open, "Close setup for now" closes it, and the
        dashboard works. After the next full reload the setup screen comes back (because setup is
        not finished).
    """)
    tester.check("""
        After "Check again" the lite agent spec file is written again, the gate passes and no
        restart is needed.
    """)
    tester.check("""
        A name that already exists can be resolved without losing either entry. The memory line from
        `.gemini` is in Kiro Crew's memory. The Quick MCP server that was on stays on and the one
        that was off stays off, and the scheduled prompt is listed in Schedule as a disabled job.
        The Import step stays open until the user closes it.
    """)

    tester.look_for('Whether "Skip" on a chapter is ever offered when it cannot be skipped.')
    tester.look_for('Whether the typed "Other" text is clipped or altered anywhere.')
    tester.look_for("Whether the import step says what it did not import.")
