"""Story remote-crew-pane, for an AI tester. It has no gate, so it only reports. ../../README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic


@agentic.story(
    priority="P2",
    sign_in="builder_id",
    operator_steps=[
        "Approve the remote crew's device code with the test identity, if it is not signed in yet.",
    ],
    known_issues="#29777 #28937 #30030 #25246",
    also={"tier": "nightly", "placement": "remote-ssh"},
)
@agentic.machines("laptop-macos", "remote-linux-ssh")
@agentic.budget(minutes=30)
@agentic.variant(
    "two-stock-installs-sleep",
    change="""
        Use two stock installs, with no custom flags or settings on either: install Kiro Crew on the
        laptop and on the box, and connect the box as a remote crew of the laptop. Send "Say hello."
        and read the reply. Put the laptop to sleep (lid closed) for at least 30 minutes, or
        overnight, then wake it without clicking anything in Kiro Crew. The box's status pill and
        its group in the chat list must go back to Online or connected by themselves, with no click
        on Connect, and the next message sent to the box must get an answer.
    """,
    machines=["laptop-linux", "remote-linux-ssh"],
    known_issues="#5189 #7391",
    also={"tier": "manual"},
)
@agentic.variant(
    "ssm-profile-with-plus",
    change="""
        The operator stages an AWS profile whose name contains a plus sign (for example a+b) on the
        laptop, with access to an instance reached through Session Manager. In Settings → Remote
        Crew, add that instance as a remote crew with the profile a+b, then connect and send "Say
        hello." The connection must work and the pane must answer; the plus sign in the profile name
        must not be refused or turned into a space.
    """,
    machines=["laptop-linux-aws", "remote-linux-ssm"],
    known_issues="#6051",
    also={"placement": "remote-ssm", "tier": "manual"},
)
@agentic.variant(
    "crew-pane-extra-checks",
    change="""
        Run the main steps, then also do these. Step 1: Start the gateway on the box again. With the
        box connected, open Settings and find the "Chat on a crew" switch. Turn it on, then read the
        chat list, and start "New chat on crew" for the box and send "Say hello." Open the box's own
        dashboard and look for that chat. Step 2: Turn "Chat on a crew" off and look at the chat
        list and the new-chat menu. Turn it back on. Step 3: In Settings → Remote Crew → Your crews,
        press Disable on the box, then try Connect on it, and read the box's group in the chat list.
        Press Enable. Step 4: Open the box's window. Look at the composer for model, effort and
        agent pickers. Set an approval mode that asks before running tools, send "Create a file
        called approval-test.txt in your workspace with the word hello in it", and answer the card.
        Then send a long task ("Count slowly from 1 to 50, one number per line, using a shell
        command that sleeps one second between lines") and, while the box is still running, type
        "Stop at 10 instead" and press Enter. Step 5: Open a chat that was created through the old
        relay (a chat from before "Chat on a crew" existed, if the install has one) and try to type
        in it; then restart the laptop's gateway and look at it again. As the tester, with the
        dashboard token, also send a POST to /api/chat/slots with an instance_id in the body. Step
        6: In Settings, set the box as the default destination crew. Open a chat's "Send a copy to"
        menu and read the order. Step 7: Turn on the Experience theme, open the box's pane and look
        at what is drawn over it. Turn the theme off again. Step 8: Stop the gateway on the box once
        more. In the pane, press Retry while the box is still down and look for a hand-off card;
        start the gateway on the box and press Retry again. Check 1: With "Chat on a crew" on and a
        crew connected, the chat list shows a Local group and one group per crew, each with a status
        badge, and "New chat on crew" creates the chat on the box (it appears on the box's own
        dashboard), not on the laptop. Check 2: With "Chat on a crew" off, "New chat on crew" and
        the crew groups are gone from the chat list and the menu, local chats stay, and turning the
        switch on again brings them back. Check 3: Disabling one remote crew drops its tunnel, and
        Connect on it is refused with `instance_disabled` without anything being fetched from the
        box. Its group stays in the chat list with an "Off" badge and an Enable button, and Enable
        brings it back. Check 4: The remote window's composer offers model, effort and agent pickers
        for the box. The approval mode chosen there is the mode of the box's session (the file write
        asks for approval on the box). Pressing Enter while the box is still running steers the
        running turn, so the count stops near 10 instead of the message being lost or queued behind
        the turn. Check 5: A POST to /api/chat/slots with an instance_id answers 400
        `remote_create_retired`. An old relay chat is read-only, with the composer disabled and a
        reason shown, and it stays read-only after the gateway restarts and restores it. Check 6:
        The crew chosen as the default destination is listed first in the "Send a copy to" menu.
        Check 7: With the Experience theme on and a remote crew pane open, the laptop's local
        overlays stop and do not draw over the remote crew's pane; they return when the theme is off
        or a local chat is open. Check 8: When the box is down, the pane shows an error with a Retry
        button, not an endless spinner, and offers a hand-off card; after the box is back, Retry
        connects the pane again. Watch for: Whether the box's group in the chat list shows the same
        status as the status pill at every point above (connected, Off, down).
    """,
    known_issues="""
        #16756 #18767 #18451 #18801 #18962 #18966 #17642 #17662 #18088 #8274 #6642 #21618 #7962
    """,
    also={"tier": "manual"},
)
def test_remote_crew_pane(tester):
    """Add a remote crew to the crew on my laptop

    As someone already using Kiro Crew on my laptop, I want to add the crew on my dev box to it, so
    that I can switch between them in one dashboard.
    """
    tester.play("Install and start Kiro Crew on the box over SSH, as in the README.")
    tester.play("""
        On the laptop dashboard, find where to add another crew (Settings → Remote Crew). Turn the
        feature on if it is off, and do whatever it asks to apply that.
    """)
    tester.play("""
        Add the box. Open its pane and send it "Say hello and tell me one thing you can do for me."
    """)
    tester.play("Stop the gateway on the box and look at what the laptop dashboard shows for it.")

    tester.check("""
        The feature can be turned on from the dashboard, and if a restart is needed, the dashboard
        does it or says exactly how.
    """)
    tester.check("Adding the box needs only what the user already has for SSH.")
    tester.check("""
        The remote pane works over the normal SSH setup, and also when the laptop dashboard is
        reached through an HTTPS tunnel.
    """)
    tester.check("""
        When the box is down, the pane and the status pill agree that it is disconnected, and say
        what to try.
    """)

    tester.look_for("Header layout on Linux with caption buttons.")
    tester.look_for("The remote version banner when the box is still booting.")
