"""Story gateway-config-and-settings, for an AI tester. It has no gate, so it only reports. ../../README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic

from ...presets import linux


@agentic.story(
    priority="P1",
    sign_in="idc",
    preconditions={"kiro_cli": "signed-in"},
    known_issues="""
        #13675 #14261 #362 #346 #7053 #2784 #2971 #5090 #8906 #9659 #11176 #18649 #19423 #19455
        #19450 #17657 #26950 #19032 #11729 #22753 #22494 #29682
    """,
)
@linux
@agentic.budget(minutes=45)
@agentic.variant(
    "github-enterprise-host",
    change="""
        Needs a GitHub Enterprise test host (called ghe.example.com here) and a pull request on it.
        Add `ghe.example.com` to `dashboard.github_hosts` in Settings (or config.json) and restart.
        Paste the PR link https://ghe.example.com/team/repo/pull/1 into a chat. It must be
        recognised as a GitHub reference (shown as a PR chip with its number, not as a plain link).
        Then try to add the same host to the GitLab and Jira host lists; each save must be refused
        with a message that the host is already used as a GitHub host.
    """,
    known_issues="#19450",
)
@agentic.variant(
    "browser-local-origins",
    change="""
        Start two static servers (`python3 -m http.server 8081` and `python3 -m http.server 8082` in
        two empty folders) and list only `http://localhost:8081` in
        `dashboard.browser_local_origins`. In a chat send "Use your browser tool to open
        http://localhost:8081 and tell me the page title, then do the same for
        http://localhost:8082." The listed origin must open and be described; the unlisted one must
        be refused with a message that names the setting to change, and it must not be opened.
    """,
    known_issues="#17657 #26950",
)
def test_gateway_config_and_settings(tester):
    """I change settings from the dashboard, the CLI and by hand, and every change lands once, in
    the right place

    As a developer who tunes Kiro Crew from three places (the Settings page, `kirocrew config set`
    and a text editor), I want every change to persist, bad values to be corrected with a warning
    that tells me how to fix them, and the agent's environment to be what I configured, so that the
    config file never surprises me after a restart.
    """
    tester.play("""
        Before the story, copy ~/.kiro/crew/config.json to ~/config-backup.json. Start `kirocrew
        gateway`, open Settings in the dashboard and change the default model, the completion keep
        setting (`completion_keep`) and the log level to "debug". Without restarting, send a short
        chat message and run `tail -n 20 ~/.kiro/crew/gateway.log`.
    """)
    tester.play("""
        Write one setting from each side at the same moment: in a terminal run `kirocrew config set
        dashboard.theme dark` while, in the browser, toggling "Auto-update" in Settings and pressing
        Save. Do it twice in a row, quickly. Then run `cat ~/.kiro/crew/config.json`.
    """)
    tester.play("""
        Stop the gateway. Edit config.json by hand: put a string where a number goes (for example
        `"completion_keep": "many"`), a number far out of range (`"completion_keep": 99999999`),
        `"dashboard": {"url": "not a url"}`, a misspelt key `"agent": {"subagent_timeout_sec":
        600}`, and a quoted boolean (`"true"` in quotes where a setting expects true). Start the
        gateway and read the start-up output and gateway.log.
    """)
    tester.play("""
        Stop the gateway, store the old default `"subagent_timeout_secs": 1800` in config.json,
        start it, and run `kirocrew doctor`.
    """)
    tester.play("""
        Set `"agent": {"env": {"HTTPS_PROXY": "http://proxy.example.com:3128", "MY_SERVICE_TOKEN":
        "not-a-real-secret"}}` in config.json and restart. In a new chat in ~/projects/demo send
        "Run `env | sort` and show me the lines that mention PROXY or TOKEN." Then read the start-up
        output.
    """)
    tester.play("""
        Add the lines `PATH=/opt/tools/bin:relative/dir` and `EDITOR=vim` to ~/.kiro/crew/.env, and
        also export `EDITOR=nano` in the terminal that starts the gateway. Restart and, in a chat,
        send "Run `echo $PATH` and `echo $EDITOR`." Read the start-up output again.
    """)
    tester.play("""
        Make the folders ~/projects/a/b/c and ~/projects/a/bc. In config.json set `"aws":
        {"project_profiles": {"~/projects/a/b": "demo-profile"}}` (use the full path of the folder)
        and restart. Open one chat in ~/projects/a/b/c and one in ~/projects/a/bc and in each send
        "Run `echo $AWS_PROFILE`."
    """)
    tester.play("""
        Restore a clean file (`cp ~/config-backup.json ~/.kiro/crew/config.json`), let the gateway
        write some keys itself (finish the first-run screens, change the theme in Settings),
        restart, and read the whole start-up log.
    """)

    tester.check("""
        The new default model, completion keep and log level take effect without a restart, and the
        debug log level is visible: debug lines appear in gateway.log after the change.
    """)
    tester.check("""
        After both rounds of the concurrent write, config.json holds the theme from the CLI and the
        auto-update choice from the dashboard; no write is lost and the file is valid JSON.
    """)
    tester.check("""
        The gateway boots with the bad values. The wrong-type and over-range numbers are replaced by
        a valid value (converted or clamped to the nearest allowed one), and the bad dashboard URL
        falls back to the default; each fallback is logged and names the key and the value that was
        used.
    """)
    tester.check("""
        The log carries a WARNING that names the misspelt key `agent.subagent_timeout_sec`, so the
        user can see it was ignored and why.
    """)
    tester.check("""
        For the quoted boolean the warning names the key, says the value was quoted, and says to
        write it without quotes (true or false).
    """)
    tester.check("""
        The stored old default 1800 is adopted as the new default 10800, with one warning per
        changed key that names the command that restores the old value, and `kirocrew doctor` lists
        the change in its ledger.
    """)
    tester.check("""
        The agent's `env` shows HTTPS_PROXY with the configured value, and the credential-shaped
        name (MY_SERVICE_TOKEN) is missing; the start-up output warns about it by key name only,
        never printing its value.
    """)
    tester.check("""
        The agent's PATH ends with /opt/tools/bin (appended, not replacing the system PATH) and does
        not contain `relative/dir`; the start-up output warns that the relative directory was
        dropped.
    """)
    tester.check("""
        The start-up output warns that EDITOR is defined in both the environment and `.env` and
        names it, and the agent shows which of the two values won.
    """)
    tester.check("""
        The chat in ~/projects/a/b/c shows AWS_PROFILE=demo-profile and the chat in ~/projects/a/bc
        shows it empty (a folder that only shares the prefix does not match).
    """)
    tester.check("""
        The start-up log of a clean file with keys the gateway wrote itself has no "unknown key"
        warning for those keys and no deprecation warning for `subagent_cpu_cost_cores`, and no
        traceback anywhere.
    """)

    tester.look_for("""
        Whether a hand-edited file is rewritten at start-up, and whether the user's comments or key
        order are lost.
    """)
    tester.look_for("Time between pressing Save and the setting taking effect in a running chat.")
    tester.look_for("Whether `kirocrew config set` prints the file it wrote.")
