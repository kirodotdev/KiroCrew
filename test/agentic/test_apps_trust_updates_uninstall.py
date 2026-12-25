"""Story apps-trust-updates-uninstall, for an AI tester. It has no gate, so it only reports. README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic

from .presets import linux_and_mac


@agentic.story(
    priority="P1",
    sign_in="builder_id",
    operator_steps=["Sign a disposable GitHub account in (gh auth login) before the story."],
    known_issues="""
        #297 #1368 #4939 #5488 #6419 #7205 #9413 #11981 #13304 #13733 #14942 #14970 #16450 #16452
        #18260 #18763 #18929 #19634 #19957 #20483 #22457 #23257 #24535 #27402 #29309
    """,
)
@linux_and_mac
@agentic.budget(minutes=50)
@agentic.variant(
    "builtin-moves-to-pinned-repo",
    change="""
        On a host with papyrus, file-explorer, design-critique, pptx-maker or personal-shopper
        enabled, restart twice. Each app moves onto its pinned repository keeping its data, secrets,
        grants and enabled flag; if it cannot, the detail page says why and the old copy keeps
        running.
    """,
    known_issues="#27517 #27556 #30149",
)
@agentic.variant(
    "windows-update-and-forked-launcher",
    change="""
        On Windows, update an app from the registry (no WinError 32), then disable an app whose
        launcher forks a server: the forked server must be killed.
    """,
    machines=["windows-11"],
    known_issues="#14278 #14292",
)
@agentic.variant(
    "windows-on-install-refused",
    change="""
        In the native Windows desktop app, install an app that declares onInstall. It must be
        refused with a clear reason.
    """,
    machines=["windows-11"],
    known_issues="#17572 #24586",
)
@agentic.variant(
    "hand-edited-enabled-flag",
    change="""
        Edit installed.json so an app has enabled: "yes" (a string) and reload. The app is shown
        disabled.
    """,
    known_issues="#23637",
)
def test_apps_trust_updates_uninstall(tester):
    """Update, re-trust and uninstall apps without losing control or data

    As someone with several apps installed, I want updates to ask before an app gets new powers,
    uninstall to show and do exactly what it says, and registries I add to work, so that my apps
    stay current and never quietly gain access.
    """
    tester.play("""
        Install, then update an app through the trust dialog; make one update fail and retry it.
    """)
    tester.play("Update an app to a version that adds an API grant.")
    tester.play("""
        Open Discover → Updates with an app that has a newer version; use Update, then Update All.
    """)
    tester.play("""
        Run kirocrew app update <name> with the gateway running; again with --source <dir>; again
        with the gateway stopped.
    """)
    tester.play("""
        Install a marketplace app zip; then one whose SHA-256 does not match; then one declaring a
        cron its listing does not.
    """)
    tester.play("""
        Look at GET /api/apps/<name>/uninstall/preview for an app with hooks, then uninstall it.
    """)
    tester.play("Uninstall an app, reinstall it, and open the same object it had open.")
    tester.play("""
        kirocrew app uninstall <app>, install it again, then uninstall with --purge-data.
    """)
    tester.play("Turn third-party apps off from the CLI while one is running.")
    tester.play("""
        As a non-owner, POST to a built-in app's write route (for example Mochi or pptx-maker), then
        GET it.
    """)
    tester.play("""
        Add the registry https://github.com/<test org>/apps and an ssh:// registry URL; then one
        whose repo does not match; refresh.
    """)
    tester.play("Add a private registry with bad credentials.")
    tester.play("Hand-add a private registry and grant owner trust in Settings → Security.")

    tester.check("""
        The copy reads "Trust this app", "Trust this app and update" and "Try again"; retrying does
        not re-grant.
    """)
    tester.check("""
        The app keeps running on its old grants, and approval is asked for the new grant.
    """)
    tester.check("""
        The app is listed in Updates; Update and Update All work; the installed app is told a newer
        version was published.
    """)
    tester.check("""
        The CLI updates like the Update button and prints result counts; --source updates from that
        folder; with no gateway it is refused and nothing changes.
    """)
    tester.check("""
        The matching zip installs disabled with nothing registered until trusted; the mismatch and
        the undeclared cron are refused; a local-app trust grant does not admit it.
    """)
    tester.check("The preview lists the effects, and uninstall stops the hooks.")
    tester.check("""
        The reinstall gives a fresh conversation; the backend was stopped; the dashboard stays
        responsive.
    """)
    tester.check("data/ is kept by default and removed with --purge-data.")
    tester.check("The running backend stops at once.")
    tester.check("The POST is refused with 403 owner_only; GET still works.")
    tester.check("""
        Apps appear after refresh, the SSH registry works with the ssh-agent, and the mismatched
        repo is refused.
    """)
    tester.check("A specific authentication reason is shown.")
    tester.check("Apps from the private repo show their art and install.")

    tester.look_for("Any grant that appears without a dialog.")
