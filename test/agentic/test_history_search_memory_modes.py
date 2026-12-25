"""Story history-search-memory-modes, for an AI tester. It has no gate, so it only reports. README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic

from .presets import linux_mac_and_windows


@agentic.story(
    priority="P1",
    sign_in="builder_id",
    known_issues="""
        #2226 #2508 #4567 #23080 #25430 #18387 #246 #3239 #3826 #7785 #9700 #9681 #18336 #7327 #2855
        #3167 #3382 #4432 #13106
    """,
)
@linux_mac_and_windows
@agentic.budget(minutes=45)
@agentic.variant(
    "phone-new-menu",
    change="""
        Open the + New menu on the phone. Incognito and Temporary must be reachable with one tap
        each, named by what they remember, with no clipped text.
    """,
    machines=["phone"],
)
@agentic.variant(
    "summary-off",
    change="""
        Leave session_summary.enabled off for a whole chat and open the Summary tab. It should say
        summaries are off and no summary model call should be made.
    """,
)
def test_history_search_memory_modes(tester):
    """Find an old chat by search and choose how new chats remember

    As someone with months of chat history, I want search to find the right chat and the New menu to
    say what each chat will remember, so that I can get back to old work and keep private chats
    private.
    """
    tester.play("""
        Pick a chat with a distinctive title. In the sidebar search type its exact title. Then
        search for two words from its title that are not next to each other. Search for 内存泄漏. Search
        for #4411, then 4411, then owner/repo#4411. Search for title:deploy.
    """)
    tester.play("""
        Keep one chat open and close another that matches the same word. Open the command bar
        (Cmd/Ctrl+K) and type that word.
    """)
    tester.play("""
        Send a chat message that contains a rare word only in a later message (not in the first
        one). Ask the agent to search chat history for that word and to list sessions. Include an
        incognito chat that also contains the word.
    """)
    tester.play("""
        Open the command palette, switch to the Sessions scope and type one character. Then connect
        a second instance and search for a word that both instances have.
    """)
    tester.play("""
        Cite a review id (for example a pull request review number) in a chat. Search for that id.
        Then search a crew with a very large history.
    """)
    tester.play("""
        In Settings choose a default memory mode, then click New Chat. On another new chat choose a
        different memory mode explicitly.
    """)
    tester.play("Open the + New menu, on a normal width window and again at phone width.")
    tester.play("""
        In Settings turn session_summary.enabled on, hold a short chat, finish it and open its
        Summary tab. Then turn the flag off and chat again.
    """)
    tester.play("""
        From a terminal on the same machine, send POST /api/memory/consolidate with the key of an
        incognito chat (copy the dashboard's sign-in cookie from the browser tools).
    """)

    tester.check("""
        The exact title comes first. The two non-adjacent words find the chat. The Chinese text
        finds its chat. #4411, 4411 and owner/repo#4411 all find the chats that cite that issue.
        title:deploy matches titles only.
    """)
    tester.check("The chat that is still open is ranked above the closed one.")
    tester.check("""
        The agent finds the chat from the later message and returns ranked hits. The incognito chat
        is never in the results.
    """)
    tester.check("""
        With one character the palette says to keep typing and does not search. With a connected
        instance the results come from both instances.
    """)
    tester.check("""
        The chat that cites the review id comes first and a search over a big history returns fast.
    """)
    tester.check("""
        The default mode is applied to the new chat and the explicitly chosen mode wins on the other
        chat.
    """)
    tester.check("""
        Incognito and Temporary are rows of their own, named by their effect on memory, and nothing
        is clipped at either width.
    """)
    tester.check("""
        The Summary tab shows the intents and open items, and finished chats offer a summarize
        button. With the flag off there are no model calls for summaries.
    """)
    tester.check("The request is refused and the incognito chat is not added to memory.")

    tester.look_for("""
        Results that drop a word silently (for example a hyphen or a digit) and still call it a
        match.
    """)
    tester.look_for("Search that blocks typing while a large history loads.")
