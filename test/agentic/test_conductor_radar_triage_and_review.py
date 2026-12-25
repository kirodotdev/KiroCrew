"""Story conductor-radar-triage-and-review, for an AI tester. It has no gate, so it only reports. README.md says how to read it.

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
        Before the story, give the user a test GitHub repository cloned to ~/projects/radar-demo,
        with: 3 open issues; 4 pull requests (two ready to merge with green checks, one already
        merged, one that fails its checks); a workflow that can be made to fail on push. Sign in the
        gh command line with a test token that is the repository owner's.
        """,
        """
        Prepare a second token that belongs to a user who is not the owner, and a model with a
        1M-token context available in the model picker.
        """,
        """
        Connect the repository in Issue Radar, and set its per-repository workspace path to
        ~/projects/radar-demo.
        """,
    ],
    known_issues="#6260 #6990 #1111 #1291 #1402 #16116 #19289 #4318 #4353 #4319 #165 #862 #10085",
    also={"persona": "contributor"},
)
@linux
@agentic.budget(minutes=60)
@agentic.variant(
    "windows-gh-trust",
    change="""
        On Windows (with Git for Windows installed and gh signed in), open Issue Radar and then Code
        Review Sage for the first time. The gh trust check must pass for both with no extra prompt
        that blocks the page, and both apps must start and list the repository's issues and pull
        requests.
    """,
    machines=["windows-11"],
    known_issues="#4613",
)
def test_conductor_radar_triage_and_review(tester):
    """I investigate issues, merge ready pull requests, get CI alerts and review a pull request

    As a maintainer, I want Issue Radar to investigate an issue in the right folder and language,
    merge ready pull requests in bulk, tell me when CI fails, and let Code Review Sage review a pull
    request, so that triage takes minutes.
    """
    tester.play("""
        In Issue Radar open an issue and press Investigate. Read the first words of the chat that
        opens and find the folder the chat runs in (ask it to run pwd).
    """)
    tester.play("""
        Let the investigation conclude with a verdict. Close its chat, then press Resume on the
        issue's card. Next press Start over and let it run again.
    """)
    tester.play("""
        Switch the dashboard language to Japanese (Settings, Language). Open an issue, press
        Summarize, then press Investigate. Look at the new session in the sidebar the moment it
        appears.
    """)
    tester.play("""
        Open the pull request list. Select four pull requests: two ready to merge, the one that is
        already merged, and one more ready one. Press bulk auto-merge.
    """)
    tester.play("""
        From a terminal, send a POST to the Issue Radar /tagging address of the running dashboard,
        once with the owner's token and once with the non-owner's token (and once with an app
        token).
    """)
    tester.play("""
        Open the repository's CI settings in Issue Radar and turn on CI alerts. Push a change to a
        pull request that makes its workflow fail. Wait for the workflow to finish.
    """)
    tester.play("""
        Open Code Review Sage. In its settings choose the 1M model and save, reload the page and
        read the setting. Ask it to review one open pull request, and look at the repository on
        GitHub before you publish anything.
    """)

    tester.check("""
        The investigation chat runs inside ~/projects/radar-demo (pwd shows it), not in the
        dashboard's own folder.
    """)
    tester.check("""
        Resume re-opens the finished investigation with its verdict kept. Start over begins a new
        run and shows only new findings, not the old ones.
    """)
    tester.check("""
        The summary and the investigation are written in Japanese, and the new session has a title
        in the sidebar at once (not "New chat" for minutes).
    """)
    tester.check("""
        The two ready pull requests are merged, the already merged one is skipped, and the bulk
        action shows no failure message for it.
    """)
    tester.check("""
        The owner's request is accepted. The non-owner's and the app token's requests are refused
        with 403 and the code owner_only.
    """)
    tester.check("""
        A notification about the failing pull request is raised, and the CI runs tab lists that run
        with the failure.
    """)
    tester.check("""
        The 1M model choice is saved and still shown after reload. The review is made in one pass,
        is kept as a PENDING draft review on GitHub (not published), and can be read in the app
        before it is published.
    """)

    tester.look_for("""
        Whether the verdict on the card says which findings are new after Start over.
    """)
    tester.look_for("Whether bulk auto-merge lists what it did for each pull request.")
    tester.look_for("Whether the CI alert says which pull request and which job failed.")
