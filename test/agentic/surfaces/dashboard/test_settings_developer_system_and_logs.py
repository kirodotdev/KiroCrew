"""Story settings-developer-system-and-logs, for an AI tester. It has no gate, so it only reports. ../../README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic

from ...presets import linux_mac_and_windows


@agentic.story(
    priority="P1",
    sign_in="builder_id",
    operator_steps=[
        "For the last step, use a test account that has no credits left.",
        """
        For the sleep step, allow the test machine to sleep after a short idle time, and wake it by
        hand if it does sleep.
        """,
        """
        Before the pinned-model step, pin the default model in the data home's config.local.json
        file, so a dashboard change to it must be refused.
        """,
        """
        Before the last step, create the enterprise policy file that locks one setting, following
        the admin guide, and restart the gateway.
        """,
    ],
    known_issues="""
        #719 #1784 #2651 #3365 #6884 #7091 #7134 #8699 #8941 #9439 #10405 #13389 #16031 #17284
        #19659 #21007 #23703 #24370 #25936 #26216 #26488 #27449 #27563 #28901 #29928
    """,
)
@linux_mac_and_windows
@agentic.budget(minutes=60)
@agentic.variant(
    "macos-system-page",
    change="""
        On a Mac, open Settings → Developer → System, then Disk → Storage and Services. Open the
        page and wait. The page must not freeze, the memory figure must be close to what Activity
        Monitor shows, and the rows must be clickable. Reclaim must send files to the trash, and
        reclaiming Leaked agent runtimes must ask for confirmation first.
    """,
    machines=["macos-arm64"],
    known_issues="#2146 #1742 #2032 #15764",
)
@agentic.variant(
    "logs-with-wrap-and-long-lines",
    change="""
        Run the logs step while a chat is producing very long log lines. With wrap off the lines
        scroll sideways, with wrap on they fit the pane, and neither changes the order setting.
    """,
)
@agentic.variant(
    "stored-ultra-verbosity",
    change="""
        Before opening the dashboard, put the old value ultra for verbosity in the config file, as
        an older release would have stored it. Open Settings → Chat. It should read answer_only, not
        ultra and not blank, and keep that value after a reload.
    """,
)
@agentic.variant(
    "custom-data-home",
    change="""
        Run the telemetry step on an install that uses a custom data home. The setting text should
        name the right place for stored data, and the switch should still take effect without a
        restart.
    """,
    machines=["ubuntu-24.04-desktop", "macos-arm64"],
    known_issues="#2651",
)
def test_settings_developer_system_and_logs(tester):
    """Look inside my crew with the Developer tools, logs and feature previews; change chat and
    privacy settings and see them stick, or be told why not

    As someone who wants to know what my crew is doing and how it is using my machine, I want to try
    feature previews, read the logs and the telemetry charts, and keep my computer awake for long
    jobs, so that I can see problems and ask for features without leaving the dashboard. As someone
    tuning how Kiro Crew chats with me, I want each setting I change to be saved the moment I change
    it, and a clear message when something stops it from changing, so that I can trust what the
    Settings page shows.
    """
    tester.play("""
        Open Settings → Developer → Feature Previews and press Learn more. Read the dialog and look
        through it for a Dynamic Dashboard switch.
    """)
    tester.play("""
        In Feature Previews, leave Explore off and look for an Explore pill. Then turn Explore on
        and open it.
    """)
    tester.play("""
        Open the Logs viewer. Switch line wrap on and off, switch the order, and watch the first
        moments after the page connects.
    """)
    tester.play("""
        Open the Telemetry page. Change tab and the group-by choice, then reload. Pick 7 days, then
        enter a custom range longer than 90 days.
    """)
    tester.play("""
        In the desktop app, turn Prevent sleep on and start a task that runs for a long time. Leave
        the machine alone for longer than its sleep timeout.
    """)
    tester.play("Press Request a Feature with an account that has no credits.")
    tester.play("""
        On a fresh profile that has never had its chat settings touched, open Settings → Chat and
        read the response verbosity setting.
    """)
    tester.play("""
        Change two pickers on the Chat tab one right after the other, as fast as you can, for
        example the default model and the verbosity. Reload the page and read both again.
    """)
    tester.play("""
        Still in Settings → Chat, try to change the default model that the operator pinned.
    """)
    tester.play("""
        Open Settings → Chat → Messages and switch Side-by-side diffs off. Then open Settings →
        Display and look for a diff toggle there. Ask the agent to edit a small file and open the
        change in the chat.
    """)
    tester.play("""
        Open Settings → Privacy and turn telemetry off. Without restarting anything, send "Say
        hello." in a chat. Then turn telemetry back on and send the message again.
    """)
    tester.play("""
        Open Settings → Chat → Side panel and turn Keep open on. Switch between two chats, one of
        them in a git project, then start a normal chat and a chat in Ultra Mode.
    """)
    tester.play("Open Settings and find the setting the policy locks. Try to change it.")

    tester.check("""
        Learn more opens a dialog with a real screen capture of the feature, and no Dynamic
        Dashboard switch is listed.
    """)
    tester.check("""
        With Explore off there is no Explore pill and no sheet. With it on, the Explore panel shows
        Try today and a progress ring, and the feature videos appear only there.
    """)
    tester.check("""
        Wrap and order switches change the view at once, and lines start to stream on the first
        connect without a reload.
    """)
    tester.check("""
        The Telemetry page shows the same view after a reload. Changing the group-by relabels and
        refetches, and a custom range longer than 90 days is cut back to 90.
    """)
    tester.check("""
        The machine stays awake while the long task runs, and the task is still running when you
        come back.
    """)
    tester.check("An issue form opens and the seed prompt is not shown in it.")
    tester.check("On a fresh install the response verbosity reads answer_only.")
    tester.check("""
        Both pickers keep the value chosen last, straight away and after a reload. Neither one snaps
        back.
    """)
    tester.check("""
        The refusal names config.local.json as the reason, and the model still shows its old value
        afterwards.
    """)
    tester.check("""
        The plain-diffs toggle sits in Chat → Messages and not in Display. With it off, the chat
        shows unified diffs and no side-by-side view.
    """)
    tester.check("""
        The telemetry switch takes effect without a restart, and the reply to "Say hello." still
        arrives both times.
    """)
    tester.check("""
        With Keep open on, the side panel opens when you switch chats. A normal chat shows the
        Changes tab and a chat in Ultra Mode shows the Board tab.
    """)
    tester.check("The policy-locked setting shows a lock mark, cannot be edited, and says why.")

    tester.look_for("A Learn more dialog with only text or a broken image.")
    tester.look_for("Log lines that appear only after pressing refresh.")
    tester.look_for("A machine that went to sleep with Prevent sleep on.")
    tester.look_for("A picker that shows the new value for a moment and then flips back.")
    tester.look_for("A restart note beside a setting that applies live.")
    tester.look_for('A refusal that says only "failed" and not which file pinned the value.')
