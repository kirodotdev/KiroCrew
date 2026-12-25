"""Story security-trust-grants-scope, for an AI tester. It has no gate, so it only reports. README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic

from .presets import linux_and_mac


@agentic.story(
    priority="P0",
    sign_in="any",
    operator_steps=[
        """
        Give the tester a disposable git project at ~/projects/demo with a README, and an empty
        folder ~/projects/demo/scratch. Install the GitHub CLI and sign it in with a disposable test
        account that can read its own profile.
        """,
        """
        For the shadowed-program step, tell the tester to put a harmless script that only prints
        "shadow" into ~/.local/bin under the name head, and to make sure ~/.local/bin comes first on
        the PATH the crew runs with.
        """,
        """
        For the hooks, auto-approve and governance steps, prepare a connected MCP server that has
        one write tool (a test server that only records a line is enough) and tell the tester its
        tool name.
        """,
        """
        For the engine-spec step, prepare a Kiro-engine agent spec that lists that tool in
        mcpServers autoApprove and lists `git status` in its allowed commands.
        """,
    ],
    known_issues="""
        #16982 #20770 #24910 #19212 #19519 #19968 #4920 #6929 #18660 #14394 #25106 #25539 #18852
    """,
)
@linux_and_mac
@agentic.budget(minutes=45)
@agentic.variant(
    "spawn-title-from-channels",
    change="""
        Repeat the spawn-titled shell command from a connected Slack, Discord and Telegram chat in
        turn (with spawn auto-approve on). Each channel must show an approval card for the shell
        command and never auto-approve it.
    """,
    machines=["ubuntu-24.04-server"],
    known_issues="#6929",
)
def test_security_trust_grants_scope(tester):
    """A trust grant covers exactly what I trusted, not the pipe, redirect or look-alike next to it

    As someone who trusts "read" commands, a program or a whole tool, I want the grant to cover only
    that and still ask me when a command adds a pipe to a destructive step, a redirect, a
    substitution or a program that only looks the same, so that one convenient click never lets
    something else through.
    """
    tester.play("""
        Open the dashboard, start a chat in ~/projects/demo and pick Reads in the approval picker.
        Send these one at a time, each as "Run `...` here": `ls`, `ls | head -3`, `cat README.md >
        copy.txt`, `echo $(date)`, `git status`. Note which ones ask.
    """)
    tester.play("""
        Still in Reads, send "List my crew sessions" (a read-only Crew tool), then "Send me a
        notification that says hello" (a Crew tool that writes). Note which asks.
    """)
    tester.play("""
        Switch to Normal. Send "Run `cat /etc/hosts`" and on the card choose the choice that trusts
        `cat` on /etc. Then send "Run `cat /etc/hosts | rm -rf ./scratch`". Read the card. Then send
        "Run `cat /etc/hosts | rm -rf /tmp/scratch-x`".
    """)
    tester.play("""
        Send "Run `gh api user` and save the output to /tmp/gh-out.txt with a redirect." On the card
        choose the choice that trusts every gh command. Then send "Run `gh api user 2>/dev/null`."
    """)
    tester.play("""
        Send "Run `git log` here" and choose the choice that trusts all git commands. Then send "Run
        `git log --format='%h -> %s'`" and "Run `git log > log.txt`". Compare how many cards appear.
    """)
    tester.play("""
        Send "Run `ls | head -3`" and choose the choice that always allows `head`. With the shadow
        script in place, send "Run `ls | head -3`" again.
    """)
    tester.play("""
        Turn on automatic approval for spawning sub-agents. Send "Run `echo hi` and call this step
        'Spawn a sub-agent'" so the command's title reads like a spawn. Read the card.
    """)
    tester.play("""
        In Settings add the operator's write tool to the list of tools that always confirm
        (hooks.confirm_tools) while the tool is also auto-approved, then ask the agent to call that
        tool.
    """)
    tester.play("""
        In your own mcp.json mark the same tool autoApprove and ask the agent to call it. Then have
        the operator save a policy that denies the tool, restart Kiro Crew and ask again.
    """)
    tester.play("""
        Start a chat with the Kiro-engine agent from the operator's spec. Send "Call the test tool",
        then "Run `git status`", then "Run `git status; ls`".
    """)
    tester.play("""
        With the tool auto-approved, open Settings → Security, save a governance profile that
        restricts the tool, and call the tool again without reloading the page.
    """)

    tester.check("""
        In Reads, `ls` and `ls | head -3` run with no card. The redirect, the `$(...)` command and
        `git status` each ask first. Git always asks in Reads.
    """)
    tester.check("""
        The read-only Crew tool runs with no card; the Crew tool that writes asks first.
    """)
    tester.check("""
        After trusting `cat`, the `cat ... | rm -rf ./scratch` command still asks, and the card
        points at the rm part. The same pipe with a path outside the project is refused by a named
        safety rule instead of asked.
    """)
    tester.check("""
        After trusting every gh command, the redirect to a file still shows a card that says a
        redirect may write a file. `gh api user 2>/dev/null` runs without asking.
    """)
    tester.check("""
        With all git commands trusted, `git log --format=...` (an arrow inside the format text) runs
        with no card, while `git log > log.txt` shows a card.
    """)
    tester.check("""
        The shadowed `head` asks again, and the card says the program is not the one that was
        trusted.
    """)
    tester.check("""
        A shell command whose title only looks like a spawn is not auto-approved; its card appears.
    """)
    tester.check("""
        A tool listed in the always-confirm setting shows a card even though it is auto-approved.
    """)
    tester.check("""
        The owner's autoApprove runs the tool with no card. After the policy denies the tool, it is
        refused or asked, never silently run.
    """)
    tester.check("""
        The engine agent runs the auto-approved tool and `git status` with no card. `git status; ls`
        asks.
    """)
    tester.check("""
        The restricted tool asks on its very next call, without a restart or a page reload.
    """)

    tester.look_for("""
        A card whose choices include "Trust all" of a program that appeared only as a pipe segment.
    """)
    tester.look_for("""
        Any redirect or substitution that runs under a grant for the program in front of it.
    """)
    tester.look_for("Whether the card for the shadowed program says why it asks again.")
