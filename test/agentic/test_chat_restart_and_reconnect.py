"""Story chat-restart-and-reconnect, for an AI tester. It has no gate, so it only reports. README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic

from .presets import linux


@agentic.story(
    priority="P0",
    sign_in="idc",
    operator_steps=[
        "Use the real model service for this story, not a fake one.",
        """
        On request, kill the gateway process abruptly (as a crash does) and start it again, and on a
        separate request restart it cleanly from a terminal.
        """,
        """
        On request, take the tester's network down for about 30 s (turn the connection off, then on)
        and tell the tester when it is back.
        """,
        """
        For the welcome-back variants, prepare the fixture that makes the dashboard think the tester
        was away for 30+ minutes, and the test repository, work items and ledger entries each
        variant names.
        """,
    ],
    known_issues="""
        #13113 #1595 #2074 #15643 #18789 #1706 #18990 #18690 #25630 #4434 #4137 #15655 #20128
    """,
)
@linux
@agentic.budget(minutes=60)
@agentic.variant(
    "welcome-back-brief",
    change="""
        Start work that keeps running (two work items in progress, two waiting for the tester, one
        with a pull request on a disposable test repository), then leave the dashboard for 30+
        minutes (or the operator ages the chat's last activity), open a second window on the same
        crew, and return in the first window. The first window must show a warm brief card with a
        status line and a headline, a card for each waiting work item, a markdown body (the model
        may add one diagram, table or widget) and a live pull request link row, with no progress
        orb. The second window must not show a brief of its own.
    """,
    known_issues="#22839 #22828",
)
@agentic.variant(
    "welcome-back-checked-facts",
    change="""
        Give the crew ledger items that hold pull requests on a disposable test repository, leave
        for 30+ minutes, and return. The brief must cite checked facts as {f1}, {f2} and so on, show
        a Checked list that explains each, and end with a live pull request link row. Then return a
        second time with nothing changed: no new brief may be sent.
    """,
    known_issues="#29679 #29295 #29364",
)
@agentic.variant(
    "welcome-back-asks-and-checks",
    change="""
        Leave a decision waiting on the tester and a thread whose items name a file, a deploy and a
        ticket (all test fixtures), leave for 30+ minutes, and return. A read-only wake turn must
        check the named file, deploy and ticket before the welcome appears, and must write nothing.
        Each ask in the brief must show its reason, the consequence of each option and a
        recommendation.
    """,
    known_issues="#29520 #30527",
)
@agentic.variant(
    "remember-preference-lesson",
    change="""
        In a new chat send "Remember that I prefer short answers with bullet points." A "Lesson
        saved:" row must appear with a Review lessons link. Send the same sentence again: no second
        Lesson saved row may be added.
    """,
    known_issues="#21872",
)
def test_chat_restart_and_reconnect(tester):
    """Chat survives a gateway restart, a closed tab, a refresh and a dropped network, and welcomes
    me back

    As someone who leaves long turns running while things restart or disconnect around me, I want
    the chat to show what was cut, let me continue it once and keep every row exactly once, so that
    I can trust a long turn I cannot watch.
    """
    tester.play("""
        Make an empty folder ~/projects/demo. Open the dashboard and start a new chat in that folder
        with the real model service and the default settings.
    """)
    tester.play("""
        Send "Create a file log.txt in this folder with the line step-1. Then write a 700-word story
        about a lighthouse keeper in the chat. Finally add the line step-2 to log.txt." When the
        story is part way down the screen, ask the operator to kill the gateway process abruptly.
    """)
    tester.play("""
        Ask the operator to start the gateway again. Reload the dashboard, open the same chat, and
        read the last rows and the button next to the composer.
    """)
    tester.play("Press Resume and wait for the turn to finish. Then read ~/projects/demo/log.txt.")
    tester.play("""
        With the turn finished, look at the composer button, then send "Reply with the word ready."
    """)
    tester.play("""
        Send "Write a 700-word story about a lighthouse keeper, one paragraph at a time." While the
        story is streaming, ask the operator to restart the gateway cleanly from a terminal. Keep
        the dashboard tab open and watch it.
    """)
    tester.play("""
        When the dashboard is connected again, read the partial reply and the end of the answer,
        press Resume if it is offered, and count how many times the story's first paragraph appears.
    """)
    tester.play("""
        Send "Write a 700-word story about a lighthouse keeper, one paragraph at a time." again.
        While it streams, use the dashboard's own restart of the gateway and confirm it.
    """)
    tester.play("""
        When the dashboard is back, read the row where the reply was cut and press Resume.
    """)
    tester.play("""
        Read the footer under the resumed reply (model, credits, elapsed time, and Copy, Fork and
        More). Then send the long story prompt once more, press Stop part way, and read the footer
        under the stopped reply.
    """)
    tester.play("""
        Send the long story prompt once more. While it streams, close the browser tab (not the
        browser), wait 20 s, then open the dashboard in a new tab and open the same chat.
    """)
    tester.play("""
        Send the long story prompt once more. While it streams, ask the operator to take the network
        down for about 30 s and bring it back. Do not press anything until the turn ends.
    """)
    tester.play("""
        Send the long story prompt again and ask the operator to take the network down for 30 s. The
        moment the page is reconnected, send "Reply with the word ok."
    """)
    tester.play("""
        Send "Write a 1500-word essay about tides, in 30 short paragraphs." Refresh the page part
        way through the stream, wait for the turn to finish, refresh once more, and compare the rows
        with what you saw before the second refresh.
    """)

    tester.check("""
        After the abrupt kill, the cut reply is marked "Turn interrupted" with a Resume button, and
        the part of the story already written is still visible.
    """)
    tester.check("""
        Resume finishes the same request without repeating side effects: log.txt holds step-1
        exactly once and step-2 exactly once.
    """)
    tester.check("A chat that is idle and was not cut shows Send, not Resume.")
    tester.check("""
        After a clean gateway restart mid-answer, the partial reply stays visible and the full
        answer appears once, with no repeated first paragraph.
    """)
    tester.check("""
        After a restart from the dashboard mid-turn, the cut reply shows an interrupted row and a
        Resume button.
    """)
    tester.check("""
        A reply cut by Stop or by a restart still has its footer: model, credits, elapsed time, and
        Copy, Fork and More.
    """)
    tester.check("""
        After closing the tab mid-turn, the reopened chat shows an interrupted notice on the cut
        reply.
    """)
    tester.check("""
        A network drop of about 30 s lets the turn continue with no error card, and a message sent
        the moment the connection returns stays as a sent row with no Resume offered.
    """)
    tester.check("""
        Refreshing during and after the stream leaves no duplicated and no missing rows.
    """)
    tester.check("""
        No step leaves the chat unusable: after each one the tester can send a new message.
    """)

    tester.look_for("""
        Whether a Resume ever repeats a file write, a command or a message the agent already did.
    """)
    tester.look_for("Rows that show twice for a moment after reconnecting, even if they settle.")
    tester.look_for("Whether Resume is offered on a chat that was never cut.")
    tester.look_for("""
        How long the dashboard takes to show the chat again after the gateway comes back.
    """)
