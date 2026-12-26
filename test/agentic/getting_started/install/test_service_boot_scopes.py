"""Story install-service-boot-scopes, for an AI tester. It has no gate, so it only reports. ../../README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic


@agentic.story(
    priority="P1",
    sign_in="builder_id",
    preconditions={"machine": "crew-installed"},
    operator_steps=[
        "Approve the sign-in with the test identity when the dashboard asks.",
        "Give the test user sudo rights on the host (the system-scope steps need them).",
    ],
    known_issues="#1565 #906 #1002 #13964 #25959 #8208 #7229 #3514 #10170 #15851 #18096",
)
@agentic.machines("ubuntu-24.04-server", "fedora-41", "old-glibc")
@agentic.budget(minutes=50)
@agentic.variant(
    "selinux-binary-under-home",
    change="""
        SELinux is enforcing and the one-line install put the program under the user's home folder.
        Run the system-scope `kirocrew service install` with sudo. It must refuse (the system unit
        cannot execute a program under /home on this setup), say why in one sentence, and suggest
        the user unit with its exact command. Run that command and check the service starts.
    """,
    machines=["fedora-41"],
    known_issues="#8474",
)
@agentic.variant(
    "systemd-219",
    change="""
        A distro with systemd 219 (Amazon Linux 2 is one). Install Kiro Crew with the one-line
        install and run the system-scope `kirocrew service install` as root. The unit must load with
        no "Unknown lvalue" or "Unknown key" warning in `journalctl -u kirocrew*`, and `systemctl
        status` must show it active. The start-limit settings must sit where this systemd version
        reads them.
    """,
    machines=["old-glibc"],
    known_issues="#20008",
)
def test_install_service_boot_scopes(tester):
    """Run the gateway as a service that starts on boot, and manage it

    As someone who keeps Kiro Crew on a Linux server, I want `kirocrew service` to install, start,
    stop and remove the gateway on my user account or on the whole machine, and to warn me when a
    setup will not survive a logout, so that the gateway is there after a reboot without me watching
    it.
    """
    tester.play("""
        Make a throwaway git repository with a second worktree (`git init demo && cd demo && git
        commit --allow-empty -m first && git worktree add ../demo-wt`). Run `kirocrew service
        install --port 5600` and read what it prints. Reboot the machine, log in over SSH, and do
        not open anything. Run `kirocrew service status`, open http://127.0.0.1:5600 (through an SSH
        tunnel if needed), and run `kirocrew pod up ../demo-wt`.
    """)
    tester.play("""
        Run `kirocrew service status`, `kirocrew service stop`, `kirocrew service status`, `kirocrew
        service restart`, and finally `kirocrew service uninstall`. After each, run `systemctl
        --user status kirocrew*` to see what the user unit says. Look at `~/.kiro/crew` after the
        uninstall.
    """)
    tester.play("""
        Install the service again, then run `kirocrew service stop` and, as the next command,
        `kirocrew restart`. Read the message.
    """)
    tester.play("""
        In a fresh Python virtual environment install the previous Kiro Crew release with pip (the
        install guide's pip command with the version pinned), run `kirocrew service install` from
        it, sign in, and open the dashboard. Upgrade inside the same environment with `pip install
        -U` and the current version. Watch `journalctl --user -u 'kirocrew*' -f` for two minutes
        without touching anything.
    """)
    tester.play("""
        Uninstall the service. In a shell with `LANG=C` set (`export LANG=C`), run `kirocrew service
        install` again. Then check the Ubuntu agent-sandbox profile (`sudo aa-status | grep -i
        kirocrew`, or the profile name the install message gives).
    """)
    tester.play("""
        Run the one-line install in a shell where `umask 002` was set first, then `kirocrew service
        install`. Check the profile in `sudo aa-status` again, and ask the agent in a chat "List the
        files in my home folder."
    """)
    tester.play("""
        As root, with linger off for the user (`loginctl show-user $USER -p Linger` says no), run
        the system-scope form of `kirocrew service install` that `kirocrew service install --help`
        shows. Run `kirocrew service status`. Then edit the installed unit file to remove its
        `RestartPreventExitStatus` line, reload systemd, and run `kirocrew service status` again.
    """)

    tester.check("""
        `service install` opens no browser. `--port 5600` is kept after the reboot (the service
        listens on 5600, not on the default), the dashboard answers there, and `kirocrew pod up`
        still works and does not disturb the service.
    """)
    tester.check("""
        `service status`, `stop`, `restart` and `uninstall` all act on the user unit the install
        created, and say so. After the uninstall the unit is gone, `~/.kiro/crew` (the data home) is
        still there with its files, and the output says the data home is kept.
    """)
    tester.check("""
        With the installed service stopped, `kirocrew restart` refuses and says that the installed
        service is stopped, with the exact `kirocrew service start` or `restart` command to use. It
        does not start a second gateway outside the service.
    """)
    tester.check("""
        After the pip upgrade the running gateway notices its files changed, shuts itself down
        cleanly, and the service starts it again on the new version within two minutes, with no
        manual step. The dashboard shows the new version.
    """)
    tester.check("""
        `service install` under `LANG=C` finishes with no encoding error and the service runs. On
        Ubuntu with restricted user namespaces an AppArmor profile for the program is attached by
        its path.
    """)
    tester.check("""
        With `umask 002` the install and the service still work and the AppArmor profile still
        attaches, and the chat lists the home folder.
    """)
    tester.check("""
        The system-scope install warns that linger is off and that the service stops when the user
        logs out, or explains why it does not. `service status` also warns that
        `RestartPreventExitStatus` is missing after the edit, and says how to restore it.
    """)

    tester.look_for("""
        Whether `kirocrew service install` says where the log goes and how to read it.
    """)
    tester.look_for("""
        Whether the dashboard address printed after install is the one that works on a headless
        host.
    """)
    tester.look_for("Whether a crash of the gateway restarts it within a few seconds.")
