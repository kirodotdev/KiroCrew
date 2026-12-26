"""Story connections-issues-and-pull-requests-across-hosts, for an AI tester. It has no gate, so it only reports. ../../README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic

from ...presets import linux_and_mac


@agentic.story(
    priority="P2",
    sign_in="idc",
    operator_steps=[
        """
        Provide disposable test accounts and sites for Jira Cloud, GitHub and GitLab, with tokens
        saved only on the test machine.
        """,
    ],
    known_issues="""
        #7543 #8377 #2019 #3311 #3864 #15816 #24647 #20553 #24973 #17525 #15941 #17570 #18233 #26135
        #8072
    """,
)
@linux_and_mac
@agentic.budget(minutes=50)
@agentic.variant(
    "bitbucket-server-hosts",
    change="""
        Put a Bitbucket Server host in `dashboard.bitbucket_server_hosts` and open a chat with a
        pull request from that host in a repo. The Changes panel must show the pull request link and
        the chat shows a chip for it. Then set the list to empty and reload: the pull request links
        and chips must disappear, because an empty list turns the feature off.
    """,
    known_issues="#20946",
)
@agentic.variant(
    "linux-changes-panel-no-hang",
    change="""
        On a Linux desktop with gh, glab and az all installed and signed in, open the Changes panel
        on a repo that has a pull request. The panel must load within a few seconds on each of them;
        no CLI may hang waiting on D-Bus (a secret service) and the panel must never freeze the
        page.
    """,
    machines=["ubuntu-24.04-desktop"],
    known_issues="#18667",
)
def test_connections_issues_and_pull_requests_across_hosts(tester):
    """I follow Jira issues, GitHub pull requests and GitLab merge requests from my chats and the
    Changes panel

    As a developer whose work lives in Jira, GitHub and GitLab, I want the links I paste in chat to
    turn into chips with real details, and the Changes and Git panels to follow every repo the chat
    touched, so that I can review and act without leaving Kiro Crew or copying links around.
    """
    tester.play("""
        Before the story, create a project folder at ~/projects/demo with two git repos inside it
        (one with a GitHub remote, one with a GitLab remote), each with an open pull or merge
        request. In Jira Cloud create one issue with a rich description (a table, a list, a code
        block) and three fix versions, one of them not yet released. Use the real backend.
    """)
    tester.play("""
        Configure Jira Cloud for the reader with `user` set instead of `email`. Open a chat and
        paste the Jira issue link. Remove the email value and try again, then remove all the
        credentials and try again, reading each message.
    """)
    tester.play("""
        Add the Jira site's host to `dashboard.jira_hosts` and reload. Paste the issue link in chat,
        read the chip, and open the side panel. Read the description's formatting and the fix
        versions.
    """)
    tester.play("""
        In a chat in the GitHub repo, ask "Auto-merge pull request <number>." for a pull request
        that is already mergeable. Read what the agent asks before it does anything.
    """)
    tester.play("""
        Paste a GitLab link of the shape https://gitlab.example.com/group/project/-/work_items/5 in
        chat, then open the Issue Radar graph tab for the GitLab repo. Then open a GitLab merge
        request in the Changes panel, reply to a thread, close and reopen it, add a comment, and
        open its checks.
    """)
    tester.play("""
        Start one chat in ~/projects/demo that edits both repos, then open the Git tab and read the
        list of repos.
    """)
    tester.play("""
        Restart the embedded gateway from the dashboard, wait for it to come back, and open a chat
        that has pull request and issue chips in it.
    """)
    tester.play("""
        Unlink one source link from the chat's session menu, then press rescan and read the links
        again.
    """)

    tester.check("""
        The Jira reader works with `user` in place of `email`, a missing email is named clearly, and
        with no credentials the message says the reader token is separate from the MCP sign-in.
    """)
    tester.check("""
        The Jira description keeps its formatting (table, list, code block), and the unreleased fix
        version is shown as a milestone rather than dropped.
    """)
    tester.check("""
        A link for a host in `dashboard.jira_hosts` renders a chip, and the side panel shows the
        issue's details and its linked issues.
    """)
    tester.check("""
        Asking the agent to auto-merge a mergeable pull request raises a confirmation request first,
        and nothing is merged until the user answers.
    """)
    tester.check("""
        The GitLab work_items link renders an issue chip, the Issue Radar graph tab works on the
        GitLab repo, replying, reopening and commenting on the merge request all work, and checks
        are collapsed by workflow run.
    """)
    tester.check("The Git tab lists every repo the chat touched, not only the first one.")
    tester.check("""
        After the gateway restart the pull request and issue chips load again without reopening the
        chat.
    """)
    tester.check("The link that was unlinked stays unlinked after rescan.")

    tester.look_for("Seconds from pasting a link to the chip showing details.")
    tester.look_for("""
        Whether the chip says which host and account it used when the host is a self-hosted one.
    """)
    tester.look_for("""
        Whether the Git tab and the Changes panel agree on which repos the chat touched.
    """)
