"""Story cron-apps-manifest-and-import, for an AI tester. It has no gate, so it only reports. README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic

from .presets import linux


@agentic.story(
    priority="P1",
    sign_in="idc",
    preconditions={"kiro_cli": "signed-in"},
    known_issues="#313 #19231 #16072 #13442 #13788 #2695 #22612 #24830 #22752 #11724 #1627",
)
@linux
@agentic.budget(minutes=40)
@agentic.variant(
    "windows-non-ascii-names",
    change="""
        On Windows, import a snapshot whose crons.json has jobs named with non-ASCII letters (for
        example an accented name and a Chinese name). After the import, both names must show exactly
        as written on the Schedule page and in `kirocrew cron list`, with no question marks or
        broken characters.
    """,
    machines=["windows-11"],
    known_issues="#12855",
)
def test_cron_apps_manifest_and_import(tester):
    """An app that ships scheduled jobs gets only the jobs it was allowed, and they stop and start
    with the app

    As a user who installs apps and imports snapshots that carry scheduled jobs, I want the jobs to
    follow the app's permissions and on/off switch and to refuse anything dangerous, so that an app
    can never run a job I did not allow, and disabling an app really stops its jobs.
    """
    tester.play("""
        Before the story, make two small test apps in ~/projects/demo-app and ~/projects/demo-app2.
        Each has an app manifest with one scheduled job that runs a script every minute. In demo-app
        the script imports a helper module that sits next to it in the same folder. Leave
        `permissions.cron` out of demo-app's manifest, and in demo-app2 add a second job with
        `enabled` set to false.
    """)
    tester.play("""
        Install demo-app from the dashboard's app library and read the message. Add
        `permissions.cron` to its manifest as the message says and install it again. Then install
        demo-app2 and look at both of its jobs on the Schedule page.
    """)
    tester.play("Wait 3 minutes. Read the history of demo-app's job on the Schedule page.")
    tester.play("""
        Disable demo-app in the dashboard, and also disable an app whose job has no cron grant. Wait
        3 minutes and look at both jobs' history.
    """)
    tester.play("""
        Enable demo-app with the app command line (`kirocrew apps enable demo-app`, or the nearest
        command `kirocrew apps --help` shows), without restarting the gateway. Wait 2 minutes and
        read the history again.
    """)
    tester.play("""
        Move one of demo-app's jobs into a Schedule folder named Apps, then press Sync on the app.
        Next edit the manifest so a job has `strict_schedule` set to the text "yes" (a string, not
        true or false) and press Sync again.
    """)
    tester.play("""
        Edit demo-app2's manifest so a job's `env` sets `KIROCREW_SECURITY_POLICY` to a permissive
        value, and sync it. Read the job's environment on the Schedule page and its next run.
    """)
    tester.play("""
        Make an archive (a zip with a crons.json file) holding two jobs, one harmless and one whose
        command reads a private key file through a shell substitution. Import it from the
        dashboard's import dialog and read the result.
    """)

    tester.check("""
        The first install is refused with a message that names the missing `permissions.cron` and
        how to add it, and it installs after the fix.
    """)
    tester.check("""
        The job marked `enabled` false is listed paused and does not run, and the other job in the
        same app is listed active.
    """)
    tester.check("""
        The script job that imports a module from its own folder runs without an import error and
        its history shows a successful run.
    """)
    tester.check("""
        After disabling an app, none of its jobs fire in the next 3 minutes, including the job that
        has no cron grant.
    """)
    tester.check("""
        After enabling the app on the command line, its jobs run again within 2 minutes with no
        gateway restart.
    """)
    tester.check("""
        After Sync, the job that was moved into the Apps folder is still in that folder.
    """)
    tester.check("""
        A non-boolean `strict_schedule` is rejected with a validation error that names the field,
        and the old job is unchanged.
    """)
    tester.check("""
        A manifest cron's `KIROCREW_SECURITY_POLICY` is stripped or the job is refused, and the job
        never runs with a weakened policy.
    """)
    tester.check("""
        The imported harmless job is created, and the job with the dangerous command is refused with
        a reason.
    """)

    tester.look_for("""
        Whether the refusal message names the exact permission name and the file to edit.
    """)
    tester.look_for("Whether any stale job remains on the Schedule page after the app is removed.")
