"""Story crews-upgrade-keeps-my-bots, for an AI tester. It has no gate, so it only reports. README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic

from .presets import linux


@agentic.story(
    priority="P0",
    sign_in="idc",
    operator_steps=[
        """
        Before the story, install the previous stable release, sign in, and make a Bot "Scout" that
        was bound to one of your own agent files in ~/.kiro/agents (named "my-reviewer.json"). Give
        Scout a chat with a few messages and a tool grant that the new release removes. Write down
        the checksum of every file in ~/.kiro/agents.
        """,
        """
        Before the story, put two old Bot export files in ~/Downloads: one ending in .crewjam and
        one ending in .crewmate (the operator makes them with the older releases).
        """,
    ],
    known_issues="#23010 #24954 #25325 #23685 #23739 #23424 #23223 #24938",
    also={"persona": "returning-user"},
)
@linux
@agentic.budget(minutes=40)
@agentic.variant(
    "desktop-app",
    change="""
        The previous stable is the macOS desktop app; take the app's own update prompt instead of
        Settings → About, and run the same Bot checks.
    """,
    machines=["macos-arm64"],
)
@agentic.variant(
    "bot-without-custom-agent",
    change="""
        Use a Bot that was never bound to a custom agent. After the update its chat must run on
        kirocrew-mate-conductor with no notice about lost grants for it.
    """,
)
def test_crews_upgrade_keeps_my_bots(tester):
    """I update Kiro Crew with Bots already set up, and my Bots, agents and old Bot files all still
    work

    As a returning user with Bots that I built on the previous release, I want the update to keep
    every Bot working, tell me once about anything that changed, and still open Bot files from older
    versions, so that I do not have to rebuild my Bots.
    """
    tester.play("""
        Update the way the release offers (Settings → About, or kirocrew update in a terminal), and
        read every screen and message until the dashboard is back.
    """)
    tester.play("""
        Open the dashboard and read any notice about Bots. Close it, reload the browser, restart the
        gateway and open the dashboard again, and see whether the notice shows again.
    """)
    tester.play("""
        Open Scout's chat, look at which agent its direct chat runs on (the profile card shows it),
        and ask Scout "Run echo hi in a shell and save the output to notes.txt."
    """)
    tester.play("Compare the checksums of the files in ~/.kiro/agents with the ones written down.")
    tester.play("""
        Open the Bots list and the agent pickers (the new chat picker and the Bot editor's picker)
        and read every row that mentions kirocrew-conductor or an older binding.
    """)
    tester.play("""
        On Scout's profile press Export and look at the file it writes. Import that file again. Then
        import the old .crewjam file and then the old .crewmate file from Downloads.
    """)

    tester.check("""
        The update needs no reinstall, and the dashboard comes back by itself with Scout and its
        chat still there.
    """)
    tester.check("""
        One notice about Bots appears, once; it does not come back after the reload or the restart;
        it names any tool grants that were lost for a Bot.
    """)
    tester.check("""
        Scout's direct chat runs on kirocrew-mate-conductor, and Scout still runs the shell command
        and writes notes.txt, so it keeps execute_bash and fs_write.
    """)
    tester.check("""
        Every file in ~/.kiro/agents has the same checksum as before; the update did not touch the
        user's own agent files.
    """)
    tester.check("""
        The Bots list and the pickers show kirocrew-conductor and, for Bots still bound to an older
        agent, a message that explains what the binding means.
    """)
    tester.check("""
        Export writes a file named after the Bot and ending in .kirobot; importing it shows a
        confirm card and then adds the Bot to the Bots list; the .crewjam and the .crewmate files
        also import and appear in the list as Bots.
    """)

    tester.look_for("A Bot that falls back to the stock agent without saying so.")
    tester.look_for("A notice that comes back on every start.")
    tester.look_for("An import that creates a second Bot with the same name and no warning.")
