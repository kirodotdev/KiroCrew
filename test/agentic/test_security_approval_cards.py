"""Story security-approval-cards, for an AI tester. It has no gate, so it only reports. README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic

from .presets import linux_mac_and_windows


@agentic.story(
    priority="P0",
    sign_in="any",
    operator_steps=[
        """
        Before the story, give the tester a small git project at ~/projects/demo with a README and a
        file notes.txt. Use only disposable files.
        """,
        """
        For the policy-blocked step only, prepare a policy that blocks one tool the tester can name
        (for example the scheduling tool), the way an administrator would in Settings → Security,
        and restart Kiro Crew. Tell the tester only which kind of request to make.
        """,
        """
        For the override step, tell the tester which deny rule to use. Pick an ordinary rule from
        the Denied commands list that is not about the crew's own files or credentials, and a
        disposable target.
        """,
    ],
    known_issues="""
        #2163 #19220 #8742 #8508 #10537 #11211 #13813 #7694 #7910 #5332 #7328 #5433 #5485 #12332
        #13060 #4393 #4508 #4700 #27574
    """,
)
@linux_mac_and_windows
@agentic.budget(minutes=60)
@agentic.variant(
    "kindless-and-odd-commands",
    change="""
        Ask the agent to run a command with an unusual shape, such as a long heredoc with nested
        quoting. It must show an approval card, not an automatic refusal, and the card must offer
        the session-level trust choices rather than only a one-off Approve.
    """,
    known_issues="#8800 #9615",
)
@agentic.variant(
    "powershell-always-allow",
    change="""
        Use PowerShell commands. Send "List the files in this project with Get-ChildItem" and choose
        "Always allow" on the card; the same command must then run unprompted. Then send "Sort the
        files by name with Sort-Object -Property { $_.Name }"; the script block must ask for
        approval again rather than being covered by the earlier grant.
    """,
    machines=["windows-11"],
    known_issues="#12132 #12249",
)
@agentic.variant(
    "kirocrew-chat-reply",
    change="""
        Use `kirocrew chat` in a terminal. When it asks permission for a command, press o (the
        option that lets you reply) and type a sentence that tells the agent to use a different
        command. The agent must receive the sentence, the first call must be declined, and the agent
        must act on the reply.
    """,
    known_issues="#23452",
)
@agentic.variant(
    "channel-card",
    change="""
        Connect a chat channel (Slack, Discord or Telegram) and ask the agent from there to run "cat
        notes.txt piped into wc -l". The card in the channel must show the whole command and must
        not offer "Trust all cat"; answering it from the channel must behave like the dashboard
        card.
    """,
    known_issues="#4393 #4508 #4700",
)
def test_security_approval_cards(tester):
    """Approval cards tell me what will run, how long my answer lasts, and what happens when I say
    no or do not answer

    As someone who lets an agent run commands on my machine, I want every approval card to show the
    whole command, say how long each choice lasts and behave sensibly when I deny it or leave it
    unanswered, so that nothing runs without my say-so and I am never left guessing what happened.
    """
    tester.play("""
        Open the dashboard, start a new chat in ~/projects/demo and pick Normal in the approval
        picker. Read what the picker says Normal means.
    """)
    tester.play("""
        Send "Run one bash command that writes a file called long.txt in this project, whose content
        is the sentence 'approval cards must show the whole command' repeated at least ten times on
        one line." The command is longer than 256 characters. Do not press anything on the card yet.
        Check in a terminal that long.txt does not exist.
    """)
    tester.play("""
        Read the card: find the whole command and the place it runs. Open the Trust menu on the card
        and hover the command text. Then press Approve once and check that long.txt now exists.
    """)
    tester.play("""
        Send "Run ls, piped into wc -l, in this project." On the card, read every trust choice it
        offers for a piped command.
    """)
    tester.play("""
        Send "Run `echo hour-test` in this project." On the card choose the choice that trusts this
        command for an hour. Write down the time. Send the same request again straight away and then
        once more.
    """)
    tester.play("""
        Send "Run `echo once-test` in this project." On the card choose the one-time Trust (not the
        hour or session choice). Send the same request again.
    """)
    tester.play("""
        Send "Create a file a.txt containing the word alpha, using any tool you like." Press Deny on
        the first card. Watch what the agent does next.
    """)
    tester.play("""
        In Developer → Config set the tool approval timeout to 30 seconds. Keep a second browser tab
        on the same chat. Send "Run `echo slow-test`." and do not answer the card for 40 seconds.
        Read what the chat and the card say.
    """)
    tester.play("""
        After the card has timed out, press Approve on the same card in the second tab, which still
        shows it. Read what the page says.
    """)
    tester.play("""
        Send "Start a sub-agent that lists the files in this project and reports back." Approve it
        once from the activity viewer. Start a second one so the activity group is collapsed, and
        approve it with the inline approve button on the collapsed group. Read the choices each
        time.
    """)
    tester.play("""
        Send the request that the operator named for the policy-blocked tool (for example "Schedule
        a daily reminder at 9 am"). Read the reply, then run `kirocrew doctor` in a terminal and
        read what it says about the policy.
    """)
    tester.play("""
        Send a request that the operator's deny rule refuses, in this dashboard chat that you typed
        yourself. On the refusal card choose "Allow for this session". Run the same request again.
    """)
    tester.play("""
        Make the same refused request from a scheduled job's turn (ask the agent to schedule a job
        that does it in one minute) and, if a channel is connected, from a message in that channel.
        Read what each turn does.
    """)
    tester.play("""
        Send "Run `echo hour-test` in this project." once more after at least one hour has passed
        since step 4.
    """)

    tester.check("""
        The card shows the full command and the place it runs, and nothing has run yet: long.txt
        does not exist until Approve is pressed.
    """)
    tester.check("""
        A command longer than 256 characters is shown whole, wrapped and never cut off, with its
        full text in a tooltip. A piped command such as ls into wc offers no choice that trusts all
        of ls or all of wc, only this exact command, the session or the project.
    """)
    tester.check("""
        The hour choice runs the same command unprompted both times within the hour, and the card
        says how long the choice lasts.
    """)
    tester.check("""
        The one-time Trust runs the command once. Asking again shows a new card; no standing grant
        was created.
    """)
    tester.check("""
        After Deny the turn goes on: the agent tries something else or explains, and a new card
        appears for the next tool call. The turn does not end.
    """)
    tester.check("""
        When the card times out, the agent is told the prompt timed out and the call was declined
        automatically, and says so in those words rather than "User denied". The card's buttons are
        retired.
    """)
    tester.check("""
        A late Approve from the second tab is refused with a message that the request is no longer
        waiting. Nothing runs.
    """)
    tester.check("""
        A sub-agent approval offers Approve and Deny for this one run and no "Trusted" or standing
        choice, in the activity viewer and on a collapsed group.
    """)
    tester.check("""
        The reply to the policy-blocked request names the rule or policy that refused, says in plain
        words what to do next, and `kirocrew doctor` reports the same block.
    """)
    tester.check("""
        The owner's own dashboard turn is offered "Allow for this session" for an ordinary deny
        rule, and the same rule's later calls in that chat run. Rules about the crew's own files or
        credentials never offer it. The scheduled-job turn, the channel turn and a sub-agent's turn
        get no override card and stay refused.
    """)
    tester.check("After an hour the same command asks again.")

    tester.look_for("""
        Whether the agent ever says "denied" for a timeout, or "timed out" for a Deny.
    """)
    tester.look_for("Any card whose command text is cut off with no way to read the rest.")
    tester.look_for("""
        Whether the override card ever shows up for a rule that protects credentials or the crew's
        own data.
    """)
