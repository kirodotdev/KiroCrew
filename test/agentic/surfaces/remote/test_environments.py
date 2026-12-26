"""Story other-remote-environments, for an AI tester. It has no gate, so it only reports. ../../README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic

from ...presets import linux


@agentic.story(
    priority="P2",
    sign_in="idc",
    operator_steps=[
        """
        Provide one existing remote crew (call it A) on a disposable SSH box such as
        `remote.example.com`, already added as a remote instance but signed out. Its auth log or
        `ss` output on the dashboard machine must be readable so the tester can show whether a
        connection was attempted.
        """,
        """
        Provide a second remote crew (B) that the tester launches from the dashboard on a disposable
        cloud account. Never use a production account or workspace.
        """,
        """
        Provide a test account with access to Kiro Cloud Sessions and a disposable test repository
        checked out in the workspace it creates.
        """,
        "Approve any sign-in or device-code step that only a person can do.",
    ],
    known_issues="#20668 #21218 #25347 #21995 #27480 #25367",
)
@linux
@agentic.budget(minutes=45)
@agentic.variant(
    "coder-session-environment",
    change="""
        The operator provides a disposable Coder workspace and adds it as a session environment.
        Choose it in the picker at step 5, then run a tool, list the tools offered, and (with the
        chat in allow mode) ask the agent to read `~/notes.txt` and `$HOME/notes.txt`. The workspace
        must run the tools on Coder, tools that only work on the local machine must be hidden, and
        the `~` and `$VAR` remote paths must be refused with a plain explanation.
    """,
    known_issues="#19833 #23498",
)
@agentic.variant(
    "sprites-boxd-git-push",
    change="""
        The operator provides a disposable Sprites or boxd remote workspace with a clone of the
        disposable test repository and no sandbox credentials. Choose it at step 5, ask the agent to
        commit a one-line change and `git push` it to a new feature branch, then ask it to push to
        the repository's protected branch. The first push must work without sandbox credentials, and
        the protected-branch push must be refused with the reason.
    """,
    known_issues="#21256 #21257",
)
def test_other_remote_environments(tester):
    """Remote environments: a bad remote config, two remote crews at once, and chats bound to a
    cloud workspace

    As someone who runs my agent in remote workspaces, I want a wrong remote setting to fail
    clearly, my remote crews to sign in without tripping each other, and a chat bound to a remote
    environment to run, show and end its work there, so that I always know where my agent is
    working.
    """
    tester.play("""
        Open the remote instances list in Settings. Add an entry for `remote.example.com` whose
        `connection_method` is set to the made-up value `carrier-pigeon`, save it, and press
        Connect. While you do, watch for a new `ssh` process on the dashboard machine and for a
        connection in the box's auth log.
    """)
    tester.play("""
        Delete that entry. Check the dashboard still lists remote crew A and nothing is left
        half-saved.
    """)
    tester.play("""
        Start launching remote crew B from the dashboard. While its launch progress is still
        showing, open remote crew A's card and sign in to it (the operator approves the device
        code). Write down any error text.
    """)
    tester.play("""
        Wait for the launch of B to finish, then sign in to B as well and open both crews from the
        list.
    """)
    tester.play("""
        Start a new chat, open its session environment picker, and choose Kiro Cloud Sessions. Send
        "Run `pwd`, `hostname` and `uname -a`, and tell me what each says."
    """)
    tester.play("""
        In the same chat, try to change the environment chip after the first message. Then open the
        Git panel and read the repository status. Look for a health card for the environment.
    """)
    tester.play("""
        Open a terminal in the remote workspace, run `echo $$; sleep 600`, and close the dashboard
        tab. Reopen the dashboard after 2 minutes and return to the terminal. Then press Ctrl+C and
        type `exit` to end the shell.
    """)

    tester.check("""
        The unknown `connection_method` is reported as an error that names the value and the
        settings it came from, and no SSH connection is attempted: no new `ssh` process and no
        connection in the box's auth log.
    """)
    tester.check("""
        Signing in to remote crew A while B is launching succeeds and neither operation returns a
        409 or any conflict error. B's launch is not interrupted.
    """)
    tester.check("""
        The commands in the Kiro Cloud Sessions chat run in that workspace: `hostname` and `pwd`
        differ from the dashboard machine, and the chat says where each tool ran.
    """)
    tester.check("""
        The environment chip is locked once the chat started and names the bound environment. The
        Git panel shows the status of the remote repository (branch and changed files), not the
        local one, and a health card for the environment is shown.
    """)
    tester.check("""
        The terminal in the remote workspace survives closing the tab and still shows the earlier
        output on return. When the shell ends, the terminal says it ended instead of freezing. A
        detached shell stays available for up to 12 hours.
    """)

    tester.look_for("""
        Whether the error for the unknown `connection_method` appears before any network activity,
        and whether it suggests valid values.
    """)
    tester.look_for("""
        The seconds between pressing Launch for B and A's sign-in finishing, and whether A's sign-in
        waits on B.
    """)
    tester.look_for("""
        Whether a shell the operator leaves detached overnight is still there at about 11 hours and
        announces its end after 12 hours.
    """)
