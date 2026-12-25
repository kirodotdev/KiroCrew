"""Story sessions-sidebar-order-and-filters, for an AI tester. It has no gate, so it only reports. README.md says how to read it.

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
        Prepare about 20 sessions, a few tagged, a few pinned, one idle for 3 days, and one with a
        pending reply before the run.
        """,
    ],
    known_issues="""
        #8180 #21352 #21346 #4038 #4044 #21519 #7509 #4727 #4773 #4798 #4807 #20603 #3993 #19605
        #16367 #17088 #20589 #6473 #7103 #20637 #6933 #16043 #4212 #13033 #3215 #3222 #4149 #4145
    """,
)
@linux_mac_and_windows
@agentic.budget(minutes=60)
@agentic.variant(
    "second-browser-other-os",
    change="""
        Open the second browser on a different computer pointed at the same crew. Sort and pin order
        should match there as well.
    """,
    machines=["windows-11"],
)
def test_sessions_sidebar_order_and_filters(tester):
    """Find and order my chats in the sidebar with pins, filters and sort

    As someone with a hundred chats, I want the sidebar to hold still where I point, sort and filter
    the way I ask and look the same in every browser, so that I can find any chat in a few seconds.
    """
    tester.play("""
        Hover one sidebar row and keep the mouse on it while another session finishes a reply and
        becomes active. Move the mouse off the row.
    """)
    tester.play("""
        Start long replies in four sessions at once. Watch the sidebar order while they stream and
        after they finish.
    """)
    tester.play("""
        Drag an unpinned session to a new place in the list, read the sort label, and press Undo in
        the toast.
    """)
    tester.play("""
        Pin three sessions. Drag the third pin above the first, reload, then press Alt+ArrowUp on a
        pinned row and open the collapsed flyout.
    """)
    tester.play("""
        Hold Ctrl, and then separately Alt, with several pinned sessions and read the badges. Keep
        holding while another session becomes active.
    """)
    tester.play("""
        Open the sidebar filter menu. Turn on In progress and Unread together, then switch to Not in
        progress.
    """)
    tester.play("""
        In the filter menu choose Tags and pick a tag. Then filter by a model, invert the model
        filter, remove the chip, and reload the dashboard.
    """)
    tester.play("""
        Turn on three filters. Choose Pause all filters, read the list, then choose Resume.
    """)
    tester.play("""
        Pin a session that does not match the current filter. Turn on the Unread filter, then a tag
        filter, then turn both off.
    """)
    tester.play("""
        Open Settings and set the sleeping threshold to 1 day. Read the default value and the
        presets. Find a session idle for 3 days and choose Reveal on the sleeping row.
    """)
    tester.play('With the Recent filter off, open the Recent menu and pick "1 week".')
    tester.play("""
        Create a new empty chat and send nothing. Open Older sessions and look for it, for open tabs
        and for subagent runs.
    """)
    tester.play("""
        Change the sidebar sort to "Sorted by hand" or Name. Open the dashboard in a second browser,
        and reorder the pins there.
    """)
    tester.play("""
        Close the sidebar drawer, or filter out a session, and use Reveal in sidebar on it from the
        chat header.
    """)
    tester.play("""
        Put sessions in two folders and reload the dashboard. Watch the very first paint of the
        sidebar.
    """)

    tester.check("""
        The hovered row does not move while the other session becomes active. The list re-sorts when
        the mouse leaves the row.
    """)
    tester.check("""
        Rows do not reorder while the four turns stream. Once the turns settle, running and queued
        sessions are near the top.
    """)
    tester.check("""
        The sort changes to "Sorted by hand" and Undo restores the previous order and sort.
    """)
    tester.check("""
        The pin order persists after the reload. Alt+ArrowUp moves the pin up, and the flyout shows
        the same order.
    """)
    tester.check("""
        Badges are 1 to 9 and then letters, they follow the on-screen order, and they stay frozen
        while the key is held.
    """)
    tester.check("""
        Only running or unread sessions show. Not in progress hides running ones and clears the In
        progress filter.
    """)
    tester.check("""
        Only tagged sessions and only that model show, the inverted filter works, the chip clears,
        and the filters survive a reload.
    """)
    tester.check("The list widens when filters are paused and the chips return when resumed.")
    tester.check("""
        The pinned session stays visible. The "Pinned · always shown" caption appears only under a
        tag or status filter.
    """)
    tester.check("""
        Old sessions are behind "Show N sleeping sessions" per folder, the 3-day-old session is
        visible at the default 7 days, a 14-day preset exists, and Reveal expands the row.
    """)
    tester.check("Picking 1 week turns the Recent filter on.")
    tester.check("""
        The empty chat is not listed in Older sessions, and open tabs and subagent runs are not
        listed either.
    """)
    tester.check("The second browser shows the same sort and the same pin order.")
    tester.check("""
        The sidebar scrolls to the row and flashes it. A hidden row clears the filter, and the
        filter stays cleared.
    """)
    tester.check("""
        The sidebar is grouped into folders on the first paint, with no flash of an Unfiled list.
    """)

    tester.look_for("Rows that jump under the pointer.")
    tester.look_for("A filter that clears itself or a chip that stays after its filter is off.")
    tester.look_for("The first paint of the sidebar after a reload.")
