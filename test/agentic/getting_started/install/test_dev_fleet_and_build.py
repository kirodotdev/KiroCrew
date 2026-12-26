"""Story install-dev-fleet-and-build, for an AI tester. It has no gate, so it only reports. ../../README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic


@agentic.story(
    priority="P1",
    sign_in="builder_id",
    operator_steps=[
        "Approve the sign-in with the test identity, if the dashboard asks.",
        """
        For the editable-install step, keep a prepared branch of the clone that adds one new Python
        dependency, and for the push step keep one fork the test user can push to and one repository
        the test user cannot push to.
        """,
    ],
    known_issues="""
        #222 #1615 #1701 #5308 #5298 #6776 #6542 #436 #1352 #6541 #7141 #12463 #1822 #8413 #23213
        #22663
    """,
    also={"persona": "contributor"},
)
@agentic.machines("ubuntu-24.04-server", "macos-arm64", "ubuntu-24.04-min")
@agentic.budget(minutes=55)
@agentic.variant(
    "npm-skips-rolldown-binding",
    change="""
        On a fresh host with Node and Python, set `npm_config_optional=false` in the environment
        before running the clone's `install.sh`, so npm skips the optional native binding for the
        dashboard bundler, as the npm bug does. The dashboard build must recover (install the
        binding or retry without the flag), the install must succeed, and the dashboard must load in
        the browser.
    """,
    machines=["ubuntu-24.04-server"],
    known_issues="#14291",
)
@agentic.variant(
    "macos-nvm-node",
    change="""
        Node comes only from nvm (nothing in /usr/local/bin). In Dev Fleet press "Pull + Build",
        then "Restart", then bring up a pod, all started from a GUI-launched gateway whose PATH is
        short. Each must work with no patch to the host, and the live dashboard must have no 404 for
        its scripts afterwards.
    """,
    machines=["macos-arm64"],
    known_issues="#1391 #1434 #1509 #1586",
)
@agentic.variant(
    "no-service-manager",
    change="""
        Run inside a container with no systemd. Start the gateway by hand from the clone, then in
        Dev Fleet press "Make Live" for another worktree. The gateway must restart itself detached
        from the old process and come up live on the other checkout, with the page reconnecting.
    """,
    machines=["ubuntu-24.04-min"],
    known_issues="#2685",
)
def test_install_dev_fleet_and_build(tester):
    """Work on Kiro Crew from source with Dev Fleet, rebuilds and a push check

    As a contributor who runs Kiro Crew from a clone, I want Dev Fleet to provision worktrees,
    rebuild without breaking what runs, switch which checkout is live and warn me before a push
    fails, so that I can iterate on a change all day without repairing my own tools.
    """
    tester.play("""
        Clone the repository to `$HOME/kirocrew-src`, build it with the README's "Build from source"
        steps, start the gateway, and open the dashboard. While it runs, set the Dev Fleet
        repository with `kirocrew config set dev_fleet.repo_path $HOME/kirocrew-src` (replace
        `$HOME` with the real folder), and open Dev Fleet in the dashboard without restarting.
    """)
    tester.play("""
        In Dev Fleet press "Provision" twice quickly (a double click) for a new branch. Then, in
        that worktree, start `git rebase -i HEAD~2` and stop at the editor without finishing. From
        Dev Fleet try to remove that worktree.
    """)
    tester.play("""
        Bring a pod up and down from Dev Fleet. Install the service (`kirocrew service install`),
        choose another worktree and press "Make Live". Read what it says about when it takes effect
        and restart the service. Then choose "Re-point to the running checkout" before the restart
        on a second try.
    """)
    tester.play("""
        Turn the network off, press "Pull + Build" in Dev Fleet, and read the result. Then look at
        the live tree and its `node_modules`.
    """)
    tester.play("""
        Make a worktree for a branch whose pull request on your fork is closed, and add only new,
        untracked files in it. Open Dev Fleet's prune view, read the entries, remove that one, and
        reload the list.
    """)
    tester.play("""
        Install Kiro Crew with an editable install from the clone. Switch to the prepared branch
        that adds a dependency and start the gateway. While it prepares its environment press
        Ctrl+C, then start it again.
    """)
    tester.play("""
        In the clone, set an environment variable for another edition than the one you ask for (for
        example the community edition) and run `make wheel EDITION=enterprise`.
    """)
    tester.play("""
        In Dev Fleet make a change in a worktree and press Push. First with an expired or removed
        Git credential. Then for a repository the user cannot push to.
    """)

    tester.check("""
        Dev Fleet finds the repository straight after the config change, with no restart.
    """)
    tester.check("""
        The double click makes exactly one request and one worktree. The worktree in the middle of a
        rebase is not removed, and the dashboard says why in plain words.
    """)
    tester.check("""
        Pod up and down change the state the buttons show. "Make Live" says the switch happens on
        the next start of the service, the restart then runs the other checkout, and "Re-point to
        the running checkout" cancels a staged switch so the restart keeps the first checkout.
    """)
    tester.check("""
        A failed "Pull + Build" says it failed and why, and the old working tree and its
        `node_modules` are intact. The running dashboard still loads.
    """)
    tester.check("""
        Prune lists the closed-PR worktree with the reasons it can go (including that it holds only
        untracked files), removes it on request, and the removed worktree no longer appears after
        reload.
    """)
    tester.check("""
        The new dependency is installed by itself on the next start. After the interrupted rebuild
        the next start repairs the environment without manual cleanup.
    """)
    tester.check("""
        The mismatched edition request is refused before building anything, with a message naming
        both editions.
    """)
    tester.check("""
        A rejected credential shows a message that says the credential was refused and how to
        refresh it. A repository without write access shows a message that says to push to a fork
        and gives the next step.
    """)

    tester.look_for("""
        Whether Dev Fleet shows which checkout the live gateway is running at the moment.
    """)
    tester.look_for('How long "Pull + Build" takes on a cold cache.')
    tester.look_for("Whether any step leaves a dangling worktree entry in `git worktree list`.")
