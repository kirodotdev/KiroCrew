"""Story conductor-radar-connect-repos, for an AI tester. It has no gate, so it only reports. README.md says how to read it.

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
        Before the story, give the user: a test GitHub repository with 5 open issues and a test
        token that may triage (add labels, assign); a second test user whose token may only read; a
        test GitLab project, inside a group nested four levels deep with a long name, with 5 open
        issues; and the gh command line signed in on the machine.
        """,
    ],
    known_issues="#314 #472 #533 #650 #643 #726 #1066 #4522 #3079 #4516 #1320 #7058",
    also={"persona": "contributor"},
)
@linux
@agentic.budget(minutes=50)
@agentic.variant(
    "azure-devops",
    change="""
        With a second account set up (an Azure DevOps organisation and the `az` command line signed
        in on the machine; the operator installs `az` as an extra install), add an Azure DevOps
        repository in Issue Radar. The work items must be listed and the Graph tab must load,
        showing the last data at once while it refreshes (stale-while-revalidate).
    """,
    known_issues="#4153 #5213 #5624",
)
@agentic.variant(
    "homebrew-gh",
    change="""
        On a Mac where gh is installed only through Homebrew (the app was started from the Dock, so
        PATH is minimal), open Issue Radar and connect the GitHub repository. It must find gh and
        work, with no "gh not found" message.
    """,
    machines=["macos-arm64"],
    known_issues="#630",
)
@agentic.variant(
    "self-hosted-gitlab",
    change="""
        Connect a project on a self-hosted GitLab (the operator provides one) and do a write action:
        add a label to an issue. The write must be accepted and no error with the number 415 or
        "unsupported media type" may appear.
    """,
    known_issues="#9739",
)
@agentic.variant(
    "gitlab-throttled",
    change="""
        Make GitLab answer with 429 Too Many Requests for the first few calls (for example with a
        throttling proxy in front of the GitLab host), then open the GitLab project. The list must
        load after a retry within 7 seconds, or the error must name the rate limit; never a blank
        page.
    """,
    known_issues="#22605",
)
def test_conductor_radar_connect_repos(tester):
    """I connect GitHub and GitLab repositories to Issue Radar and they behave

    As a maintainer who tracks issues in Issue Radar, I want to connect GitHub and GitLab
    repositories, switch between them, label and assign issues, and get clear errors, so that one
    place shows all my projects.
    """
    tester.play("""
        Open the Issue Radar app. Use the connect modal to add the GitHub test repository. Open the
        Tagging view, select three issues and apply one batch label. Look at the repository's issues
        on GitHub.
    """)
    tester.play("""
        Sign in the dashboard's Issue Radar as the read-only test user (the operator swaps the
        token) and open Tagging on the same repository. Look at the buttons.
    """)
    tester.play("""
        Connect the GitLab project. Open the repository switcher and read the row for the long
        GitLab group path next to the GitHub one.
    """)
    tester.play("""
        In the issue list find an issue whose text contains #123 and another whose text contains
        (#123). Click each reference. Then open one issue and press Investigate.
    """)
    tester.play("""
        Open the detail pane of a GitHub issue and change its assignees. Do the same for a GitLab
        issue. Look at both issues on their sites.
    """)
    tester.play("""
        Switch from the GitLab project to the GitHub repository and back to the GitLab project,
        reloading the page once in between.
    """)
    tester.play("""
        Try to connect a GitLab project as Owner/Repo and then as owner/repo (the same project, a
        different case).
    """)
    tester.play("""
        On a page opened through plain http:// (use the machine's LAN address), press the copy-link
        button on an issue.
    """)

    tester.check("""
        The repository is connected from the modal, the Tagging view applies the batch label, and
        the three issues carry the label on GitHub.
    """)
    tester.check("""
        For a user without triage permission the write buttons in Tagging (apply label, and so on)
        are not shown at all; the user can still read.
    """)
    tester.check("""
        The switcher row shows the repository name first, so two long group paths can be told apart
        without opening them.
    """)
    tester.check("""
        Clicking #123 and (#123) both open the issue sheet. Investigate starts and the verdict
        appears on the issue's card.
    """)
    tester.check("""
        The new assignees are shown in the pane and on the forge, for both GitHub and GitLab.
    """)
    tester.check("""
        After switching away and back, and after the reload, the GitLab project is still shown as
        GitLab (not turned into a GitHub repository).
    """)
    tester.check("""
        The second spelling is rejected, following GitLab's own rules for letter case in paths, and
        the message says why; no duplicate repository is added.
    """)
    tester.check("""
        The link is copied, or the user sees a visible failure message that says why it was not
        copied; the button never does nothing.
    """)

    tester.look_for("""
        Whether the connect modal says which token or login it uses for each provider.
    """)
    tester.look_for("Whether Tagging says why a button is missing for a read-only user.")
