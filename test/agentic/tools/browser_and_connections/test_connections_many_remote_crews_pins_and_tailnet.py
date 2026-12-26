"""Story connections-many-remote-crews-pins-and-tailnet, for an AI tester. It has no gate, so it only reports. ../../README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic


@agentic.story(
    priority="P2",
    sign_in="idc",
    operator_steps=[
        """
        Start eight remote crews for the story (one box with eight gateways on different ports is
        enough), each signed in, and leave unread replies in two of them.
        """,
        "Approve any device or sign-in step of the test identity that the agent cannot reach.",
        """
        Before the story, install Kiro Crew on the box over SSH, sign it in, and add it to the
        laptop dashboard as a remote crew (Settings, Remote Crew). Add a third crew the same way so
        there are two remote crews with free room.
        """,
        "Leave Feature Previews at their defaults: remote dispatch is off.",
    ],
    known_issues="""
        #1997 #3232 #3571 #3665 #3683 #3814 #4618 #25556 #26334 #26651 #26897 #26956 #26976 #27564
    """,
    also={"placement": "remote-ssh"},
)
@agentic.machines("laptop-macos", "remote-linux-ssh")
@agentic.budget(minutes=85)
@agentic.variant(
    "phone-header",
    change="""
        Open the dashboard on the phone with the same eight crews added, in a chat. The header must
        show the crew switcher, tapping it must list the crews with their unread counts, and no
        badge (unread, pin, or status) may be cut in half or hidden at the edge of the narrow
        screen.
    """,
    machines=["macos-arm64", "phone"],
    known_issues="#4046 #4401",
)
@agentic.variant(
    "tailnet-up-windows",
    change="""
        On the Windows machine, whose device name has non-ASCII letters (for example "Büro-PC" or
        "办公室"), install Tailscale as the dashboard says, sign in to the test tailnet, and run
        `kirocrew tailnet up` in a terminal. The dashboard must be served on the tailnet, the
        command must print a URL, and opening that URL on the phone must sign the phone in without
        typing a token. The non-ASCII device name must not break the command or the URL.
    """,
    machines=["windows-11", "phone"],
    known_issues="#2109 #2704 #14648",
)
def test_connections_many_remote_crews_pins_and_tailnet(tester):
    """I run eight remote crews from one dashboard, keep the ones I need pinned, and reach it from
    my phone; a conductor on my laptop hands work to a crew on another machine

    As someone who runs several crews on different boxes, I want one dashboard that lists them all
    with unread counts, lets me name and pin them, and connects even over a slow link or from my
    phone over a tailnet, so that I can keep track of every crew without opening eight windows. As a
    user with a second crew on a dev box, I want my conductor to place a worker on that crew, get
    its report, and survive that crew going down, so that more machines can do the work.
    """
    tester.play("""
        Before the story, make sure Remote Crew is turned on (Settings → Remote Crew) on the laptop
        dashboard. Add the eight crews one after the other, each with its SSH address, and wait for
        each one to show connected.
    """)
    tester.play("""
        Open the crew dropdown and read the list: the order, the unread counts and the names. Rename
        three crews (for example "build box", "docs", "test lab"), then reload and read the names
        again.
    """)
    tester.play("""
        Use the per-row pin to pin two crews. Look at the chips at the top of the dashboard and open
        one pinned crew's remote pane to see whether it shows the pin. Unpin one and read both
        places again.
    """)
    tester.play("""
        Open the config and add to the SSH setup of one box a ProxyCommand that waits 40 s before it
        connects. Set `instances.connect_timeout_secs` to 10 and the mint timeout to 10 s as the
        settings page describes. Connect that crew, mint an approval from it, restart its gateway
        from the dashboard, and run its diagnose, timing each.
    """)
    tester.play("""
        Remove the delay, press Connect on the same crew, and confirm it goes back to connected.
    """)
    tester.play("""
        On the laptop, open Settings, Feature Previews and turn on remote dispatch (the
        work_ledger.remote_dispatch preview). Apply it the way the screen says.
    """)
    tester.play("""
        Start a Conductor session. Tell it: "Create one item 'list the home folder' and a worker for
        it, and do not name a crew." Watch where the worker session appears, and let the worker
        report done.
    """)
    tester.play("""
        Turn the preview off again and look for the work-item pages and routes in the dashboard.
    """)
    tester.play("""
        Turn the preview on. Ask the conductor to dispatch a worker onto the first remote crew. Then
        stop the gateway of that crew and leave it down for 10 minutes. Read the board.
    """)
    tester.play("""
        Tell the conductor: "List the sessions of the first remote crew, by its name" and then "List
        the sessions of the crew named nonexistent".
    """)

    tester.check("""
        All eight crews can be added, and the dropdown lists them with an unread count on the two
        that have unread replies.
    """)
    tester.check("""
        Names the user types are kept after a reload, and the dropdown shows the new names.
    """)
    tester.check("""
        A pinned crew appears as a chip and shows the pin in its remote pane, and unpinning removes
        both at once.
    """)
    tester.check("""
        Connect, mint, restart and diagnose all stop at the configured timeout and say in plain
        words that the link was too slow, naming the setting to change, and none of them waits
        longer than the timeout plus a few seconds.
    """)
    tester.check("""
        With the delay removed the crew connects normally and nothing has to be reset by hand.
    """)
    tester.check("""
        The preview can be turned on from Feature Previews and the dashboard says how to apply it
        (or does it).
    """)
    tester.check("""
        With no crew named, the hub places the worker on a connected crew that has room; the
        worker's session shows under that crew's pane. The worker's done report reaches the laptop
        and wakes the conductor, and the item is shown as done.
    """)
    tester.check("""
        With the preview off, the work-item pages and routes are hidden again and a work-item
        dispatch no longer goes to a remote crew.
    """)
    tester.check("""
        When the crew that holds a worker stays down, the binding is retired and fenced (the old
        worker can no longer report on that item) and the item is dispatched again to the other
        crew.
    """)
    tester.check("""
        Reading with a crew name lists that remote crew's sessions; an unknown crew name is refused
        with a message that says the crew is not known.
    """)

    tester.look_for("Order of the dropdown after a reload, and whether pinned crews sort first.")
    tester.look_for("""
        Whether the unread count clears as soon as the crew's pane is opened, and what the dropdown
        shows for a crew that is down.
    """)
    tester.look_for("Time the dashboard takes to open with all eight crews connecting at once.")
    tester.look_for("""
        How long after the crew goes down the board starts to say the worker is lost.
    """)
    tester.look_for("Whether the board shows which crew each worker is on.")
    tester.look_for("Whether the crew pane and the status pill agree about the crew being down.")
