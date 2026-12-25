"""Story crews-feature-previews-ultra-mode, for an AI tester. It has no gate, so it only reports. README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic

from .presets import linux


@agentic.story(
    priority="P0",
    sign_in="idc",
    operator_steps=[
        """
        Before the story, use a data home on which no Feature Preview has been changed from its
        default.
        """,
        """
        Before the story, turn on the Ultra Mode preview in Settings → Developer → Feature previews
        (restart the gateway if the card says so) and check the model can answer.
        """,
    ],
    known_issues="""
        #19659 #24598 #25131 #25279 #25847 #25872 #25876 #25881 #25932 #26291 #26593 #26936 #27891
        #28901 #29528 #29928 #30432
    """,
)
@linux
@agentic.budget(minutes=75)
@agentic.variant(
    "preview-off-with-existing-ultra-chat",
    change="""
        Turn the preview off again after an Ultra Mode chat exists. The old chat must still open and
        read correctly, and new chats must have no chip.
    """,
)
def test_crews_feature_previews_ultra_mode(tester):
    """Bots are on by default, and Ultra Mode only shows up when I turn its preview on; i run a big
    goal in Ultra Mode and keep track of the workers from the Board

    As a user who looks at Feature Previews, I want Bots to be available without a flag and Ultra
    Mode to appear only when I enable it, so that my normal chat stays plain until I choose to try
    it. As someone handing Ultra Mode a goal too big for one chat, I want to see from the chat list
    and the Board which workers are running, waiting for me or done, and to pause, resume and answer
    them, so that I stay in charge of the work without reading every worker's chat.
    """
    tester.play("""
        Open Settings and then Feature Previews. Read every item, then look at the left rail.
    """)
    tester.play("""
        With every preview off, open a new chat and look at the composer and the page around it.
    """)
    tester.play("""
        Turn on the preview named mc-preview-crew-mode, reload, and open a new chat. Press the Ultra
        Mode chip on and off a few times, and send a first message with it on. In a second chat
        started with Ultra Mode off, send two messages and then press the Ultra Mode chip, and try
        to press it again to turn it off. In the Ultra Mode chat, look at the agent picker, open the
        side panel and look at the tabs and at the icon beside the chat.
    """)
    tester.play("""
        Start an Ultra Mode chat with the goal "Have three workers each write a one-paragraph note
        about a different planet into ~/ultra-test, then have a fourth read them and write a
        summary." Wait until the conductor has dispatched at least one member, and read the chat
        around that moment.
    """)
    tester.play("""
        Open the Sessions list and read the row for this chat three times - while workers run, while
        one of them waits for you, and after everything has finished.
    """)
    tester.play("Open the Board tab. Read the names of its tabs and the way back to the chat.")
    tester.play("""
        Ask the conductor to start two team leads with two workers each. On the Board, look at the
        Workers tree, fold and unfold one lead, and click a member's name in the breadcrumb.
    """)
    tester.play("""
        On the Board, open "Needs your input". Ask one member to ask you a question before it goes
        on, then read the list and press Reply on that entry.
    """)
    tester.play("""
        Press "Pause all" and read what each worker shows. Press "Resume all". Open Overview and
        read it after a few minutes of work.
    """)
    tester.play("""
        Ask a member to ask you a question with its ask_question tool, and ask another member to do
        something that needs tool approval (write a file in ~/ultra-test). Look at where each card
        opens.
    """)
    tester.play("""
        Let at least six workers be started, with some of them finished. On the Board, look at the
        Done group, type a finished worker's name in the search box, then clear the search.
    """)
    tester.play("""
        Send one message to the Ultra Mode chat, then try to change the chat's agent in the agent
        picker.
    """)
    tester.play("""
        Start a new goal in a second Ultra Mode chat. Leave that chat (open another chat, or close
        the tab) for 5 minutes and come back. Then leave it again for at least 45 minutes while work
        is going on, and come back.
    """)

    tester.check("""
        Feature Previews has no item for Crew, Bots or "PREVIEW_CREW" and no Dynamic Dashboard item,
        and Bots is already in the left rail.
    """)
    tester.check("""
        With the preview off a new chat has no Ultra Mode chip and shows the plain dashboard.
    """)
    tester.check("""
        The chip toggles freely before the first message is sent, and the chat started with it on
        stays in Ultra Mode. On the ongoing plain chat the chip turns it into Ultra Mode, and
        pressing it again does not turn it back off. The agent picker is hidden in Ultra Mode, the
        side panel has a Board tab with Status and Workers, and a bolt icon marks the chat.
    """)
    tester.check("""
        When the conductor dispatches a member, a notice row appears in the conductor chat with an
        "Open Crew tab" button, and the button opens that member's own tab.
    """)
    tester.check("""
        The Sessions row for the chat shows only "N needs you", "N stalled" or "N running" while
        work is open, or "Done" at the end. A worker that is running and one that is waiting for the
        user read differently from each other, and the row does not list every worker.
    """)
    tester.check("""
        The Board tab is labelled "Workers" and has a "Back" control that returns to the chat.
    """)
    tester.check("""
        With several leads, the Workers tree folds per lead, and clicking a member in the breadcrumb
        goes to that member.
    """)
    tester.check("""
        "Needs your input" lists everything that waits on the user, each entry with a Reply button,
        and replying there lets the worker go on.
    """)
    tester.check("""
        "Pause all" pauses every worker and "Resume all" resumes them. The team lead is the default
        selection, and Overview follows the goal (it changes as work finishes).
    """)
    tester.check("""
        A member's ask_question is not refused while `crew_mode.APPROVAL_ROUTING_LIVE` is off; its
        card opens in that worker's slot. Approval requests from members are not routed to the
        conductor until that switch is on, and a member's own approval card still works.
    """)
    tester.check("""
        With six or more workers, the Done group is collapsed. Searching finds finished workers, and
        clearing the search restores the fold.
    """)
    tester.check("""
        Changing the agent after the first user message is refused with a 409 `crew_mode_locked`
        (shown as a readable message, not a blank error) and the chat keeps its agent.
    """)
    tester.check("""
        After 45 minutes or more away, coming back gives one warm brief of what happened; after 5
        minutes away there is no brief.
    """)

    tester.look_for("An Ultra Mode chip that appears while the preview is off.")
    tester.look_for("A Board tab that stays after leaving Ultra Mode.")
    tester.look_for('Whether "N stalled" appears for a worker that is only slow.')
    tester.look_for("""
        Whether the notice row for a dispatched member appears twice when the page is reloaded.
    """)
