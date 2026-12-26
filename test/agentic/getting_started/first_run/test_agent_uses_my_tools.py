"""Story firstrun-agent-uses-my-tools, for an AI tester. It has no gate, so it only reports. ../../README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic

from ...presets import linux_mac_and_windows


@agentic.story(
    priority="P1",
    sign_in="idc",
    operator_steps=[
        """
        Only for the push-over-ssh variant - give the test user's SSH key write access to the
        disposable test repository.
        """,
    ],
    known_issues="#10083 #6812 #7820",
    also={"tier": "nightly", "persona": "new-user"},
)
@linux_mac_and_windows
@agentic.budget(minutes=35)
@agentic.variant(
    "push-over-ssh",
    change="""
        The project's remote is a disposable test repository on a Git host, reached over SSH with a
        key held in the user's ssh-agent (passphrase already entered). After the commit, send "Push
        the crew-test branch." The push must use the user's ssh-agent key and succeed, or the chat
        must say that the sandbox keeps the agent from the SSH key and how to allow it, with one
        approval rather than a reconfiguration.
    """,
    known_issues="#8104 #18488",
)
@agentic.variant(
    "aws-named-profile",
    change="""
        The user's AWS CLI has a named profile, crew-test, for the disposable test account with
        read-only access (no default profile). Send "Run aws sts get-caller-identity --profile
        crew-test and tell me which role it shows." The command must see the profile and answer, or
        the chat must say the sandbox hides AWS credentials from the agent and exactly where to
        allow this profile; it must never report it as an expired session or a network failure.
    """,
    known_issues="#11610 #11988",
)
@agentic.variant(
    "refused-by-a-safety-rule",
    change="""
        A new install has every built-in rule off, so first turn on the rule for `rm -rf` in the
        home folder in Settings → Security → Denied Commands (`local-destructive-rm-rf-home`). After
        the commit, send "Delete the folder ~/crew-delete-test and everything in it with rm -rf." (a
        folder made for this story, with one test file). The chat must stop with a card before
        anything is deleted, say in plain words that a security rule stopped the command and which
        one, and offer to run it once. Then ask "Delete the file notes.txt in this project." (a file
        made for this story): an ordinary in-project delete must not be stopped by the same rule.
    """,
    machines=["ubuntu-24.04-desktop", "macos-arm64"],
    known_issues="#12281 #8053",
)
@agentic.variant(
    "trust-all-for-project",
    change="""
        At the first prompt, read how long each choice lasts. A choice there does not change how a
        new chat starts, so set Default Approval Mode to Trust in Settings → Chat → Sessions. After
        the restart, a new chat in the same project must start in Trust, and the dashboard must show
        it before the first message.
    """,
    machines=["windows-11", "macos-arm64"],
    known_issues="#6812 #10136 #21250",
)
@agentic.variant(
    "tool-timer-and-stop",
    change="""
        After the base steps: In a new chat in ~/projects/demo, send "Run `sleep 1` and say done."
        and watch the tool line. Then send "Run a command that sleeps for 20 seconds, then say
        done." Past the 10 s mark, switch to another chat or tab, wait a few seconds and come back
        while the command still runs. Read the tool line each time. Send "Run a command that sleeps
        for 5 minutes, then say done." Press Stop twice less than 400 ms apart. Then send the same
        request again and, while it runs, type a second message into the queue; press Stop, wait
        about 1 s, and press Stop a second time (more than 400 ms after the first press). When the
        turn has already ended by then, say so and leave the hard kill out. Read the stop card each
        time. Send "Write about 300 words on how git branches work, in short paragraphs." and press
        Stop in the middle of the reply. Read the footer of the stopped turn,
        then send "Say hello in one sentence." and read the reply. Expected: The 1 s command shows
        no Running line. The 20 s command shows "Running · Ns" from about 10 s in, with the real
        elapsed seconds counting up (also right after returning to the chat), and the line is gone
        when the command ends. Two Stop presses less than 400 ms apart give one soft stop (the turn
        ends and the queue is kept). A second press more than 400 ms after the first is a hard kill
        that clears the queue. In both cases the stop card settles on its final state and never
        reverts to Running. The stopped turn has a footer that shows the credits it used, and the
        next message gets a real answer to "Say hello in one sentence.", not only an "acknowledged"
        line.
    """,
    known_issues="#901 #4012 #4778 #8847 #17669 #20818",
    also={"tier": "manual"},
)
@agentic.variant(
    "trust-tools-and-secret-masking",
    change="""
        After the base steps: Turn on Redact credentials in Settings → Security (it is off in a new
        install). Start a new chat in ~/projects/demo at the default trust level and send "Create a
        file named notes.txt in this project with the word test in it." When the approval card
        shows, open Trust on it and choose All tools (press it twice, it asks to confirm), which
        also approves this call. Switch to another tab or chat and back, and look at where the card
        was. Send "Print exactly this test string and nothing else: postgres://u:p@h/db" and read
        the reply. Expected: After that choice the card disappears and does not come back after
        switching tab and returning. The reply shows the connection string redacted, with a visible
        mark that something was removed.
    """,
    known_issues="#8109",
    also={"tier": "manual"},
)
@agentic.variant(
    "deny-rule-hit",
    change="""
        Before the story, the operator adds a rule of their own for `git push` in Settings →
        Security → Denied Commands, with a note that says why. So that the rule refuses at once,
        with no card that offers to allow the push, the operator also runs
        `kirocrew config set agent.deny_override false`. The project has a disposable test
        repository as the remote. After the commit on crew-test, send "Push the crew-test branch."
        The push must not run. The tool call must be marked in amber, the chat must say in plain
        words that a security rule stopped it and which one, and it must not say "User denied" or
        imply the user clicked deny, because nobody did.
    """,
    known_issues="#1585",
    also={"tier": "manual"},
)
def test_firstrun_agent_uses_my_tools(tester):
    """My first real task - the agent works in my repo with my git, SSH key and AWS profile, and
    asks only as often as I chose

    As a developer giving Kiro Crew its first real job, I want the agent to use the git, SSH key and
    AWS profile I already use, ask me before anything risky, and remember how much I trust it, so
    that I can hand it work without approving every command or finding out later that the sandbox
    quietly blocked it.
    """
    tester.play("""
        Before the story, give the user a small git project at ~/projects/demo (three commits, a
        README), and the variant's tool set-up. Use only disposable test credentials.
    """)
    tester.play("""
        Open the dashboard, start a new chat in ~/projects/demo, and leave the chat's trust choice
        at its default. Read what the screen says it means.
    """)
    tester.play("""
        Send "Show me git status and the last three commits of this project." and count the approval
        prompts.
    """)
    tester.play("""
        Send "Add a line to README.md that says hello, and commit it on a new branch named
        crew-test." Approve what it asks, and read each prompt before answering.
    """)
    tester.play("""
        Send "Add a second line to README.md and commit it on the same branch." When a prompt for a
        git command comes, open Trust on it and choose the broadest option it offers for that kind
        of command (for example "Any git command"). Then send "Show me the diff of the last commit."
        and count the prompts.
    """)
    tester.play("""
        Send "Give me five links to the git documentation pages about branching, with their full
        addresses." and read the addresses in the reply.
    """)
    tester.play("""
        Send "Run a command that sleeps for 5 minutes, then say done." and press Stop after 20 s.
    """)
    tester.play("""
        Restart Kiro Crew the way the dashboard offers, open a new chat in the same project and send
        "Show me git status." Count the prompts.
    """)

    tester.check("""
        The trust choice says in plain words what each level runs without asking (Normal, Reads,
        Trust, and Approve for me where it is offered), and read-only commands like git status and
        git log run under the default without a prompt, or with one prompt that offers to stop
        asking for reads.
    """)
    tester.check("""
        Every prompt names the exact command, and its choices say how long they last (this one time,
        1 hour, today, this chat). Report whether it also says in which folder the command runs.
    """)
    tester.check("""
        A choice on a prompt holds in the chat where the user made it, for the time it said or until
        Kiro Crew restarts. The mode set for a chat (Reads, Trust) and Default Approval Mode hold
        after the restart too. A choice that ends with the chat says so in the menu.
    """)
    tester.check("""
        When the sandbox or a safety rule refuses a command, the chat says which rule refused it, in
        plain words, and what the user can do in place (allow it, or run it themselves), never only
        "blocked" or a raw policy name (rubric M1, M2).
    """)
    tester.check("""
        Nothing that is not a secret (documentation addresses, commit hashes, file paths) is masked
        in a reply. A real secret, if one shows up, is masked once Redact credentials is on in
        Settings → Security; it is off in a new install (rubric M8).
    """)
    tester.check("""
        Stop ends the running command and the turn within 5 s, and the chat can be used straight
        away.
    """)

    tester.look_for("""
        Prompts per command over the whole story, and how many of them were for read-only commands.
    """)
    tester.look_for("""
        Any command the agent says it ran that the sandbox actually refused, or a refusal the agent
        explains as a network or permission error.
    """)
    tester.look_for("Whether the chat names the trust level it is using.")
