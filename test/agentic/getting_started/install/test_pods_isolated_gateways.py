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
@agentic.machines("ubuntu-24.04-server", "windows-11")
@agentic.budget(minutes=55)
@agentic.variant(
    "windows-task-scheduler",
    change="""
        On Windows run `kirocrew pod up <worktree>` in PowerShell, open the pod, and then run
        `kirocrew pod down <worktree>`. The pod must start through Task Scheduler and show in
        `kirocrew pod ls`, and `pod down` must stop it and delete its data folder even when a file
        is briefly held open (it retries instead of failing with a sharing violation). Look in Task
        Scheduler afterwards: no task is left.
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
        you can recognise in it.
    """)
    tester.play("""
        Run `kirocrew pod up ../kc-pod-1` and read what it prints (port, data home, token or
        address). Stop that pod (`kirocrew pod down ../kc-pod-1`), start another program on the port
        it chose (`python3 -m http.server <that port> --bind 127.0.0.1`), and run `kirocrew pod up
        ../kc-pod-1` again. Open the live gateway afterwards.
    """)
    tester.play("""
        Run `kirocrew pod scenarios` and read each description in full. Then run one read-only call
        through `kirocrew pod api` (take the form from `kirocrew pod api --help`) against the
        running pod.
    """)
    tester.play("""
        Run `kirocrew pod up ../kc-pod-2`, then `kirocrew pod ls`. Delete the `kc-pod-2` worktree
        folder from disk while its pod is still running (`rm -rf ../kc-pod-2`). Run `kirocrew pod
        ls` again and read the age it shows for the orphan. Run `kirocrew pod prune`, then `kirocrew
        pod down ../kc-pod-2`. Check `ls ~/.kiro` and `systemctl --user list-units 'kirocrew*'` for
        left-overs.
    """)
    tester.play("""
        Run `kirocrew pod up ../kc-pod-1` and, in the same second, call the pod with the token it
        printed (`curl -H "Authorization: Bearer <token>" http://127.0.0.1:<port>/` or the link it
        printed). Then, in a chat in the live gateway, ask the agent "Bring up a pod for ../kc-pod-1
        with your pod tool" and read the answer.
    """)
    tester.play("""
        Start the host's CPUs working (`yes > /dev/null &` per core), run `kirocrew pod up
        ../kc-pod-1` again after bringing it down, and read what it says while it waits. Stop the
        `yes` processes.
    """)
    tester.play("""
        Start `kirocrew pod up ../kc-pod-1`. Then, as on a headless server, run `loginctl
        disable-linger $USER`, log out of SSH, log back in, and run `kirocrew pod ls` and `kirocrew
        pod down ../kc-pod-1`. Read any error.
    """)
    tester.play("""
        Install the GitLab CLI as a user (`mise use -g glab` or a download into `~/.local/bin`),
        start a pod, and in the pod's chat ask "Run glab --version and tell me what it prints."
    """)
    tester.play("""
        Run `kirocrew pod up ../kc-pod-1` with a memory limit and a CPU limit (the flags `kirocrew
        pod up --help` names), make a chat in the pod, then run `kirocrew pod restart ../kc-pod-1`.
        Check the limits the system reports for the pod (`systemctl --user show` on its unit) and
        open the pod again.
    """)

    tester.check("The live gateway is running with a chat to find again, and two worktrees exist.")
    tester.check("""
        The pod prints its own port and its own data home (not the live one). The live gateway and
        its data are untouched by `pod up` and `pod down`. If the port derived for the pod is busy
        the pod picks a free port and says so.
    """)
    tester.check("""
        `pod scenarios` shows full descriptions, not clipped one-liners, and the `pod api` call
        returns a real answer from the pod.
    """)
    tester.check("""
        `pod ls` shows how old each orphaned pod is. `pod prune` removes the pod whose worktree is
        gone, `pod down` works even when the worktree folder does not exist, and no folder, unit or
        process is left.
    """)
    tester.check("""
        The pod waits until its credential exists, so the token works at once. The agent's `pod_up`
        call starts the pod and returns the same kind of address and token.
    """)
    tester.check("""
        On a slow host the pod says it is slow to boot and keeps waiting. It never says it "never
        became healthy" while it is still starting.
    """)
    tester.check("""
        After logout with linger off, the error says why the pod stopped and suggests `loginctl
        enable-linger`.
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
