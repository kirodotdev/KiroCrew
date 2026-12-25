"""Story sessions-folders, for an AI tester. It has no gate, so it only reports. README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic

from .presets import linux_mac_and_windows


@agentic.story(
    priority="P1",
    sign_in="builder_id",
    operator_steps=["Turn the network off for the offline check and turn it back on after."],
    known_issues="""
        #620 #716 #1211 #2187 #4617 #4653 #5432 #5499 #6465 #6877 #7353 #7721 #9764 #10068 #10396
        #10805 #11851 #12013 #13380 #13545 #13916 #14099 #14111 #14550 #15090 #15442 #15753 #15765
        #16365 #17084 #18057 #18130 #18844 #19222 #19853 #21999 #22741 #23009 #23074 #23100 #23436
        #25452 #25627 #30802
    """,
)
@linux_mac_and_windows
@agentic.budget(minutes=90)
@agentic.variant(
    "rtl-or-long-names",
    change="""
        Give folders very long names and names in a right-to-left language (for example Arabic). The
        sidebar rows, the pinned header and the board lanes must not overflow or flip the icon to
        the wrong side.
    """,
)
def test_sessions_folders(tester):
    """Sort my chats into folders that carry their own agent, project and tags; organize my chats in
    folders, from creating a folder to cleaning up

    As someone who groups chats by project, I want folders that create, move and order chats the way
    I expect, so that new chats land in the right place and carry the right setup. As someone with
    dozens of chats, I want to create, nest, hide, pin and clean up session folders and to see them
    stay in step across tabs, so that I can find a chat again without scrolling a flat list.
    """
    tester.play("Create a folder with the project directory set to ~/.ssh and press Save.")
    tester.play("""
        Create a folder with a default agent, a project directory (a small repo) and two tags. Press
        the "+" on the folder header.
    """)
    tester.play("""
        In Settings choose a default sidebar folder. Press New, then Alt+Shift+N. Then open a chat
        inside a different folder and press Alt+Shift+N there.
    """)
    tester.play('Open a filed chat, open the header "Move to folder" menu and choose the root.')
    tester.play("Drag a session into a folder and press Undo in the toast.")
    tester.play("Make a nested folder. Drag a session onto the header of its parent folder.")
    tester.play("""
        Open a session's menu, choose Move to folder → New folder…, name it and press Create. Turn
        the network off and repeat.
    """)
    tester.play("""
        Drag three folders to a new order and reload. Create folders named "02. B", "10. C" and "01.
        A", then sort the folders by Name.
    """)
    tester.play("Type a folder's name in the sidebar search, then in Cmd+K (Ctrl+K).")
    tester.play("""
        Start a new top-level chat, send a message so it gets a title, and read the prompt. Press
        "Move it". Send three more messages in another new top-level chat and then a fourth.
    """)
    tester.play("Pin a tall folder that sits near the end of the list and collapse it.")
    tester.play("""
        Switch to the board view. Drag a foldered card to "Drop here". Right-click a folder header.
    """)
    tester.play("Collapse a folder. Open a chat inside it and press Fork.")
    tester.play("""
        In the sessions sidebar (list view) create a folder named "Alpha" and type the folder emoji
        "📁" as its icon. Create a second folder "Beta" and type "ab" as the icon, then try two
        emoji. Create a third folder "Delta" and leave the icon empty.
    """)
    tester.play("""
        Make a folder "Work" with a subfolder "Child". Ask the agent (or send the folder API call)
        to make "Work" a child of its own subfolder "Child". Then create a folder "Alpha" and a
        sibling folder "alpha" in different places, and ask the agent to move "Alpha" next to the
        sibling "alpha".
    """)
    tester.play("""
        Ask the agent to delete an empty folder, then to delete a folder that still holds a chat.
        Then ask it to move a folder before one of its siblings.
    """)
    tester.play("""
        Use the folder menu to hide a folder. Switch to board view and look at every lane. Then move
        a chat into a hidden folder that is empty.
    """)
    tester.play("""
        Open Settings → Chat and find the empty-folder option. Make three empty folders, then click
        "Clean up empty folders".
    """)
    tester.play("""
        Put 30 or more chats in one folder and scroll the sidebar. Right-click the folder header.
        Click the thin connector line beside the folder's chats.
    """)
    tester.play("""
        Open the dashboard in a second browser tab. Create a folder in the second tab and watch the
        first tab without reloading. Then collapse a folder holding many chats.
    """)
    tester.play("""
        Switch the sidebar to flat view and collapse a folder. Then search for the title of a chat
        inside that folder.
    """)
    tester.play("""
        Set the dashboard setting for the session folder root (dashboard.session_folder_root) to a
        path you own, then open a new unnamed chat and look at its project.
    """)
    tester.play("""
        With two browser tabs open on the same crew, wait for a folder suggestion to appear and
        answer it in the first tab. Look at the second tab.
    """)
    tester.play("""
        Open a folder's settings and set a default first prompt. Click the folder's "+" to start a
        chat. Then click the "+" on one of its subfolders.
    """)
    tester.play("""
        Open a folder's menu and choose Pin folder. Filter the sidebar by a status chip and by a
        tag. File a new chat into the folder, then choose Unpin.
    """)
    tester.play("""
        On a crew that has hundreds of chats, scroll the sidebar from top to bottom and drag one
        chat onto a folder.
    """)

    tester.check("The folder is rejected with a message, and nothing is created.")
    tester.check("""
        The new chat appears already filed in the folder at once, with the folder's agent, project
        directory and tags.
    """)
    tester.check("""
        New and the shortcut create the chat in the default folder, a chat inside a folder makes the
        next one in that folder with its agent, and the folder is expanded.
    """)
    tester.check("The session leaves the folder and shows at the root.")
    tester.check("A toast with Undo appears, and Undo puts the session back.")
    tester.check("The session is filed in the parent folder.")
    tester.check("""
        The folder is created and the session moves into it. Offline, Create is held and gives the
        reason.
    """)
    tester.check("""
        The folder order is kept after the reload, and Name sort gives 01, 02, 10, and it persists.
    """)
    tester.check("""
        A "Search Folders" row appears. Selecting it jumps to the folder and unhides it.
    """)
    tester.check("""
        A card "Move this session to this folder?" shows with a folder picker, Move it files the
        chat, and the card is still shown after three sends and gone on the fourth.
    """)
    tester.check("There is no blank lane and the list does not jump.")
    tester.check("The card leaves its folder, and the folder menu opens on right-click.")
    tester.check("""
        The forked child is visible, titled and in the folder, and the folder is expanded.
    """)
    tester.check("""
        The single emoji is accepted as the icon. "ab" and two emoji are refused with a hint in the
        dashboard language, and the hint clears as soon as the text is edited. A folder with no icon
        shows the default folder glyph at once, with no model call and no wait.
    """)
    tester.check("""
        Moving a folder under its own child is rejected and nothing moves. Moving a folder next to a
        sibling with the same name in a different case fails with a folder_name_exists conflict
        (409) that the agent reports in plain words.
    """)
    tester.check("""
        The empty folder is removed. The folder that still holds a chat is refused with a reason and
        keeps its chat. The move changes the order shown in the sidebar.
    """)
    tester.check("""
        The hidden folder is absent from every board lane and the sidebar says how many folders are
        hidden ("N folders hidden"). When a chat is moved into the hidden empty folder, the folder
        reappears.
    """)
    tester.check("""
        The empty-folder option is one row that cannot be clicked but can be dragged to reorder.
        "Clean up empty folders" removes all empty folders in a single step.
    """)
    tester.check("""
        The folder header stays pinned at the top while its chats scroll and the rows stay within
        the sidebar width. Right-click on the header opens the ⋮ menu. Clicking the connector line
        collapses the folder.
    """)
    tester.check("""
        The new folder shows up in the first tab without a reload. Collapsing a large folder leaves
        no blank scroll area below the list.
    """)
    tester.check("""
        In flat view the collapsed folder's chats are hidden, and search still finds the chat inside
        it.
    """)
    tester.check("""
        The new chat's project is the folder root followed by the date and six hex characters, in
        the form root/YYYY-MM-DD-xxxxxx.
    """)
    tester.check("""
        Once the suggestion is answered in one tab it disappears from the other tab as well.
    """)
    tester.check("""
        The new chat from the folder "+" opens with the default first prompt filled in and not sent.
        The chat from a subfolder "+" opens with an empty composer.
    """)
    tester.check("""
        While pinned, the folder's chats stay listed under the status and tag chips, including the
        chat filed afterwards. Unpin restores the normal behaviour.
    """)
    tester.check("""
        Scrolling stays smooth with hundreds of chats and the drag onto the folder works.
    """)

    tester.look_for("A chat that shows under Unfiled for a moment before its folder.")
    tester.look_for("A folder that stays collapsed after an action that should expand it.")
    tester.look_for("Any dropped chat that does not match the drop target.")
    tester.look_for("""
        Folder names or icons that look right in the sidebar but revert after a reload.
    """)
    tester.look_for("""
        A folder that stays hidden or collapsed in one browser tab after another tab changed it.
    """)
    tester.look_for("Drag handles that appear only on hover and are missed on a touch screen.")
