"""Story install-pods-isolated-gateways, for an AI tester. It has no gate, so it only reports. ../../README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic


@agentic.story(
    priority="P2",
    sign_in="builder_id",
    operator_steps=["Approve the sign-in with the test identity, if a pod asks for one."],
    known_issues="""
        #7050 #8127 #8222 #8218 #3172 #2564 #12456 #14318 #14821 #26452 #10495 #23408 #24652
    """,
    also={"persona": "contributor"},
)
@agentic.machines("ubuntu-24.04-server")
@agentic.budget(minutes=55)
@agentic.variant(
    "windows-task-scheduler",
    change="""
        On Windows run `kirocrew pod up kc-pod-1 --provision > $HOME/pod.txt` in PowerShell from
        inside the clone. Read that file without its token (`Get-Content $HOME/pod.txt |
        Select-String -NotMatch token`), open the pod with the link in the file, and then run
        `kirocrew pod down kc-pod-1`. The pod must start through Task Scheduler and show in
        `kirocrew pod ls`, and `pod down` must stop it and delete its data folder even when a file
        is briefly held open (it retries instead of failing with a sharing violation). Look in Task
        Scheduler afterwards: no task is left. Leave out the steps for `pod api`, `pod restart`,
        systemd, linger and limits, which a pod on Windows does not have.
    """,
    machines=["windows-11"],
    known_issues="#9585 #10442 #16124",
)
def test_install_pods_isolated_gateways(tester):
    """Try a branch in a pod, an isolated gateway with its own port and data

    As a contributor who wants to run a branch of Kiro Crew without touching my real crew, I want
    `kirocrew pod` to start, list, restart, clean up and stop isolated gateways with their own port
    and data home, so that I can test a change safely and leave nothing behind.
    """
    tester.play("""
        Have a normal Kiro Crew running with its data home (`kirocrew status` shows its port). Clone
        the repository, build it with the README's "Build from source" steps, and make two worktrees
        (`git worktree add ../kc-pod-1` and `../kc-pod-2`). Note the live gateway's port and a chat
        you can recognise in it. Run the `kirocrew pod` commands below from inside the clone: a pod
        has the name of its worktree's folder.
    """)
    tester.play("""
        Make a file that only you can read (`install -m 600 /dev/null ~/pod.txt`). Run `kirocrew pod
        up kc-pod-1 --provision > ~/pod.txt` (the first start of a pod builds its worktree) and read
        it with `sed 's/token.*/token (hidden)/' ~/pod.txt`. Send what each later `kirocrew pod up`
        prints to that file too. To open the pod, open the link from that file in the browser, and
        never put the token or the link into a command or a report. Read the port and the data home
        in `kirocrew pod status kc-pod-1 --json`. Stop that pod (`kirocrew pod down kc-pod-1`),
        start another program on the port it had (`python3 -m http.server <that port> --bind
        127.0.0.1`), and start the pod again. Open the live gateway afterwards.
    """)
    tester.play("""
        Run `kirocrew pod scenarios` and read each description. Then run one read-only call through
        `kirocrew pod api` (take the form from `kirocrew pod api --help`) against the running pod.
    """)
    tester.play("""
        Start `kc-pod-2` the same way (`--provision` again), then run `kirocrew pod ls`. Delete the
        `kc-pod-2` worktree folder from disk while its pod is still running (`rm -rf ../kc-pod-2`),
        and stop the pod's unit without `pod down` (`systemctl --user stop kirocrew-pod@kc-pod-2`).
        Run `kirocrew pod ls` again and read the age it shows for the orphan. Run `kirocrew pod
        prune`, `kirocrew pod prune --all --dry-run`, and then `kirocrew pod down kc-pod-2`. Check
        `ls ~/.kirocrew-pods` and `systemctl --user list-units 'kirocrew*'` for left-overs.
    """)
    tester.play("""
        Bring the pod down. Run `kirocrew pod up kc-pod-1 > ~/pod.txt && kirocrew pod api kc-pod-1
        GET sessions`, so that the call comes in the same second. Then bring the pod down, turn on
        the Dev Fleet app in Apps of the live gateway (set it up for this clone if it asks), and in
        a new chat there ask the agent "Bring up a pod for kc-pod-1 with your pod tool" and read the
        answer.
    """)
    tester.play("""
        Bring the pod down. Start the host's CPUs working (`yes > /dev/null &` per core), run
        `kirocrew pod up kc-pod-1 --wait-secs 10 > ~/pod.txt`, and read what it says when the time
        is over. Run it again without that flag. Stop the `yes` processes.
    """)
    tester.play("""
        Start the pod again. Then, as on a headless server, run `loginctl disable-linger $USER`, log
        out of every SSH session, wait a minute, log back in, and run `kirocrew pod ls`, `kirocrew
        doctor` and `kirocrew pod down kc-pod-1`. Read what each says. Turn linger on again
        (`loginctl enable-linger $USER`).
    """)
    tester.play("""
        Install the GitLab CLI as a user (`mise use -g glab` or a download into `~/.local/bin`),
        start a pod, and in the pod's chat ask "Run glab --version and tell me what it prints."
    """)
    tester.play("""
        Run `kirocrew pod up kc-pod-1` with a memory limit and a CPU limit (the flags `kirocrew pod
        up --help` names), make a chat in the pod, then run `kirocrew pod restart kc-pod-1`. Check
        the limits the system reports for the pod (`systemctl --user show` on its unit) and open the
        pod again.
    """)

    tester.check("The live gateway is running with a chat to find again, and two worktrees exist.")
    tester.check("""
        The pod has its own port and its own data home (not the live one). The live gateway and its
        data are untouched by `pod up` and `pod down`. If the port derived for the pod is busy the
        pod picks a free port and says so.
    """)
    tester.check("""
        `pod scenarios` shows a readable description for each scenario, never cut inside a word
        (`--json` has them in full), and the `pod api` call returns a real answer from the pod.
    """)
    tester.check("""
        `pod ls` shows how old each orphaned pod is. `pod prune` keeps an orphan younger than three
        days and says so, and `pod prune --all --dry-run` lists it as one that it would reclaim.
        `pod down` removes it although the worktree folder does not exist, and no folder, unit or
        process of `kc-pod-2` is left.
    """)
    tester.check("""
        The pod waits until its credential exists, so the API call works at once. The agent's
        `pod_up` call starts the pod and returns its address, its port and its checkout, and no
        token.
    """)
    tester.check("""
        When the time is over and the pod still boots, the command says that it is still starting
        and which flag waits longer (`--wait-secs`). It never says that the pod "never became
        healthy" while it is still starting.
    """)
    tester.check("""
        After the logout with linger off, `pod ls` lists the pod as one that went away without `pod
        down`, `pod down` cleans it up, and `kirocrew doctor` says that linger is off, that a logout
        stops running pods, and how to turn it on (`loginctl enable-linger`).
    """)
    tester.check("""
        The pod's PATH includes the tool manager's folder, and `glab --version` prints its version.
    """)
    tester.check("""
        The pod runs with the limits set (the system shows the memory and CPU values), and after
        `pod restart` the chat made in the pod is still there because its data home was kept.
    """)

    tester.look_for("Whether `pod up` prints the command to open the pod's dashboard.")
    tester.look_for("Disk space used by each pod's data home.")
    tester.look_for("Whether stopping the live gateway ever stops a pod.")
