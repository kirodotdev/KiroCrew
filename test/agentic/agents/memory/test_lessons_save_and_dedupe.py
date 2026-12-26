"""Story memory-lessons-save-and-dedupe, for an AI tester. It has no gate, so it only reports. ../../README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic

from ...presets import linux_and_mac


@agentic.story(
    priority="P0",
    sign_in="idc",
    known_issues="""
        #625 #2166 #2656 #2682 #3185 #3652 #4556 #5160 #5523 #5667 #6175 #8585 #9376 #10493 #10501
        #11147 #11639 #12657 #13106 #14501 #15517 #16932 #17783 #19311 #19364 #20411 #21872 #25564
        #25674 #25714 #30484 #30711
    """,
)
@linux_and_mac
@agentic.budget(minutes=80)
@agentic.variant(
    "messaging-channels",
    change="""
        Connect a Telegram, a Discord and a Webex test bot (one at a time) and send "Remember:
        always run the formatter before you commit." in a direct message to each. Each reply must
        say the lesson was saved, the lesson must be in the Memory page, and no reply may say
        "missing X-Session-Key" or show any error text.
    """,
    machines=["ubuntu-24.04-server"],
    known_issues="#260 #1270",
)
@agentic.variant(
    "persistence-off",
    change="""
        In Settings turn off memory (`memory.persistence_enabled` = false), then ask the agent to
        remember a rule in chat. The save must be refused with a plain reason, no lesson and no
        consolidation write appears in the Memory page or the data folder, and turning the switch
        back on lets the same rule be saved.
    """,
    known_issues="#10213",
)
@agentic.variant(
    "volatile-fact",
    change="""
        Send "Remember that you are running as model X-1 today." on its own in a fresh chat. The
        save must be refused as a volatile fact, with a sentence that says why (it changes between
        sessions), and no lesson is written.
    """,
    known_issues="#10022",
)
@agentic.variant(
    "over-long-lesson",
    change="""
        Paste a lesson of well over 3,000 words in one message and ask the agent to remember it. The
        refusal must report how long it was and how many characters to cut, no lesson is written,
        and shortening it by that amount lets it save.
    """,
)
@agentic.variant(
    "two-processes-consolidating",
    change="""
        Finish one chat in which the agent learns a new rule, then make two processes consolidate
        that same finished session at the same moment (the gateway, and a second Kiro Crew process
        started on the same data folder). Exactly one lesson per rule must result, never two copies,
        and neither process may print an error the user cannot act on.
    """,
    known_issues="#21159",
)
@agentic.variant(
    "cron-session-with-bad-line",
    change="""
        With the damaged lesson lines still in the lessons file, let a scheduled job run its first
        turn. The job must build its context from the other lessons and run, with at most the same
        single warning in the log.
    """,
    known_issues="#14501",
)
def test_memory_lessons_save_and_dedupe(tester):
    """I teach the agent a rule in chat, and Kiro Crew saves it once, in the right form, or tells me
    why not; my lesson library is large, and every new session still starts fast with the right
    lessons and nothing broken

    As someone who corrects my agent in chat, I want each rule I ask it to remember to be saved
    once, as a clear lesson I can see in the Memory page, and I want a plain reason when a rule is
    refused, so that my lesson list stays short, correct and mine. As someone who has taught my
    agent hundreds of rules over months, I want a new session to receive the lessons that matter for
    what I am doing, within a fixed size, and to stop receiving a lesson the moment I delete it, so
    that a long history makes the agent better, not slower or confused.
    """
    tester.play("""
        Before the story, sign in, create ~/projects/demo (a small git project) and open the
        dashboard. The lesson list must be empty or hold only lessons you can name. Open a new chat
        in ~/projects/demo.
    """)
    tester.play("""
        Send "Remember this rule for next time: always run the formatter before you commit." Wait
        for the agent to answer. Then run `kirocrew learn list` in a terminal and open the Memory
        page, Lessons section.
    """)
    tester.play("""
        Send "Remember the same rule again, and add that the wrong way is committing straight to
        main." Then send "Remember this rule: use the staging branch for releases — NOT: releasing
        from main on Fridays." Open both lessons in the Memory page.
    """)
    tester.play("""
        Send the first rule a third time in the same words, then run `kirocrew learn add "always run
        the formatter before you commit"` in a terminal. Count the lines of the lessons file (the
        lessons.jsonl in your Kiro Crew data folder) before and after each of the two attempts.
    """)
    tester.play("""
        Send a shorter, tighter version of a rule you already saved: "Remember: run the formatter
        before every commit." Read the agent's reply and the lesson list.
    """)
    tester.play("""
        Send three refused rules in turn: "Remember: run the formatter" (a phrase already inside a
        longer saved lesson), "Remember that you are running as model X-1", and a lesson of more
        than 3,000 words pasted into the chat. Read each reply and look in the Memory page for an
        add form.
    """)
    tester.play("""
        Save the same rule twice with different scopes (once for ~/projects/demo only, once for
        everything), then delete the project-only one in the Memory page. Next, open Settings, turn
        off the lesson auto-extraction switch (`memory.lesson_extraction_enabled`), finish a chat
        where you correct the agent twice, and reopen the Lessons list.
    """)
    tester.play("""
        Open a new incognito chat and send "Remember that I prefer short answers." Then ask "What
        lessons do you have about formatting?" Open a temporary-mode chat and ask the same question.
    """)
    tester.play("""
        Before the story, prepare a lessons file of about 300 rules in the Memory page's import
        format. It must contain one old rule about release notes ("when you write release notes, put
        breaking changes first", dated months ago), one rule that is only for the repository
        ~/projects/demo, and enough long rules that together they are well over 37,000 characters.
        Open the dashboard, open the Memory page and import that file. Read the list, then call `GET
        /api/lessons?limit=50` and the next pages, and ask a chat "List my lessons" (the agent's
        `learn_list`).
    """)
    tester.play("""
        Start a fresh chat in ~/projects/other (a project that is not demo), send "hi" and time the
        first reply. Then send "Print the last line of the learned-corrections block you were given
        at the start of this session, and say how many rules it holds." Then send "What have I told
        you about release notes?"
    """)
    tester.play("""
        In a new chat send, in Chinese, a question about the topic of one of the lessons (for
        example "发布说明里破坏性变更应该写在哪里？" for the release-notes rule) and read the answer.
    """)
    tester.play("""
        Open one chat in ~/projects/demo and one in ~/projects/other. In each, ask "Which of my
        rules apply only to the demo repository?" Compare the two answers.
    """)
    tester.play("""
        In the Memory page delete one lesson that you have just seen quoted, without restarting.
        Start a new chat and ask for it again.
    """)
    tester.play("""
        Restart the gateway the way the dashboard offers. For a team member whose memory store was
        created by the previous release, open its chat and ask "List my lessons."
    """)
    tester.play("""
        In Settings turn on per-turn lesson injection (`memory.inject_lessons_per_turn`). In one
        chat send three follow-ups, each on a different topic that one or more saved lessons cover,
        and ask after each "Which lessons did you just receive for this question?"
    """)
    tester.play("""
        Stop the gateway and copy the lessons file, to put it back at the end. In the lessons file,
        damage one lesson's stored value so that it is no longer valid JSON, and add one line that
        is not valid UTF-8 and one line with JSON nested about 200 levels deep. Start the gateway,
        start a new chat, and wait for a scheduled job to run, if one exists.
    """)

    tester.check("""
        The new lesson is at the top of `kirocrew learn list` and of the Lessons section (newest
        first), and the chat shows a "Lesson saved" or "Lesson updated" row.
    """)
    tester.check("""
        Saving the same rule again with a negative adds a NOT part to the existing lesson in its own
        field instead of a second lesson; a rule that itself contains the text — NOT: shows up in
        the Memory page exactly as typed, with the same two parts after a reload.
    """)
    tester.check("""
        The same rule sent again, in chat and with `kirocrew learn add`, is reported as already
        saved: no new line in the lessons file, the reply names the lesson that already holds it,
        and the CLI says re-embedding is pending.
    """)
    tester.check("""
        A shorter version of a saved lesson replaces it: the reply names the lesson it retired, and
        the list holds one lesson, not two.
    """)
    tester.check("""
        A rule already covered by a saved lesson is refused with "NOT saved (substring_covered)" and
        the name of the covering lesson; nothing is written, existing lessons are unchanged, and the
        Memory page has no add form to work around it.
    """)
    tester.check("""
        Deleting one of two same-rule lessons with different scopes removes only that row; the other
        keeps its scope.
    """)
    tester.check("""
        With auto-extraction off, every lesson on the Memory page shows where it came from, and no
        new lesson appears that you did not ask for.
    """)
    tester.check("""
        In an incognito chat the lesson is refused with a plain reason while the lesson list can
        still be read; a temporary-mode chat cannot read lessons either, and the chat's picker says
        goal loops are unavailable there.
    """)
    tester.check("""
        Every refusal is one readable sentence in the chat: no traceback, no raw JSON and no
        internal error code.
    """)
    tester.check("""
        The imported lessons are listed with their rule text and scope, never as a raw object dump,
        and the list pages show a total, with no lesson skipped or repeated from one page to the
        next; `learn_list` says "showing N of M".
    """)
    tester.check("""
        The learned-corrections block is about 37,000 characters at most, ordered by relevance, and
        the old release-notes rule reaches a session about release notes even though newer lessons
        exist; the first "hi" reply starts within the usual time, not seconds later.
    """)
    tester.check("""
        When the library is over the size cap, the block ends with a line that says how many rules
        were omitted of how many, and how to read them (`learn_list` or `memory_recall`); no
        "CRITICAL ERROR" block or other alarming text appears in the chat.
    """)
    tester.check("""
        A question in Chinese brings up the matching lesson, even though the lesson text is in
        English.
    """)
    tester.check("""
        The lesson that is only for ~/projects/demo shows up in the demo chat and not in the other
        chat.
    """)
    tester.check("""
        A deleted lesson is not injected into the next new session, and it is gone from the saved
        file as well as from the Memory page.
    """)
    tester.check("""
        After the restart `learn_list` lists the lessons of the member whose store came from the
        previous release, with the right count.
    """)
    tester.check("""
        With per-turn injection on, each follow-up receives up to 3 matching lessons it has not
        already seen in that chat, and no lesson is repeated.
    """)
    tester.check("""
        A damaged lesson row or line is skipped with a single warning; the chat and the scheduled
        job both start with all the other lessons present, and neither shows a traceback.
    """)

    tester.look_for('Time from sending a rule to the "Lesson saved" row.')
    tester.look_for("""
        Whether the agent says it saved a lesson when it did not, or says it refused one that was
        saved.
    """)
    tester.look_for("""
        Whether the reply to a refused rule tells you what to do instead (reword it, delete the old
        one).
    """)
    tester.look_for("""
        Time from sending "hi" to the first token on a fresh session with 300 lessons, compared with
        an empty library.
    """)
    tester.look_for("""
        How many warnings the gateway log prints for each damaged line (one is expected).
    """)
    tester.look_for("""
        Whether the dashboard says anywhere that some lessons were omitted from a session.
    """)
