"""Story install-remote-crew-and-cloud-edges, for an AI tester. It has no gate, so it only reports. ../../README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic


@agentic.story(
    priority="P1",
    sign_in="idc",
    operator_steps=[
        """
        Use a disposable AWS account and a profile for it on the laptop. Leave the account empty at
        the end.
        """,
        """
        For step 5 only, put the permissions boundary of the previous release in the test account
        (apply the policy that the previous release's `kirocrew cloud iam-policy` printed), so the
        launcher finds it old.
        """,
        "Approve the remote crew's device code with the test identity.",
    ],
    known_issues="#19615 #24863 #11118 #10475 #11442 #26287",
    also={"persona": "admin", "placement": "cloud"},
)
@agentic.machines("laptop-linux-aws", "remote-linux-ssh", "laptop-macos", "phone")
@agentic.budget(minutes=60)
@agentic.variant(
    "ssh-box-tunnel-killed",
    change="""
        Instead of the cloud steps: on the laptop add the SSH dev box (a normal Linux box with Kiro
        Crew running) as a remote crew in the Remote crews pane and connect. Look at the header of
        the page: there must be one header, and the tab bar must stay reachable. Kill the SSH tunnel
        on the laptop (`pkill -f "ssh -N"` or the command the pane showed), watch the pane reconnect
        by itself, and read the message if it cannot. Then restart the gateway on the box with
        `kirocrew restart` and watch the pane again. A failure must show the reason (for example
        "connection refused" or "box not reachable") and every reconnect must end with the crew
        usable, with no second header and no tab bar hidden behind the remote page.
    """,
    machines=["remote-linux-ssh", "laptop-macos"],
    known_issues="#221 #247 #315 #535 #1995",
    also={"placement": "remote-ssh"},
)
@agentic.variant(
    "tailnet-name-and-port-80",
    change="""
        On a machine with Tailscale, serve a different program on port 80 with `tailscale serve`,
        then run Kiro Crew's `tailnet up` from the phone setup flow. It must accept the situation
        (not fail because port 80 is already served) and show a status card. Then open the dashboard
        on the phone using the machine's tailnet name (the MagicDNS name, not the address) and check
        the dashboard loads and a message is answered.
    """,
    machines=["phone"],
    known_issues="#1908 #2102 #7999",
    also={"placement": "phone"},
)
def test_install_remote_crew_and_cloud_edges(tester):
    """Keep a remote crew connected, and what the cloud launch refuses or fixes by itself

    As someone who runs a crew on a remote machine or in my cloud account, I want the Remote crews
    page to reconnect by itself, say plainly why a connection fails, and have the launcher stop or
    repair a setup it cannot use, so that a dropped tunnel or an old permission setting never costs
    me an afternoon.
    """
    tester.play("""
        On the laptop, launch a crew from the dashboard (Remote crews → Launch) with the defaults,
        sign it in, and open it. Send "Say hello."
    """)
    tester.play("""
        Open Remote crews, and on the healthy crew's row press Diagnose. Read the result.
    """)
    tester.play("""
        Stop the crew from its row, wait until it says Stopped, then Start it again. Watch the row
        and the open crew tab for five minutes, and note the address the tab uses before and after.
    """)
    tester.play("""
        Edit `instances.connect_timeout_secs` in config.json to a very small number (for example 1)
        and connect to the crew again. Read the error. Then put a copy of the Session Manager plugin
        where the launcher looks for it, owned by a different user and writable by everyone (`chmod
        777`), and connect again. Remove that copy afterwards.
    """)
    tester.play("""
        Sign in to the laptop's Kiro Crew with the company (IAM Identity Center) option, then choose
        the Fargate crew type in the launch screen and press Launch. Check the account's console or
        CLI afterwards for anything created.
    """)
    tester.play("""
        With the test account holding the previous permissions boundary, launch a crew with the
        defaults and read everything the launch prints.
    """)

    tester.check("""
        The crew launches, signs in, opens, and answers the first message within 60 seconds.
    """)
    tester.check("""
        Diagnose on a healthy crew ends with a neutral note that nothing needs fixing. It does not
        use warning or error colours or suggest a repair.
    """)
    tester.check("""
        After Start the crew reconnects on its own through a rebuilt tunnel on a new local port. The
        row says Offline only while the crew is stopped or starting, and the open tab is connected
        again within two minutes (not hours later, and not only after a page reload).
    """)
    tester.check("""
        A connect timeout says it timed out, lists the likely causes (crew stopped, no agent on the
        instance, no network path, plugin problem), and names `instances.connect_timeout_secs`. A
        plugin the launcher will not trust is refused with the plugin's path and the reason (it is
        owned by another user or writable by others).
    """)
    tester.check("""
        The Fargate launch with the company sign-in is refused at the check before anything is
        created, with a sentence that says this crew type cannot use that sign-in and what to choose
        instead. The account holds no new resources.
    """)
    tester.check("""
        The old permissions boundary is upgraded by the launcher in one line that says what version
        it moved to, and the launch carries on without asking the user to do anything.
    """)

    tester.look_for("""
        Whether the Remote crews row ever shows a stale state (for example Connected) while the
        tunnel is down.
    """)
    tester.look_for("""
        Whether the launch screen names the cost of the Fargate choice before the refusal.
    """)
    tester.look_for("Time from pressing Start to a connected tab.")
