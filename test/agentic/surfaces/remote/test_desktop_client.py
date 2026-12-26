"""Story remote-desktop-client, for an AI tester. It has no gate, so it only reports. ../../README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic


@agentic.story(
    priority="P1",
    sign_in="builder_id",
    preconditions={"machine": "clean"},
    operator_steps=["Approve the remote crew's device code with the test identity."],
    known_issues="#21402 #15550 #14815 #28483",
    also={"tier": "nightly", "persona": "new-user", "placement": "desktop-client"},
)
@agentic.machines("laptop-macos", "remote-linux-ssh")
@agentic.budget(minutes=35)
@agentic.variant(
    "windows-laptop",
    change="The laptop is Windows.",
    machines=["laptop-windows", "remote-linux-ssh"],
)
@agentic.variant(
    "pipx-on-box",
    change="The box installed Kiro Crew through pipx, so the binary is in a different place.",
)
@agentic.variant(
    "remote-panes",
    change="""
        Instead of the main steps, after the same setup do these. Operator first: Approve the remote
        crew's device code with the test identity. Operator first: Close and open the laptop lid
        when the step asks. Step 1: Kiro Crew is installed and running on the box. Install the
        desktop app on the laptop, open it, and on its first screen choose "Skip agent setup". Step
        2: Fill in the remote-crew form for the box, sign the remote crew in, and send "Say hello."
        Step 3: In Settings check whether "Run a local gateway" is on, and list the laptop's running
        Kiro Crew processes. Quit the app and open it again. Step 4: Drag the app window by its
        title bar, starting the drag over the remote pane. Then click the remote pane's own buttons.
        Step 5: Ask the remote agent "Make a 10-second test video and show it here." Play it in the
        pane, make it full screen, then leave full screen. Step 6: Click an "Open in editor" link on
        a file inside the remote pane. Step 7: Leave the connection on a laptop that only connects
        to remote crews, with `kirocrew desktop tunnel` keeping the link alive, and close the laptop
        lid for 10 minutes. Open it again and send "Are you still there?" Check 1: "Skip agent
        setup" opens the remote-crew form, stops the app's own gateway, and turns its local gateway
        off. Check 2: The remote crew answers within 60 s. Check 3: "Run a local gateway" is off, no
        local gateway runs, and the app reopens straight onto the configured remote crew. Check 4:
        The window moves when dragged by its title bar, and the pane's buttons still click
        afterwards. Check 5: The video fills the screen in full screen and the pane goes back to its
        own size and place afterwards. Check 6: The app asks for confirmation first, then opens the
        editor. Check 7: The pane reconnects by itself after the laptop wakes, and the reply
        arrives. Watch for: Whether anything in the pane offers a local-only action for a remote
        file without saying so.
    """,
    known_issues="#2861 #4304 #5220 #5686 #7938 #15542 #25058 #28465",
    also={"tier": "manual"},
)
@agentic.variant(
    "remote-panes-windows-laptop-pane-header",
    change="""
        Run the remote-panes variant with this change: The laptop is Windows. The remote pane's
        header is never under the window's minimise, maximise and close buttons, and every header
        button can be clicked.
    """,
    machines=["laptop-windows", "remote-linux-ssh"],
    known_issues="#10789",
    also={"tier": "manual"},
)
@agentic.variant(
    "remote-panes-local-video-too",
    change="""
        Run the remote-panes variant with this change: Also play the same kind of video in a chat of
        a local crew in another pane, full screen and back; it fills the screen and settles back the
        same way.
    """,
    known_issues="#5220 #5686",
    also={"tier": "manual"},
)
def test_remote_desktop_client(tester):
    """Desktop app on my laptop, crew on my SSH box

    As a laptop user with a remote dev box, I want the desktop app to connect to the crew on that
    box, so that I get a native window without managing tunnels or tokens myself.
    """
    tester.play("""
        Install Kiro Crew on the box with the README's one-line install, over SSH, and start it as
        the installer suggests.
    """)
    tester.play("On the laptop, install the desktop app from the README.")
    tester.play("""
        At the app's first screen, choose to connect to a crew on another machine (or find "Set
        Remote Host…") and enter the box the way you SSH to it.
    """)
    tester.play("""
        Sign the remote crew in when asked, and send "Say hello and tell me one thing you can do for
        me."
    """)
    tester.play("Quit and reopen the app. Check it reconnects to the box by itself.")

    tester.check("""
        The app offers the remote option on its first screen, so the user does not have to set up a
        local crew first.
    """)
    tester.check("""
        It uses the user's existing SSH setup (keys, ssh config host aliases) without asking for a
        token.
    """)
    tester.check("""
        If it cannot find Kiro Crew on the box, the message says which paths it looked in and how to
        fix it.
    """)
    tester.check("The first reply arrives within 60 s, and the app reconnects after a restart.")

    tester.look_for("""
        Today's error copy includes "SSH token fetch failed" and "kirocrew binary not found in any
        of …"; record which appears and whether it is actionable.
    """)
    tester.look_for("""
        Whether actions that only make sense locally (open in Finder, local files) are offered on a
        remote crew.
    """)
