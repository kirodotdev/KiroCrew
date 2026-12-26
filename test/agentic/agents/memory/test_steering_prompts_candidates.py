"""Story memory-steering-prompts-candidates, for an AI tester. It has no gate, so it only reports. ../../README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic

from ...presets import linux_and_mac


@agentic.story(
    priority="P1",
    sign_in="idc",
    known_issues="""
        #654 #6420 #8154 #4634 #7738 #7946 #8131 #392 #1473 #4469 #23649 #26132 #3083 #2873 #3943
    """,
)
@linux_and_mac
@agentic.budget(minutes=40)
@agentic.variant(
    "steering-edit-no-next-session",
    change="""
        Edit the always-applied steering file but do not start a new chat; keep chatting in the chat
        that was already open and send "What is two plus two?" What the Steering tab says about when
        the change takes effect must be true for that reply: either the reply ends with DONE-STEER,
        or the tab said the already-open chat keeps the old text.
    """,
    known_issues="#654",
)
@agentic.variant(
    "dismiss-with-bell-open",
    change="""
        Leave the bell menu open with a skill candidate listed, switch to the Skills tab in another
        window, and click Dismiss All. The bell entry must disappear without a reload, and pressing
        Approve on the stale entry afterwards must say the candidate is no longer pending and
        install nothing.
    """,
    known_issues="#2873",
)
def test_memory_steering_prompts_candidates(tester):
    """I shape the agent with steering files and saved prompts, and review the skills it proposes
    for itself

    As someone who wants the agent to follow my project's rules and to learn good habits from my
    work, I want to edit steering files, keep my prompts without losing them, and approve or dismiss
    the skills the agent proposes, so that the agent follows what I decided and nothing is added
    behind my back.
    """
    tester.play("""
        Before the story, give ~/projects/demo a steering folder with three files: one that is
        always applied, one that is manual, and one that applies only to files matching `*.py`; make
        a fourth steering file a symbolic link to a file outside the project. Open the dashboard and
        the Steering tab.
    """)
    tester.play("""
        In the Steering tab edit the always-applied file (add the line "Always end a reply with the
        word DONE-STEER."), save, start a new chat in ~/projects/demo, and send "What is two plus
        two?" Then look at how the manual and file-match files are shown, and try to edit the linked
        one.
    """)
    tester.play("""
        Open the Prompts tab, create a prompt named "My Prompt!" and type a few lines in it. Without
        saving, click another item in the sidebar, then use the browser's Back button, and read what
        each asks.
    """)
    tester.play("""
        In Settings turn on automatic skill proposals. In a chat, work through a debugging task that
        you repeat three times in a row (find the failing test, read its log, fix, rerun), finish
        the chat, then open a one-off chat in which you only ask "What is the capital of France?"
        and finish it. Open the Skills tab and click the bell's link.
    """)
    tester.play("""
        Open a pending candidate's files on disk, change a line in its SKILL.md, then press Approve
        for that candidate in the Skills tab. Open a second candidate that cites a helper script the
        skill does not ship, and read its steps.
    """)
    tester.play("""
        With candidates still pending, read the Skills tab's hint, then click Dismiss All. Open the
        bell menu.
    """)

    tester.check("""
        The edited steering file is saved, and a new session follows it without being told: the
        reply ends with DONE-STEER.
    """)
    tester.check("""
        The manual and file-match files show as editable chips (their mode is visible and can be
        changed); the symbolic-linked file is shown read-only with a marker that says why.
    """)
    tester.check("""
        A new prompt shows a file name preview that is the real file name Kiro Crew will write (not
        "My Prompt!"); leaving with unsaved text asks to discard first, from the sidebar and from
        the browser's Back button.
    """)
    tester.check("""
        The repeated debugging task produces one pending skill candidate, reachable from a bell
        link; the one-off chat produces none.
    """)
    tester.check("""
        A candidate changed on disk after it was proposed is refused when approved, with a message
        that says it changed; nothing is installed.
    """)
    tester.check("""
        A step in a candidate that uses a script the skill does not ship is marked "[script X not
        shipped with this skill]" instead of presenting it as available.
    """)
    tester.check("""
        Dismiss All empties the list and retires the bell entries; while candidates wait the tab
        hints that skill approval can be turned off, and the bell offers "Stop requiring skill
        approval…"; after dismissal there is no leftover notice about auto-approving future skills.
    """)

    tester.look_for("""
        Whether the steering file edit is picked up by an already-open chat or only by new ones.
    """)
    tester.look_for("How long after the last chat the skill candidate appears.")
    tester.look_for("""
        Whether the discard prompt from the browser's Back button can be cancelled to stay on the
        draft.
    """)
