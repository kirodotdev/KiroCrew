"""Story crews-teams-stars-and-dock, for an AI tester. It has no gate, so it only reports. README.md says how to read it.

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
        Before the story, make sure the install has at least four Bots (create "Scout", "Writer",
        "Tester" and "Planner" if it has fewer) and that its dashboard can be opened in a browser
        window that can be resized to 390 px wide.
        """,
    ],
    known_issues="""
        #12810 #12935 #17835 #8839 #10807 #14904 #15871 #13393 #25439 #13754 #19086 #19503 #19629
        #28812 #30958
    """,
)
@linux
@agentic.budget(minutes=45)
def test_crews_teams_stars_and_dock(tester):
    """I sort my Bots into teams, star my favourites and reach them from the dock and my phone

    As someone with a growing list of Bots, I want to group them into teams, star the ones I use
    most and reach them quickly from the dock, the command bar and a narrow screen, so that the
    right Bot is one or two taps away.
    """
    tester.play("""
        Open the Bots page and create two teams, "Alpha" and "Beta". Add "Scout" to Alpha, then add
        the same Bot to Beta. Then delete "Scout" and look at both teams.
    """)
    tester.play("""
        Create a third team, "Delta", and put "Writer" in it. Read how the roster is laid out, click
        Delta's header, then fold the roster to its narrow form and look for a way to make a new
        team.
    """)
    tester.play("""
        Star "Writer" and "Tester", use the Starred filter in the roster, then restart the gateway
        and look at the roster and the filter again.
    """)
    tester.play("""
        Ask "Writer" for a long job ("Count from 1 to 200 with a one-second sleep between numbers"),
        and while it runs press Stop on that run. Look at the roster row for "Writer".
    """)
    tester.play("""
        Star "Planner" and a fourth Bot so that four Bots are starred. Look at the Bots group in the
        left dock, press its "more" entry, and drag one dock row above another. Reload the page.
    """)
    tester.play("""
        Open a Bot's chat with the roster folded, use the roster switcher in the chat header to pick
        another Bot, and star that Bot from the switcher.
    """)
    tester.play("""
        Press the command bar's shortcut, type "Search Bots" and press Enter, then create a new Bot
        named "Fresh" from there.
    """)
    tester.play("""
        Open the Bots page in a wide window. Hide the side panel, open it again, and then, on a
        laptop trackpad (or touch screen), drag with two fingers across the page and lift off.
    """)
    tester.play("""
        Resize the window to 390 px wide. Swipe right, then swipe left; open a Bot, press the
        browser Back, and if an update pill shows, press it.
    """)

    tester.check("""
        A Bot added to a second team moves there and is listed only in that team; deleting a Bot
        removes it from the team it was in, and neither team keeps a ghost row.
    """)
    tester.check("""
        The roster is grouped by team, with a "No team" group for the rest. A team's header opens
        the team view, and the folded roster has no "New team" door.
    """)
    tester.check("""
        Starring a Bot and using the Starred filter shows only the starred ones, and the star is
        still there after the gateway restarts.
    """)
    tester.check("""
        A run that was stopped shows a "Stopped" chip on the Bot's roster row.
    """)
    tester.check("""
        With four Bots starred, the left dock's Bots group shows the first three and an "N more"
        entry (here "1 more"); dragging a dock row reorders it, and the order survives a reload.
    """)
    tester.check("""
        Starring a Bot from the folded roster switcher in the chat header sets the star, the same as
        starring it from the full roster.
    """)
    tester.check("""
        "Search Bots" then Enter opens that Bot's direct chat, and a newly created Bot appears in
        the roster at once, without reloading the page.
    """)
    tester.check("""
        The side panel hides and reopens; a two-finger drag moves the view and lets go when the
        fingers lift (it does not stay stuck to the pointer); and opening the Bots page does not
        create any member log folders on its own.
    """)
    tester.check("""
        At 390 px, a swipe right opens the drawer and a swipe left opens the side panel; Back does
        not reopen the previously viewed Bot; there is a single top bar; and the update pill asks
        before it leaves the page.
    """)

    tester.look_for("""
        Whether the dock's "N more" entry and the roster's Starred filter disagree on which Bots are
        starred.
    """)
    tester.look_for("""
        Whether Stop on one Bot's run leaves a "Stopped" chip on a different Bot's row.
    """)
