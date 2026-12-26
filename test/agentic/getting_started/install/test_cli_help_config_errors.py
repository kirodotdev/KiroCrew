"""Story install-cli-help-config-errors, for an AI tester. It has no gate, so it only reports. ../../README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic


@agentic.story(
    priority="P0",
    sign_in="builder_id",
    operator_steps=["Approve the sign-in with the test identity, if `kirocrew chat` asks for one."],
    known_issues="""
        #5159 #5908 #8773 #21881 #26247 #29660 #26762 #10219 #9737 #2621 #8906 #16942 #25036 #21794
        #25120 #26055 #26012 #25277 #20491 #23546 #1787 #7211
    """,
)
@agentic.machines("ubuntu-24.04-server", "windows-11")
@agentic.budget(minutes=40)
@agentic.variant(
    "powershell-list-value",
    change="""
        In Windows PowerShell 5.1 run `kirocrew config set agent.apps_trusted [a,b]` with the list
        unquoted, the way a Linux guide shows it. It must be refused with a message that says how to
        quote the list for PowerShell, and the existing list in config.json must be unchanged. Then
        run the same command with the quoting it suggests and check the list is stored as two
        entries.
    """,
    machines=["windows-11"],
    known_issues="#16942",
)
@agentic.variant(
    "version-from-git-checkout",
    change="""
        Kiro Crew comes from a clone of the repository built with the README's "Build from source"
        steps. Run `time kirocrew --version`. It must be as fast as for an installed copy, and it
        must say it is a source checkout (for example with the revision), not only a bare version
        number.
    """,
    machines=["ubuntu-24.04-server"],
    known_issues="#8773 #21881",
)
def test_install_cli_help_config_errors(tester):
    """Find commands with --help, change settings with config set, and read the errors

    As someone who drives Kiro Crew from a terminal, I want the help text, the `config set` command,
    `kirocrew chat` and the error exit codes to behave the way they read, so that I can script and
    trust the commands without opening the source.
    """
    tester.play("""
        Run `kirocrew --help` and read it from top to bottom. Then run `kirocrew --help | grep -i -E
        "suppress|mcp-"`.
    """)
    tester.play("Run `time kirocrew --version`, and note what it prints.")
    tester.play("""
        Run `kirocrew run --help`, look for a port option, then run `kirocrew run --port 1` and read
        what happens (Ctrl+C if it keeps running).
    """)
    tester.play("""
        Run `kirocrew app` and `kirocrew agent` with nothing after them and `echo $?` after each.
        Then run `kirocrew security verify` and `echo $?`; make the one thing it reports wrong (for
        example `chmod 644` on the signing key it names) and run it again with `echo $?`. Then set
        the mode back.
    """)
    tester.play("""
        With the gateway running, run `kirocrew config set dashboard.terminal.completion.enabled
        false` and `echo $?`.
    """)
    tester.play("""
        Open Settings in the dashboard in a browser. Within a few seconds of each change below, look
        at whether the page shows it without a reload or a restart. Run `kirocrew config set
        dashboard.terminal.completion.enabled true`. Open config.json in your editor, change one
        other value and save. Then do both at the same moment: save an editor change to one value
        while flipping a different switch in Settings. Finally compare the `meta` block at the end
        of config.json with what it was at the start.
    """)
    tester.play("""
        Run `kirocrew config set session.pool_size two`, then restart the gateway and open the
        dashboard.
    """)
    tester.play("""
        Run `kirocrew config set --local bogus.key 1`. Set an allowed-users list for Slack
        (`kirocrew config set --help` shows the form), then run `kirocrew config set --local slack
        '{"x":1}'` and read stderr.
    """)
    tester.play("""
        Run each of these and `echo $?` after it: `kirocrew memory retired --limit -1`, `kirocrew
        policy explain bad.scope`, and, inside a brand-new empty folder, `kirocrew snapshot list`
        followed by `ls -la`.
    """)
    tester.play("""
        In the dashboard, make or pick a crew member that has its own agent (Settings → Agents). In
        a terminal run `kirocrew chat --agent <that member's name>` and send "Say hello."
    """)
    tester.play("""
        Run `kirocrew chat` and ask "Create a file called hello.txt in the current folder." When it
        asks permission, answer `y`. Ask again for another file and answer `n`. Ask a third time and
        answer `t`. Leave with Ctrl+C.
    """)
    tester.play("""
        Run `LANG=C kirocrew setup` on a machine that has not run setup, press Enter at every
        question, and read what it says. Then run `LANG=C kirocrew setup < /dev/null`.
    """)

    tester.check("""
        `kirocrew --help` groups commands under headings with "Start here" listing the gateway,
        service and doctor commands. The text `==SUPPRESS==` appears nowhere, and no internal `mcp-`
        command is listed.
    """)
    tester.check("""
        `kirocrew --version` answers in about a second and prints the version of the installed
        program.
    """)
    tester.check("""
        `kirocrew run --help` has no `--port` option, yet `kirocrew run --port 1` is accepted (it
        does not say "unrecognized arguments").
    """)
    tester.check("""
        `kirocrew app` and `kirocrew agent` with no sub-action print usage that lists the
        sub-actions and exit 2. `kirocrew security verify` exits 0 when all is well and 1 after the
        change, naming what is wrong.
    """)
    tester.check("""
        `kirocrew config set dashboard.terminal.completion.enabled false` exits 0 and prints the new
        value.
    """)
    tester.check("""
        Each change (the CLI one, the editor one) shows in Settings within about 2 seconds with no
        gateway restart. The two simultaneous edits both survive in config.json, and the `meta`
        block is still there.
    """)
    tester.check("""
        `session.pool_size two` is refused with a message naming the field and the type it wants, or
        is replaced by the default with a note. In both cases the gateway starts and the dashboard
        opens.
    """)
    tester.check("""
        `--local bogus.key` is refused as an unknown key. The `--local slack` command says on stderr
        that it dropped `slack.allowed_users`.
    """)
    tester.check("""
        The bad `--limit` exits 2 with usage. `policy explain bad.scope` prints its error on stderr
        and exits 1. `snapshot list` is refused with a hint to use `kirocrew snapshot --list`, exits
        non-zero, and writes nothing in the empty folder.
    """)
    tester.check("""
        `kirocrew chat --agent <member>` starts that member's agent, and the reply comes from it,
        not from the default agent.
    """)
    tester.check("""
        `y` runs the action, `n` refuses it, and `t` refuses it with a notice that says what `t`
        did. Ctrl+C leaves the chat with no traceback.
    """)
    tester.check("""
        Under `LANG=C` the setup prompts do not crash. An end of input is treated as "no answer",
        and setup says what it skipped and how to finish later.
    """)

    tester.look_for("Whether the help text names the command that opens the dashboard.")
    tester.look_for("Whether `config set` prints anything different when the gateway is stopped.")
    tester.look_for("Whether the error text for a bad value ever contains a Python class name.")
