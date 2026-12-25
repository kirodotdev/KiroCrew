"""Story apps-build-my-own-app, for an AI tester. It has no gate, so it only reports. README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic

from .presets import linux_and_mac


@agentic.story(
    priority="P1",
    sign_in="builder_id",
    known_issues="""
        #284 #307 #4206 #7090 #7892 #7901 #8390 #9887 #11192 #18839 #19231 #20087 #21847 #22612
        #22877 #22926 #26039 #26479 #26878 #26899 #27700 #27718 #27737
    """,
    also={"persona": "contributor"},
)
@linux_and_mac
@agentic.budget(minutes=50)
def test_apps_build_my_own_app(tester):
    """Build, install and iterate on my own Kiro Crew app from the CLI

    As a developer writing my own Kiro Crew app, I want init, install, dev and enable to give fast,
    clear feedback and the app's extension points to work, so that I can build an app in an
    afternoon without reading the gateway's code.
    """
    tester.play("Run kirocrew app init Bad_Name, then kirocrew app init my-test-app.")
    tester.play('Try to install an app named with a Cyrillic "О" in place of a Latin O.')
    tester.play("POST /api/apps/install with an app.json that is [].")
    tester.play("""
        Add a node_modules folder and a symlink to a huge tree, and install the app from its folder.
    """)
    tester.play("Give the app a Python part and install it on a gateway with no pip.")
    tester.play("""
        Use a bin/<name> bash launcher, import an uncommon lucide icon in the UI, and install.
    """)
    tester.play("With the gateway running, kirocrew app disable, enable, and install <dir>.")
    tester.play("kirocrew app enable an app that needs chat control.")
    tester.play("Run kirocrew app dev my-test-app and edit a UI file.")
    tester.play("Call the app backend with ?q=a b+c.")
    tester.play("Declare a script: cron with permissions.cron, install, and press Sync.")
    tester.play("Ask for session-control consent in the manifest and deny it.")
    tester.play("""
        Declare contributes.messageActions, composerActions and selectionActions; use each in chat;
        then revoke the grant and use one again.
    """)
    tester.play("""
        Declare contributes.linkOpen and linkPreviews for a host; hover and click a link to it in
        chat.
    """)
    tester.play("On the app's page press Pop out.")

    tester.check("""
        Bad_Name is refused at once with a kebab-case error and nothing is written; my-test-app is
        created.
    """)
    tester.check("""
        The Cyrillic name is refused with the same kebab-case error, without naming a script or code
        point.
    """)
    tester.check("""
        The install returns 400 manifest_not_object, "invalid app.json: app.json must be a JSON
        object, got list".
    """)
    tester.check("""
        The install finishes fast, the gateway stays responsive, and node_modules is absent from the
        installed copy.
    """)
    tester.check("""
        The install completes with a skip note for the Python part (a packaged build enables it or
        shows the pip error).
    """)
    tester.check("The launcher starts and /health answers; the icon loads.")
    tester.check("""
        Hooks stop and reload without a restart, the app appears without a restart, and killed jobs
        are audited.
    """)
    tester.check("""
        enable prints the permissions and a dashboard link, exits 1, and the app stays off.
    """)
    tester.check("The UI reloads in about 1 s.")
    tester.check("The request returns 200.")
    tester.check("The cron list shows a script cron and Sync keeps it.")
    tester.check("A consent prompt shows; when denied, session control is refused.")
    tester.check("""
        An app row appears on a message, a composer button and an Apps item on selected text; each
        calls the app; the revoked grant is refused.
    """)
    tester.check("""
        Hover shows the app's sandboxed card after about 300 ms; click opens the link in the app.
    """)
    tester.check("""
        The app opens in its own window at the same page, and the main window shows a Popped out
        chip that focuses it.
    """)

    tester.look_for("""
        Any error that names an internal file instead of the app's own manifest field.
    """)
