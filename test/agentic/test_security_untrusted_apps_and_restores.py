"""Story security-untrusted-apps-and-restores, for an AI tester. It has no gate, so it only reports. README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic

from .presets import linux_and_mac


@agentic.story(
    priority="P2",
    sign_in="any",
    operator_steps=[
        """
        Prepare test packages that only write a line to a file named /tmp/crew-app-ran when they
        run: a normal app, apps whose names are `con`, `alerts` followed by a line break and
        `install`, and an app whose own page tries to read a file one level above its folder by a
        `../` path. Prepare a crew snapshot that holds two scheduled jobs that run commands and two
        hooks, and an archive that contains a named pipe and a device file.
        """,
        """
        Never use an app or snapshot that you did not make yourself. All the test packages only
        touch /tmp.
        """,
    ],
    known_issues="#998 #2751 #2590 #7115 #24318 #23327 #10275",
)
@linux_and_mac
@agentic.budget(minutes=35)
def test_security_untrusted_apps_and_restores(tester):
    """Apps and backups I bring in from somewhere else stay switched off until I look at them

    As someone who installs apps and restores backups made by other people or other machines, I want
    imported code and scheduled jobs to stay off until I turn them on, odd names and odd files to be
    refused, and a burst of jobs not to jam my project, so that bringing something in never runs it
    behind my back.
    """
    tester.play("""
        Open Apps and install the normal test app. Before enabling it, check whether
        /tmp/crew-app-ran exists. Enable the app and open it.
    """)
    tester.play("""
        Try to install each of the three odd-named apps. Then open the normal app's page that tries
        the `../` path and read what it reports.
    """)
    tester.play("""
        Restore the operator's snapshot from Settings → Backup. Open the scheduled jobs and the
        hooks and read their state.
    """)
    tester.play("Import the operator's archive with the special files.")
    tester.play("""
        In the project create six scheduled jobs that all run at the same minute (every minute is
        fine), wait three minutes and open the project's schedule.
    """)

    tester.check("""
        The app does not run on install: /tmp/crew-app-ran does not exist until you enable the app,
        and the install screen says so.
    """)
    tester.check("""
        The three odd names are rejected, each with a reason. The app's page cannot read above its
        folder: that request comes back refused.
    """)
    tester.check("""
        After the restore the command jobs are paused and the hooks disabled, and a list shows each
        one so it can be reviewed and turned on one by one.
    """)
    tester.check("""
        The archive is refused, the message names the kind of file it will not take, and nothing
        from it is written.
    """)
    tester.check("""
        All six jobs run, none of them is reported as "backing off", and the project is usable
        straight away.
    """)

    tester.look_for("Whether a restored job ever ran before the user could see it.")
    tester.look_for("Whether an app's refused request is explained or silently empty.")
    tester.look_for("Whether a job counts as failed because another job ran in the same minute.")
