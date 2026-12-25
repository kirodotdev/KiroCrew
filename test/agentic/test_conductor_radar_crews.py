"""Story conductor-radar-crews, for an AI tester. It has no gate, so it only reports. README.md says how to read it.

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
        Before the story, give the user a test GitHub repository with 3 open issues labelled crew-ok
        (one easy, one that needs a person's decision, one that cannot be done) and a test GitLab
        project with 2 open issues, one linked to another by a GitLab link. Sign in gh and
        glab-style access with test tokens that may comment and label. Connect both in Issue Radar.
        """,
        """
        Before the story, install Kiro Crew fresh and sign in. Give the user a test GitHub
        repository with more than 30 open issues waiting on something (so the Graph Frontier has
        over 30 rows) and a very large pull request list (over 200 pull requests).
        """,
        "Have a second dashboard tab and a browser window that can be set to 390 pixels wide.",
    ],
    known_issues="""
        #1983 #2300 #3840 #3984 #5617 #6220 #7127 #8856 #10779 #10783 #19820 #21541 #22491
    """,
    also={"persona": "contributor"},
)
@linux
@agentic.budget(minutes=80)
def test_conductor_radar_crews(tester):
    """An Issue Radar crew claims issues, stops when paused, and can be retired; issue Radar looks
    right on a phone, on first run, with a cold cache and with two tabs

    As a maintainer, I want an Issue Radar crew to take issues from a label, work them or hand them
    back, listen to humans, and stop when I say so, so that routine issues are handled while I do
    other things. As a maintainer who opens Issue Radar on all kinds of screens and states, I want
    it to lay out, load and remember settings correctly, so that I never meet a blank pane or a lost
    filter.
    """
    tester.play("""
        In Issue Radar open the crews page and create a crew for the GitHub repository with the
        label scope crew-ok. Let it wake up. Open each of the three issues on GitHub as the crew
        works.
    """)
    tester.play("""
        When the crew skips the issue that needs a person (it applies the needs-human label), sign
        in as yourself (not the crew's identity) on GitHub and remove the needs-human label from
        that issue.
    """)
    tester.play("""
        Pause (disable) the crew on its page. Add a new issue with the label crew-ok and wait two
        wake intervals.
    """)
    tester.play("""
        Create a second crew for the GitLab project and let it sweep. Open the GitLab issue that
        links to another issue.
    """)
    tester.play("""
        Open the crew page of the second crew and press Retire crew. Confirm. Look at the roster,
        the crew's record and the log. Then make the retire fail (the operator takes the gateway
        offline for a moment) and press it again.
    """)
    tester.play("""
        Open Issue Radar on the fresh install, before connecting anything. Look at the pipeline view
        and click each link in it.
    """)
    tester.play("""
        Connect the test repository. Open the Graph view, then Frontier. Click the "+N more" link.
        Then type an issue number from the bottom of the list into the Frontier search and press
        Enter.
    """)
    tester.play("""
        Make the pull request pane start from a cold cache (the operator clears the Issue Radar
        cache). Open the pull request pane and watch the first page.
    """)
    tester.play("""
        In the terminal, edit the Issue Radar cache file by hand so its content is []. Reload Issue
        Radar.
    """)
    tester.play("""
        Open Issue Radar in two dashboard tabs. In tab one set the label filter to "bug". In tab two
        set the state filter to "closed". Reload both tabs.
    """)
    tester.play("""
        Make the browser window 390 pixels wide and open Issue Radar. Open an issue, go back, scroll
        the list.
    """)

    tester.check("""
        The crew claims an issue and posts a claim comment on it, then either works it (a branch or
        pull request) or hands it back with a comment and a label that says why.
    """)
    tester.check("""
        When a person who is not the crew's own identity removes the needs-human label, the crew is
        woken with a line like "#N human-answered by @actor" and that issue number is no longer in
        the crew's skip list.
    """)
    tester.check("""
        While the crew is paused, the new issue is not claimed and the crew has no auto-approve turn
        on the next wake.
    """)
    tester.check("""
        The GitLab sweep reads the issue links, the crew claims and works GitLab issues like GitHub
        ones, and the crew fabric lists those GitLab issues.
    """)
    tester.check("""
        Retire crew removes the crew from the roster but keeps its record, log and name. When the
        retire fails the page shows an error notice that says why; the crew is still in the roster.
    """)
    tester.check("""
        The pipeline view shows a first-run empty state (it says what to do first, not a blank
        page), and each link opens the right session or page.
    """)
    tester.check("""
        "+N more" expands the list to all rows and the link turns into "Show fewer". Entering an
        issue number and pressing Enter jumps to that row and highlights it; the other rows stay in
        the list (it does not filter them out).
    """)
    tester.check("""
        The first page of pull requests appears at once and the rest fills in as it loads, instead
        of a blank pane until everything is ready.
    """)
    tester.check("""
        A cache that is [] is treated as empty: Issue Radar reloads its data, with no crash and no
        blank error page.
    """)
    tester.check("""
        Both filters are kept after the reload: tab one still has the bug label filter and tab two
        still has the closed state filter; neither tab overwrote the other.
    """)
    tester.check("""
        At 390 pixels only one pane is shown at a time, the repository rail turns into a bar at the
        top, and the page title scrolls away with the list.
    """)

    tester.look_for("""
        Whether the claim comment says which crew claimed the issue and how to stop it.
    """)
    tester.look_for("Whether the crew page shows the skip list and why each number is on it.")
    tester.look_for("""
        Whether the empty state names a first step that works without a connected repository.
    """)
    tester.look_for("How many seconds the first page takes with a cold cache on the large list.")
