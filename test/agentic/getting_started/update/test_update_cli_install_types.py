"""Story install-update-cli-install-types, for an AI tester. It has no gate, so it only reports. ../../README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic


@agentic.story(
    priority="P0",
    sign_in="builder_id",
    operator_steps=[
        "Approve the sign-in with the test identity, if the updated build asks for one.",
        """
        Each update needs a machine that is one version behind, so have two more clean machines of
        the same kind ready, for steps 5 and 7. For the git variants, keep the test clone at a
        revision a few commits behind the branch it follows.
        """,
    ],
    known_issues="#6155 #16202 #18200 #3158 #10047 #12428 #23760 #21873 #25584",
    also={"persona": "returning-user"},
)
@agentic.machines("ubuntu-24.04-server")
@agentic.budget(minutes=50)
@agentic.variant(
    "system-python-opt-out",
    change="""
        Install the previous stable with `sh cli.sh --system-python --version <previous>` (Ubuntu
        24.04's own Python 3.12 qualifies), then run `kirocrew update`. The opt-out must stick:
        after the update the install still uses the system Python, the install's record still says
        `system-pinned`, and no managed Python appears in `~/.kiro/crew-python`. On another clean
        machine a default install must use the managed Python.
    """,
    known_issues="#8130 #4646",
)
@agentic.variant(
    "git-diverged-local-commit",
    change="""
        Kiro Crew runs from a clone built with the README's "Build from source" steps, a few commits
        behind main, and the user has made one local commit. Run `kirocrew update` in a terminal and
        press "Check for updates" in Settings → About. The command must refuse because the checkout
        has diverged, never wait for a keypress, and say how to keep the local commit. About must
        offer no update button, and must show how many commits it is ahead and behind with a hint to
        rebase. `git log` must still contain the local commit.
    """,
    known_issues="#5158 #5637 #5119",
)
@agentic.variant(
    "git-terminal-update-while-running",
    change="""
        Kiro Crew runs from a clean clone a few commits behind main and the gateway is running. Open
        Settings → About and note the "Update available" badge. Run `kirocrew update` in a terminal.
        The command must print the restart hint, and after it ends the badge in About must clear
        without the user reloading anything.
    """,
    known_issues="#15067 #25570",
)
@agentic.variant(
    "git-needs-newer-python",
    change="""
        The operator points the clone at a branch whose Python requirement is higher than this
        host's Python. Run `kirocrew update`. It must stop before it changes the checkout, and say
        which Python the new revision needs and what is installed here. Then press the update button
        in About and restart Kiro Crew. It must come back on the old version, and About must say
        that the update did not install and why, and not sit on "Updating…". The working tree must
        still be at the old revision.
    """,
    known_issues="#10036",
)
@agentic.variant(
    "git-frontend-build-fails",
    change="""
        Kiro Crew runs from a clean clone a few commits behind main. Make the dashboard build fail
        (set the npm registry to an address that refuses connections with `npm config set registry
        http://127.0.0.1:9`) and run `kirocrew update`. The command must stop before it restarts the
        gateway, say the dashboard could not be built, exit non-zero, and the running gateway must
        still answer with the old version. Reset the registry and update again to finish.
    """,
    known_issues="#28697",
)
def test_install_update_cli_install_types(tester):
    """Update a terminal install with kirocrew update, and what happens to memory, restart and git
    checkouts

    As someone who installed Kiro Crew in a terminal, I want `kirocrew update` and the dashboard's
    Update button to swap in the new version safely, back up my memory first, and refuse cleanly
    when the update cannot work, so that an update never leaves me with a broken or half-updated
    gateway.
    """
    tester.play("""
        Install the previous stable with the one-line install pinned to that version (`--version
        <previous>`). If the installer prints a NOTE that agents cannot run here yet, use the command
        that the NOTE names: it starts Kiro Crew as a service. Else start the gateway. Sign in, send
        "Remember that my favourite colour is teal.", and check that `~/.kiro/crew/memory.db`
        exists.
    """)
    tester.play("""
        Open a second terminal and run `ls ~/.kiro` while in the first one you run `kirocrew
        update`. Read everything it prints, and note any folder named `crew-venv-<version>`.
    """)
    tester.play("""
        Run `kirocrew restart`, open the dashboard, and look at Settings → About and at the top of
        the dashboard for any "update available" notice.
    """)
    tester.play("""
        Run `kirocrew update` again straight away. Then watch `kirocrew status` and the gateway's
        process id (`pgrep -f "kirocrew gateway"`) for two minutes.
    """)
    tester.play("""
        Set up a second clean machine as in step 1 (the previous stable, signed in, with the message
        about teal sent). In Settings → About see that "Update overnight" is off. Open the About
        page in two browser tabs. In both tabs, press "Check for updates" within one second of each
        other, or reload both together when they offer the update already.
    """)
    tester.play("""
        On that machine press the update button in one of the tabs, wait until the page offers a
        restart, and press that. Without touching the terminal, wait for the dashboard to come back.
        Then list `~/.kiro/crew/backups` for a memory backup file, and ask "What is my favourite
        colour?".
    """)
    tester.play("""
        Set up a third clean machine as in step 1. Make the memory file there unreadable for the
        user (`chmod 000 ~/.kiro/crew/memory.db`) and run `kirocrew update`. Put the permissions
        back (`chmod 600`) afterwards.
    """)

    tester.check("The previous stable runs, remembers teal, and has a memory file.")
    tester.check("""
        `kirocrew update` builds the new version in a separate `crew-venv-<version>` folder next to
        the old one and then swaps to it in one step. It shows no "Errno 9" or "Bad file
        descriptor", and it ends by saying "Restart the gateway to switch to it: kirocrew restart".
        The running gateway keeps serving until restarted.
    """)
    tester.check("""
        After the restart Settings → About shows the new version, and neither About nor the
        dashboard still says an update is available.
    """)
    tester.check("""
        The second `kirocrew update` says it is already on the newest version, does not restart the
        gateway, and the gateway's process id does not change during the two minutes (no restart
        loop).
    """)
    tester.check("""
        Two checks at the same moment show one verdict: both tabs offer the same version, each with
        one update button, and neither shows an error or another answer.
    """)
    tester.check("""
        The old version keeps serving until the restart is pressed. After it the new version runs
        without any command in a terminal, a memory backup that the update made sits in the data
        home, and the answer to "What is my favourite colour?" is teal.
    """)
    tester.check("""
        With the memory file unreadable the update stops before it changes the install, says that
        the memory snapshot failed and how many stores were not copied, points at the log and at
        `kirocrew memory backups`, exits non-zero, and the old version keeps running and is still
        current when the permissions are restored.
    """)

    tester.look_for("Whether the update prints how large the download is and how long it took.")
    tester.look_for("""
        Whether the dashboard says it is restarting while the gateway restarts itself.
    """)
    tester.look_for("Disk used by the old `crew-venv-*` folder after the update.")
