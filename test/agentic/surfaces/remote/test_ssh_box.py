"""Story remote-ssh-box, for an AI tester. It has no gate, so it only reports. ../../README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic


@agentic.story(
    priority="P0",
    sign_in="builder_id",
    preconditions={"machine": "clean"},
    operator_steps=["Approve the device code in the laptop browser with the test identity."],
    also={"tier": "rc", "persona": "new-user", "placement": "remote-ssh"},
)
@agentic.machines("remote-linux-ssh", "laptop-macos")
@agentic.budget(minutes=35)
@agentic.variant(
    "foreground-gateway",
    change="""
        Run `kirocrew gateway` in the SSH shell and keep it in the foreground. Closing SSH stops it;
        check the user is told this before they lose work.
    """,
)
@agentic.variant(
    "service-install-reboot",
    change="""
        Run `kirocrew service install` as the installer suggests, reboot the box, and reconnect. The
        service runs without opening a browser, so the user needs a fresh link; check the installer
        or the service output says how.
    """,
    known_issues="#31647 #29778",
)
@agentic.variant(
    "windows-laptop",
    change="""
        The laptop is Windows with the built-in OpenSSH client. The printed port-forward command
        must work in Windows PowerShell as is.
    """,
    machines=["remote-linux-ssh", "laptop-windows"],
)
@agentic.variant(
    "al2023-box",
    change="The box runs AL2023 instead of Ubuntu.",
    machines=["remote-linux-ssh"],
)
@agentic.variant(
    "two-crews-one-browser",
    change="""
        The laptop already runs its own Kiro Crew on localhost:5476, signed in and open in the
        browser. Forward the box's crew to another local port (for example 15476) and open it in a
        second tab of the same browser. Sign in on the box's tab, then use both tabs in turn for a
        few minutes. Neither tab may sign the other out or show the other crew's chats, and each
        must make clear which crew it is; if a different local port cannot work, the gateway's
        printed advice must say so.
    """,
    machines=["remote-linux-ssh", "laptop-linux"],
)
def test_remote_ssh_box(tester):
    """Crew on my SSH dev box, used from my laptop browser

    As a developer whose real work happens on a remote Linux box I reach over SSH, I want to install
    Kiro Crew there and use it from my laptop's browser, so that my agent runs next to my code and
    keeps running when I close the laptop.
    """
    tester.play("""
        On the laptop, SSH into the box. In that SSH shell, run the README's one-line install and
        read everything it prints.
    """)
    tester.play("""
        Follow the installer's next steps on the box. Read what the gateway prints about how to open
        the dashboard from another machine.
    """)
    tester.play("""
        On the laptop, open a second terminal and set up whatever port forward the gateway told you
        to. Open the link it printed in the laptop browser.
    """)
    tester.play("""
        If the link does not work because time has passed, find out from the screen or the terminal
        how to get a fresh one.
    """)
    tester.play("""
        Go through the setup screens with defaults. When asked to sign in, pick AWS Builder ID and
        complete it in the laptop browser with the operator.
    """)
    tester.play('Send "Say hello and tell me one thing you can do for me."')
    tester.play("Close the SSH session and the tunnel, then reconnect and reopen the dashboard.")

    tester.check("""
        The gateway notices it is on a headless box reached over SSH and does not try to open a
        browser there.
    """)
    tester.check("""
        It prints a port-forward command the user can paste on the laptop as is, with a host name
        that the laptop can reach (not the box's internal name).
    """)
    tester.check("""
        If the printed dashboard link has expired by the time the tunnel is up, the page says how to
        get a new one (`kirocrew token` on the box), not just "unauthorised".
    """)
    tester.check("""
        Sign-in uses a code the user approves in the laptop browser; it never waits on a callback to
        the box.
    """)
    tester.check("The first reply arrives within 60 s.")
    tester.check("""
        After reconnecting, a fresh link (or the same session) gets the user back in, signed in,
        with the chat intact.
    """)

    tester.look_for("""
        Seconds between the gateway printing its link and the user opening it, and whether the
        5-minute link window was enough.
    """)
    tester.look_for("""
        Today's boot line reads "👻 Dashboard: ssh -NL 5476:localhost:5476 <host>" then "then open
        http://localhost:5476?token=…"; check the `<host>` it prints.
    """)
    tester.look_for("""
        Whether forwarding to a different local port (e.g. 15476) works or is refused, and whether
        the refusal explains itself.
    """)
