"""Story sessions-titles-tags-and-fork, for an AI tester. It has no gate, so it only reports. README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic

from .presets import linux_mac_and_windows


@agentic.story(
    priority="P0",
    sign_in="builder_id",
    operator_steps=[
        """
        Prepare a session with more rows than the fork limit, a read-only session from a remote
        crew, and a way to make the server reject one rename.
        """,
    ],
    known_issues="""
        #1879 #1880 #1956 #2362 #2495 #3933 #3991 #4419 #4468 #4600 #4787 #7462 #7779 #8185 #9658
        #10237 #10240 #13164 #13948 #16101 #17469 #18226 #18231 #18556 #19116 #19604 #20992 #21473
        #22041 #23160 #24985 #27111
    """,
)
@linux_mac_and_windows
@agentic.budget(minutes=75)
@agentic.variant(
    "non-english-regenerate",
    change="""
        Switch the dashboard language to Japanese first and regenerate a title. The new title should
        be in Japanese and the working state should show.
    """,
)
@agentic.variant(
    "rename-and-reload",
    change="""
        Rename a chat, then reload the page before the rename request finishes (throttle the network
        in the browser tools). The chat must keep either the old name or the new one, never a blank
        name.
    """,
)
def test_sessions_titles_tags_and_fork(tester):
    """Name, tag and fork chats and keep my own names; tag, title and colour my chats and read them
    on the board

    As someone who branches chats to try ideas, I want forks to carry my setup, my renames to win
    and tags to behave, so that my chat list stays organised without cleaning up after the
    dashboard. As someone who runs many chats at once, I want tags, colours, readable titles and the
    board view to describe each chat correctly, so that I can see what needs me at a glance.
    """
    tester.play("Hover a sidebar row, read its fork icon, and press Fork chat.")
    tester.play("""
        Pin a chat, add two tags and a project directory, and press Fork. In the fork ask a new
        question about a different topic. Then open the parent.
    """)
    tester.play("""
        Fork a very long session that holds more rows than the fork limit (see the operator step).
        Then try to fork a read-only session from a remote crew.
    """)
    tester.play("Click the tag chips on a session quickly several times, on and off, then stop.")
    tester.play("""
        Rename a session in the header while the server refuses the rename (see the operator step).
        Then press "Generate title" and rename the session by hand while it works.
    """)
    tester.play("""
        Double-click a session's title in the sidebar, type a new name and press Enter. Repeat, type
        another name and press Escape.
    """)
    tester.play("Open a row's ⋯ menu and choose Regenerate title.")
    tester.play("""
        In a long chat with an automatic title, send turns until after turn 8 and again after turn
        24 and read the title each time. Then rename the chat by hand and send more turns.
    """)
    tester.play("""
        In a new chat ask the agent to set this chat's state to review (the chat_tag tool). Switch
        to board view. Then create a tag marked human-only and ask the agent to apply it to this
        chat.
    """)
    tester.play("""
        In Settings change the colour of a tag and look at the chats that carry it. Open a chat in a
        project and look for the project tag. Open the Untagged column on the board.
    """)
    tester.play("""
        Open the tag picker on a sidebar row. While it is open, right-click a different row.
    """)
    tester.play("""
        Start three chats and send a few turns in each, watching the titles after every turn. In
        Settings set dashboard.title_refresh_every_turns to 3, restart the crew and keep chatting in
        one of them for eight turns.
    """)
    tester.play("""
        Click the title in the chat header to rename it, then switch to another chat with the
        browser Back button. Repeat, but this time switch by clicking another row in the sidebar.
    """)
    tester.play("""
        Open the dashboard in a fresh private browser window. Switch to board view and group by live
        state. Collapse a folder inside one column.
    """)
    tester.play("""
        Create a chat and never name it. Look for it in the command bar (Cmd/Ctrl+K), the tab strip,
        the sidebar, a notification and a chat picker. Search for it by its session key.
    """)
    tester.play("""
        Rename a chat tab to "Plan — launch 🚀" (an em dash and an emoji). Then ask the agent to
        remember a lesson from this chat (the learn_add tool).
    """)
    tester.play("Choose a custom colour for a chat with the colour picker, then reload the page.")
    tester.play("""
        Open a chat that links five or more pull requests. Click the "+N" chip, then hide all chips
        from the chat's menu.
    """)
    tester.play("""
        In Settings find Title Lines and Preview Lines for session cards. Change both and look at
        the sidebar.
    """)

    tester.check("""
        The row shows a fork icon, and the fork is created with a copy of the transcript.
    """)
    tester.check("""
        The fork is pinned and has the same tags, project directory, agents and steering. Its title
        comes from the newest question, and the parent is unchanged.
    """)
    tester.check("""
        The long fork is refused with a 400 error called fork_corpus_too_large, and the remote
        session is refused as read-only.
    """)
    tester.check("The final set of tags matches the last click and nothing flickers.")
    tester.check("""
        Only the refused rename reverts, in that row. The name the user typed during Generate title
        wins.
    """)
    tester.check("""
        The title becomes an inline field. Enter saves, Escape keeps the old name, and focus returns
        to the row.
    """)
    tester.check("The row shows a working state, then a new title.")
    tester.check("""
        The stale automatic title may refresh after turns 8 and 24, and the title you set by hand is
        kept.
    """)
    tester.check("""
        The board shows the chat in the Review column. The agent is refused when it tries to set the
        human-only tag and says why.
    """)
    tester.check("""
        The new tag colour shows on every chat carrying that tag. The project tag is applied by
        itself. The Untagged column holds only chats with no tag.
    """)
    tester.check("The tag picker closes and the context menu of the second row opens.")
    tester.check("""
        A title is never "KEEP" or "SKIP…" at any turn. A value below 4 for
        title_refresh_every_turns is raised to 4, so titles re-check on turns 1, 4, 8 and not on
        turn 3.
    """)
    tester.check("""
        After Back, the draft is dropped and no chat is renamed. After a click on another row, the
        blur saves the new name on the original chat, and the chat you switched to is never renamed.
    """)
    tester.check("""
        A fresh profile starts in list view. The board has running and needs-input columns by live
        state, and the other columns are unchanged when a folder is collapsed in one column.
    """)
    tester.check("""
        The chat shows as "Untitled session" in the command bar, tabs, sidebar, notifications and
        pickers, and the key finds it.
    """)
    tester.check("""
        The lesson saves and the agent confirms it, with the title containing the dash and the
        emoji.
    """)
    tester.check("The chosen custom colour is still applied after the reload.")
    tester.check("""
        At most three chips show, then "+N" expands the rest. Hiding asks for confirmation and then
        the chips are gone with no page refresh.
    """)
    tester.check("The sidebar cards use the chosen number of title lines and preview lines.")

    tester.look_for("A title that the dashboard overwrote after you set it.")
    tester.look_for("Anything the fork lost from the parent.")
    tester.look_for("Focus after an inline rename.")
    tester.look_for("Titles that are an instruction word, a quote, or the agent's own commentary.")
    tester.look_for("A rename draft that reappears on the wrong chat after switching.")
