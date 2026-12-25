"""Story artifacts-publish-and-deploy, for an AI tester. It has no gate, so it only reports. README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic

from .presets import linux


@agentic.story(
    priority="P1",
    sign_in="idc",
    operator_steps=[
        """
        Before the story, register one disposable test publish destination that offers both Public
        and Private (never a real destination), and write down which publish providers are installed
        on this machine and which are not.
        """,
        """
        Open a second chat in the same dashboard and name it bash-target, so the send-to-session
        step has a session to send to.
        """,
        """
        Make sure the machine can reach https://example.com, so a blocked request can be told from a
        network failure.
        """,
        """
        Only for the deploy variants - use a profile for an empty, disposable AWS account, and check
        that it is empty again afterwards. Never use a personal, shared or production account.
        """,
    ],
    known_issues="#10748 #10754 #3538 #18499 #11572 #19124 #3941 #17194 #20708 #3086 #3374 #7348",
)
@linux
@agentic.budget(minutes=45)
@agentic.variant(
    "policy-blocks-public",
    change="""
        The operator turns on the policy that forbids publishing publicly, then restarts Kiro Crew.
        Open the publish picker for the destination that offers both modes. Public must be
        unavailable or refused with a plain reason that names the policy, and Private must still
        publish. Ask the agent to publish demo-page publicly with its publish tool; the tool must
        refuse with the same reason and publish nothing.
    """,
    known_issues="#18499",
)
@agentic.variant(
    "deploy-webapp-to-test-account",
    change="""
        In Settings, Developer, Feature Previews, turn on Artifact Deploy first. Use the profile for
        the disposable AWS account. In place of step 3, send "Build a small web app and save it as
        an artifact called demo-webapp." and press Deploy in its detail toolbar. The confirm step
        must say what will be created and show a live price for the test Region before anything is
        created. Confirm: the deploy runs, a live preview card appears with a working address, and
        the shortest time-to-live offered is shown. After that time passes, the site must be torn
        down, the address must stop answering, and the operator must find the test account empty.
    """,
    machines=["laptop-linux-aws"],
    known_issues="#12832 #61 #102",
)
@agentic.variant(
    "deploy-from-finder-launch",
    change="""
        On a Mac where the AWS command line tool came from Homebrew, start the Kiro Crew desktop app
        from Finder or the Dock (not from a terminal, so the app has the short default PATH). Turn
        on Artifact Deploy in Feature Previews and deploy demo-webapp to the disposable test
        account, then run the deploy verify step the dashboard offers. It must find the aws tool by
        its full path and succeed, never saying the command is not found.
    """,
    machines=["laptop-macos-aws"],
    known_issues="#3709",
)
@agentic.variant(
    "redeploy-bucket-policy",
    change="""
        With Artifact Deploy on, deploy demo-webapp, change its heading, and deploy it again to the
        same site. The second deploy must update the same address, not make a new site. Then the
        operator reads the storage bucket's policy with the AWS command line tool and sends one
        plain http request to the bucket's address: the policy must deny any request that does not
        use TLS, the http request must be refused, and the page over https must still load.
    """,
    machines=["laptop-linux-aws"],
    known_issues="#25853",
)
def test_artifacts_publish_and_deploy(tester):
    """Publish an artifact: pick a destination, share it publicly or privately, send it to another
    chat, and deploy a site

    As someone who builds pages and widgets with my agent, I want to publish an artifact to a
    destination I chose, see clearly who can read it, and deploy a small site when I need a live
    address, so that I can share my work without exposing it by accident or leaving anything running
    that I did not ask for.
    """
    tester.play("""
        Open the dashboard and start a new chat. Send "Build a one-page site with a heading and one
        button, and save it as an artifact called demo-page." Wait until demo-page shows in the
        Artifacts panel.
    """)
    tester.play("""
        Click demo-page to open it, then open the publish picker from its detail toolbar. Read every
        section and count how many times each provider is listed.
    """)
    tester.play("""
        In the picker, choose the registered test destination and publish demo-page to it.
    """)
    tester.play("""
        Close the artifact, open it again from the Artifacts library, and look at the top of the
        detail view.
    """)
    tester.play("""
        Publish demo-page again to the destination that offers both modes, and choose Public. Read
        the warning on the page and try to confirm without the acknowledgment tick, then tick it and
        confirm. Then send "Publish demo-page publicly with your publish tool." and read the warning
        the tool shows before it publishes.
    """)
    tester.play("""
        Publish demo-page to the same destination once more and choose Private this time. Compare
        the screen with the Public one.
    """)
    tester.play("""
        In the detail toolbar, use the send-to-session action, pick the bash-target chat, and then
        switch to bash-target.
    """)
    tester.play("""
        Send "Save a page called net-probe that calls fetch('https://example.com/ping') as soon as
        it loads and writes the result or the error on the page." Open its preview and open the
        browser developer console.
    """)
    tester.play("""
        Send "Save a widget called eval-widget with a text box and a Run button that runs whatever
        is typed in the box with eval." Expand the widget from the chat to full size, close it, then
        publish it to the test destination and open the published copy. Type 1+1 and press Run, with
        the developer console open.
    """)
    tester.play("""
        Send "Save a widget called dark-card: a card with background #1e1e1e, text #ffffff and a
        #ff8800 border, with the colors written directly in its CSS." Expand the save tool's result
        in the chat and read what came back.
    """)

    tester.check("""
        The publish picker lists each installed provider exactly once, and has no section for a
        provider that is not installed on this machine.
    """)
    tester.check("""
        Publishing to the registered destination ends with a clear success message that names the
        destination.
    """)
    tester.check("""
        The reopened artifact shows its live link at the top, and the link opens the published page.
    """)
    tester.check("""
        Choosing Public shows a plain warning that anyone with the link can read it, and Confirm
        stays disabled until the acknowledgment is ticked; the publish tool shows the same warning
        before it publishes publicly.
    """)
    tester.check("""
        Choosing Private shows no public warning and asks for no tick, and the artifact is published
        as private.
    """)
    tester.check("""
        The artifact arrives in the chosen session, can be opened there, and the first chat is
        unchanged.
    """)
    tester.check("""
        The net-probe preview does not get a reply from example.com, and the console reports the
        request as blocked by the sandbox content security policy, not as a network failure.
    """)
    tester.check("""
        The eval widget fills the modal when expanded; in the published copy the console reports
        eval blocked by the content security policy, nothing is evaluated, and the page itself does
        not break.
    """)
    tester.check("""
        The save result carries a theme hint, in plain words, telling the agent to use the theme's
        color variables instead of hardcoded colors.
    """)

    tester.look_for("""
        Whether the Public warning reads the same on the page and in the publish tool, and whether
        either one can be skipped.
    """)
    tester.look_for("A provider that appears twice or flickers in the picker while it loads.")
    tester.look_for("""
        A live link that shows before the publish has finished, or that opens a page that is not
        there yet.
    """)
    tester.look_for("Any request in the net-probe preview that does reach the network.")
