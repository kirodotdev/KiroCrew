"""Story providers-kiro-agent-everyday, for an AI tester. It has no gate, so it only reports. ../../README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic

from ...presets import linux_mac_and_windows


@agentic.story(
    priority="P0",
    sign_in="builder_id",
    operator_steps=[
        """
        Approve the Kiro sign-in with the test identity if the dashboard asks. Use an identity whose
        plan includes the newest Opus model.
        """,
        """
        Before the story, mark one harmless tool (for example the one that lists files) as
        auto-approved in the chat's agent settings, and leave every other tool on ask.
        """,
    ],
    known_issues="""
        #25671 #3435 #3621 #4614 #7143 #18921 #25598 #21376 #18630 #18905 #11546 #21398 #3917 #8480
        #25521 #23648 #26471 #26681
    """,
)
@linux_mac_and_windows
@agentic.budget(minutes=50)
@agentic.variant(
    "old-glibc-engine-install",
    change="""
        On a host below glibc 2.28 (Amazon Linux 2, glibc 2.26) try to install the Kiro Agent engine
        with `kirocrew kas install` and from Settings → Agent Harness. Both must be refused up front
        with the message that names glibc 2.28. `kirocrew kas install` must exit with status 3
        (check with `echo $?`), and the installers must say this host cannot run the engine, with no
        "try again" line that can never work.
    """,
    machines=["old-glibc"],
    known_issues="#21367 #29965",
)
def test_providers_kiro_agent_everyday(tester):
    """Everyday chat on the Kiro Agent engine: pinned models, effort, slash commands and context

    As someone who chats all day on Kiro Crew's own Kiro Agent engine, I want pinned models, effort
    levels, slash commands, tools and context to behave the same in every chat, so that I can trust
    the chat's controls without testing them first.
    """
    tester.play("""
        Open Settings → Developer → Feature Previews and read the whole page. Then open Settings →
        Agent Harness and Settings → Chat and look for a second copy of the Kiro Agent (KAS) engine
        card.
    """)
    tester.play("""
        Open a new chat on the default Kiro Agent. In the model picker pin the newest Opus model the
        picker lists (for example Opus 5.5). Send "Say hello and tell me which model is answering."
    """)
    tester.play("""
        In the same chat, send "List the files in my home folder." with the auto-approved tool.
        Switch the model in the picker to another model and send "Say hello." Read the context bar.
        Then send "Start a sub-agent that counts the .txt files in my home folder and report back."
        and finally "Call your cron_list tool and show me the result."
    """)
    tester.play("""
        Type each of these into the chat box and press Enter, one at a time, reading the answer each
        time: /model, /tools, /mcp, /context, /usage, /help, /agent. Then type /model followed by
        the id of another model from the list, and watch the model chip. Finally type just / and
        read the menu that opens.
    """)
    tester.play("""
        Send "Run `ls -la ~` in a shell and show me the output." and approve it. Open the tool card
        the chat shows for that command.
    """)
    tester.play("""
        Type /compact in the chat and press Enter. Then click the context bar to open the context
        popover and read the compaction slider.
    """)
    tester.play("""
        Set the effort to High in this chat (the effort control next to the model chip). Then click
        New chat in the same project and read the effort shown in that second chat before sending
        anything.
    """)
    tester.play("""
        Go back to the first chat (model still pinned). Set a different effort, send "Say hello.",
        then set effort High and send again. Now switch the model to auto, keep effort High, send
        "Say hello." and open the picker to read what it says about effort. Switch the model back to
        the pinned one.
    """)
    tester.play("""
        Open the Context breakdown page for this chat from the context popover. Then, if another
        agent harness is installed, open the same page for a chat on that harness.
    """)
    tester.play("""
        In a terminal on this machine, open the chat's live event stream with `curl -N` on the
        dashboard's own address plus /api/chat (copy the address and the sign-in link token from the
        browser's address bar). Leave it running and send "Say hello." from the dashboard. Stop curl
        with Ctrl+C.
    """)
    tester.play("""
        Quit Kiro Crew. In Kiro Crew's data folder, delete the stored session record for the first
        chat (the file in the sessions folder named with the chat's id; the chat's menu → Details
        shows the id). Start Kiro Crew, open the same chat and send "What was the first thing I
        asked you in this chat?"
    """)

    tester.check("""
        The Kiro Agent engine card is on Settings → Developer → Feature Previews and nowhere else.
    """)
    tester.check("""
        The pinned Opus turn runs and answers within 60 s, and the chat never shows "Improperly
        formed request".
    """)
    tester.check("""
        Every item works: the auto-approved tool runs with no approval prompt, the model switch
        takes effect on the next turn, the context bar moves, the sub-agent reports back, and
        cron_list returns a list (the Crew tools are present).
    """)
    tester.check("""
        Each slash command is answered inside the chat with no model turn (no thinking spinner, no
        credits spent). All of them are listed in the / menu, and /model with an id switches the
        slot's model and the chip changes to it.
    """)
    tester.check("The tool card shows the command's real output text, not an empty card.")
    tester.check("""
        After /compact the context bar shrinks. The compaction slider says it does not apply because
        the engine manages compaction itself.
    """)
    tester.check("""
        The second chat in the same project does not show High; the first chat still shows High.
    """)
    tester.check("""
        With the pinned model the effort level is applied and shown. On auto the effort setting is
        kept but the picker says effort does not apply on Auto, and after switching back to the
        pinned model the effort applies again without being set again.
    """)
    tester.check("""
        The Context breakdown page lists the engine's own categories and the time to first token.
        Where a harness does not report a figure, the page says "not measured" instead of 0 or a
        blank.
    """)
    tester.check("""
        The stream prints context_usage frames after each turn, so a script can read the context
        size.
    """)
    tester.check("""
        The agent still knows the chat's history after the stored record was deleted, and answers
        with the first thing you asked.
    """)

    tester.look_for("""
        Whether the picker's effort wording changes when the model changes, and whether it is ever
        blank.
    """)
    tester.look_for("Seconds from sending the first pinned-Opus message to the first token.")
    tester.look_for("Whether any slash command still costs credits.")
