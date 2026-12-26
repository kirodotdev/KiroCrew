"""Story err-gateway-start, for an AI tester. It has no gate, so it only reports. ../../README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic


@agentic.story(
    priority="P1",
    sign_in="builder_id",
    preconditions={"machine": "crew-installed"},
    variants_only=True,
    also={"tier": "nightly", "persona": "new-user"},
)
@agentic.machines("macos-arm64", "ubuntu-24.04-min", "windows-11")
@agentic.budget(minutes=15)
@agentic.variant(
    "port-taken-by-other-app",
    change="""
        Another program (not Kiro Crew) listens on port 5476. The message should say another program
        holds the port and how to pick a different one.
    """,
)
@agentic.variant(
    "second-gateway",
    change="""
        A Kiro Crew gateway is already running for this user; start another. The message should
        point to the running one.
    """,
    machines=["macos-arm64", "ubuntu-24.04-min", "windows-11", "ubuntu-24.04-server"],
)
@agentic.variant(
    "boot-link-expired",
    change="""
        Open the link the gateway printed more than 5 minutes after it printed it. The page should
        say the link expired and how to get a new one.
    """,
    known_issues="#29763",
)
@agentic.variant(
    "bare-url",
    change="""
        Open http://localhost:5476 with no token, as the README says. The page should let the user
        in or say exactly how.
    """,
)
@agentic.variant(
    "service-no-open",
    change="""
        Install as a service (`kirocrew service install`), which never opens a browser. The user
        should be told how to get a link.
    """,
    machines=["ubuntu-24.04-min", "ubuntu-24.04-server"],
    known_issues="#31911",
)
@agentic.variant(
    "second-os-user",
    change="""
        Another OS user on the same machine already runs Kiro Crew on the default port. Install and
        start Kiro Crew as a second OS user. The message should say the port belongs to another
        user's Kiro Crew (not that this user's crew is already running) and how to start on a
        different port, and the second user must never reach the first user's dashboard.
    """,
    machines=["ubuntu-24.04-min", "macos-arm64"],
)
@agentic.variant(
    "after-crash",
    change="""
        The gateway was killed without a chance to clean up (`kill -9` on its process, as a crash,
        an out-of-memory kill or a power cut does), then the user starts it again the way the
        installer said. It must start on the usual port at once, or name the real process still
        holding the port or the lock and how to end it; it must never blame a gateway that is no
        longer running.
    """,
)
@agentic.variant(
    "loopback-ip-link",
    change="""
        Open the dashboard through 127.0.0.1 instead of localhost (the address the Docker guide
        publishes the port on): take the link the gateway printed and change only its host to
        127.0.0.1. Once in, reload the page, then type the address of another page (for example
        /apps/library) in the address bar. The user must stay in on every full page load, or be told
        once which address to use; never "Session expired" for a session that is minutes old.
    """,
    known_issues="#29702",
)
@agentic.variant(
    "health-and-readiness",
    change="""
        On Linux, start the gateway with `kirocrew gateway` and, from a second terminal, run `curl
        -i http://127.0.0.1:5476/api/health` and then the readiness address the gateway documents
        (or printed at start). Both must answer 200 OK with a short JSON body and no traceback. Stop
        it, set `KIROCREW_PORT=5480`, start it again and probe port 5480: it must answer 200 OK
        there, and nothing may listen on 5476.
    """,
    machines=["ubuntu-24.04-min", "ubuntu-24.04-server"],
    known_issues="#274",
    also={"tier": "manual"},
)
@agentic.variant(
    "second-gateway-lock-holder",
    change="""
        Keep the first gateway running. Start a second one for the same data home on another port
        (`KIROCREW_PORT=5481 kirocrew gateway`). It must be refused, and the message must name the
        PID of the gateway that holds the data home, which must match `pgrep -f "kirocrew gateway"`.
        Then delete ~/.kiro/crew/gateway.lock while the first gateway is still running and start the
        second one again. It must still be refused, naming the same PID; two gateways must never end
        up running on one data home. The first gateway must keep answering on its port throughout.
    """,
    machines=["ubuntu-24.04-min", "ubuntu-24.04-server"],
    known_issues="#11145 #19160",
    also={"tier": "manual"},
)
@agentic.variant(
    "stalled-lock-at-boot",
    change="""
        Make the lock stall instead of fail: start a gateway, find its PID, and freeze it with `kill
        -STOP <pid>` so it still holds the POSIX lock on ~/.kiro/crew/gateway.lock but answers
        nobody. Start a second gateway and leave it running in a terminal for up to 5 minutes. It
        must not hang silently: it must print a waiting message, then fail after about 300 s with a
        message that names the holder PID and says how to end it, exit with a non-zero status, and
        show no traceback. Afterwards `kill -CONT` or `kill` the frozen gateway and check a new
        start works at once.
    """,
    machines=["ubuntu-24.04-min", "ubuntu-24.04-server"],
    known_issues="#11664",
    also={"tier": "manual"},
)
@agentic.variant(
    "recycled-pid-and-two-gateways",
    change="""
        Stop Kiro Crew. Start an unrelated long-running process (`sleep 3000`) and write its PID
        into the gateway's PID record in the data home (the PID file or lock record the gateway
        keeps there), as a crash followed by PID reuse would leave it. Start the gateway. It must
        start normally, must not signal or kill the `sleep` process (it must still be alive
        afterwards), and must not trust the stale PID file. Then, with a second data home
        (`HOME=/tmp/crew-home-b`, another `KIROCREW_PORT`), run a second gateway next to the first
        on the same host, restart each of them in turn, and check that restarting or stopping one
        never touches the other's processes or its sessions.
    """,
    machines=["ubuntu-24.04-min", "ubuntu-24.04-server"],
    known_issues="#767 #13648",
    also={"tier": "manual"},
)
@agentic.variant(
    "non-gateway-lock-holder",
    change="""
        Stop Kiro Crew. Make a process that is not a gateway hold the lock file (`flock
        ~/.kiro/crew/gateway.lock sleep 600` in another terminal). Start the gateway. It must refuse
        to start and say that the holder (with its PID and command name) is not a Kiro Crew gateway,
        so that telling the user to run `kirocrew stop` would not help; it must not kill that
        process, and once the `sleep` ends a normal start must work.
    """,
    machines=["ubuntu-24.04-min", "ubuntu-24.04-server"],
    known_issues="#30657",
    also={"tier": "manual"},
)
@agentic.variant(
    "bare-loopback-ip-no-token",
    change="""
        Open http://127.0.0.1:5476 with no token at all (the same address, but with the number form
        of the host instead of localhost). The page must let the user in or show a sign-in page that
        says how to get a working link; it must never show the dashboard's data to a visitor with no
        sign-in, and must not hang or show a blank page.
    """,
    also={"tier": "manual"},
)
@agentic.variant(
    "restart-keeps-session",
    change="""
        Open the link the gateway printed and get into the dashboard. Restart the gateway the way
        the dashboard or the terminal offers, wait for it, and reload the page. On Windows do the
        same. The user must still be signed in after the reload and must not need the printed link
        again.
    """,
    known_issues="#471",
    also={"tier": "manual"},
)
@agentic.variant(
    "old-link-with-valid-cookie",
    change="""
        Get into the dashboard, then open the first printed link again after more than 5 minutes in
        the same browser (the old ?token= link, with the sign-in cookie still valid). The user must
        stay signed in and see the dashboard, with no alarming message. In a private window the same
        old link must say that the sign-in link expired and how to get a new one.
    """,
    machines=["macos-arm64", "ubuntu-24.04-min"],
    known_issues="#6194",
    also={"tier": "manual"},
)
@agentic.variant(
    "gateway-lock-deleted",
    change="""
        While the gateway is running, delete its gateway.lock file from the data home, then start a
        second gateway for the same user. The second one must refuse to start and point at the
        running gateway; it must not start a second copy that shares the data.
    """,
    known_issues="#11145",
    also={"tier": "manual"},
)
@agentic.variant(
    "link-opened-twice",
    change="""
        From a signed-in device create a sign-in link for another device. Open it on a phone, then
        open it again in a second fresh browser, then open it a third time after 5 minutes. The
        first two opens must each sign in (they are inside the 5-minute window). The third must say
        that the link expired and how to get a new one.
    """,
    machines=["macos-arm64", "ubuntu-24.04-min"],
    known_issues="#6013",
    also={"tier": "manual"},
)
def test_err_gateway_start(tester):
    """The dashboard does not open the first time

    As a new user whose dashboard link does not work, I want the terminal or the page to tell me why
    and how to get in, so that I am not stuck before I have even started.
    """
    tester.play("Set up the condition the variant names.")
    tester.play("Start Kiro Crew the way the installer said and try to open the dashboard.")
    tester.play("Do what the terminal or the page tells you until you reach the dashboard.")

    tester.check("""
        The user reaches the dashboard by following messages only, in at most two attempts.
    """)
    tester.check("Each message names the real cause and a next step that works on this OS.")

    tester.look_for("""
        Today a port clash says "Port 5476 still in use after …s — is another Kiro Crew gateway
        running?" and suggests `kirocrew stop or sudo systemctl stop kirocrew`, even on macOS and
        when the holder is not Kiro Crew.
    """)
