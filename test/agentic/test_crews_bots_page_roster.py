"""Story crews-bots-page-roster, for an AI tester. It has no gate, so it only reports. README.md says how to read it.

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
        Before the story, make three extra Bots that were never chatted with: "Nightly" and
        "Weekly", each with only a scheduled job (no goal, no Heartbeat), and "Pulse", with only
        Heartbeat turned on at its shortest interval.
        """,
        """
        Before the story, give a Bot named "Atlas" a goal and a running watch loop, and leave it
        running.
        """,
        """
        Before the story, make a Bot named "Scout" and a Bot named "Vault" that has its own private
        memory store, and put one note in the Global memory store ("Global note: tea at four").
        """,
        """
        When the last step says so, make the folder of Vault's private memory store unreadable (for
        example chmod 000 on that folder), and restore it after the story.
        """,
    ],
    known_issues="""
        #6885 #8546 #9553 #10065 #11121 #11376 #11659 #12224 #12755 #14865 #15085 #15277 #16846
        #17808 #17844 #17910 #18318 #18531 #18805 #19122 #19230 #19258 #19346 #20392 #20476 #20611
        #22296 #24716 #24987
    """,
)
@linux
@agentic.budget(minutes=55)
@agentic.variant(
    "second-browser-tab",
    change="""
        Open Bots in a second browser tab. Create a Bot in the first tab; it must appear in the
        second tab without a reload or a duplicate.
    """,
)
@agentic.variant(
    "narrow-window",
    change="""
        Shrink the browser to phone width and repeat the New Bot step and the list reading. The
        dialog and its X, the search box and the list must stay reachable with no sideways scroll.
    """,
)
@agentic.variant(
    "duplicate-display-name",
    change="""
        Give two Bots the same display name through the chat and through the terminal. Both must
        still open the right Bot, because the address uses the key, and the list must make the two
        rows distinguishable.
    """,
)
@agentic.variant(
    "rename-while-bot-is-working",
    change="""
        Ask Scout to rename itself while it is in the middle of a long answer. The name changes once
        the turn ends, the answer is not cut off, and the Undo line still works.
    """,
)
def test_crews_bots_page_roster(tester):
    """I create Bots and the Bots page keeps them in an order I can trust; my Bot keeps its name and
    its memory when I rename it, and never borrows someone else's memory

    As a user who keeps several Bots, I want to create a Bot in one step and find every Bot in a
    stable, correctly ordered list, so that I always reopen the Bot I meant and see which ones need
    me. As a user who gives my Bots names and teaches them things, I want a rename to change only
    what I see, and each Bot to remember only from its own store, so that renaming never loses
    memory and a Bot never answers from the wrong place.
    """
    tester.play("""
        Open Bots in the left rail. Press New Bot and check that the dialog sits on a glass scrim,
        close it with the X, then open it again and create a Bot named "Scout". Without sending
        Scout anything, read the Bots list, open Scout and look at its avatar, its workspace folder
        and what its chat offers.
    """)
    tester.play("""
        Read the Bots list for the three never-chatted Bots: look for a line that counts hidden
        Bots, then type "Nightly" into Search Bots… and clear it. Wait for Pulse to wake once and
        read the list again.
    """)
    tester.play("""
        Set the list to sort by Recent. Send a short message to the Bot that is last in the list and
        go back to the list.
    """)
    tester.play("""
        Compare the row for Atlas in the Bots list with its row in the Bot switcher at the top of a
        chat.
    """)
    tester.play("""
        Open Atlas's chat, go to another page and wait for Atlas to answer, read the list, then open
        Atlas's chat again and leave without typing. Look for the unread dot each time.
    """)
    tester.play("""
        Open Scout. Go to another page, talk to Atlas some other way (for example from the
        switcher), then come back to Scout. Reload the browser, and finally press Back once.
    """)
    tester.play("""
        Start a new chat and open the agent picker with default settings. Read the groups and what
        each entry is called. Pick a template with the browser developer tools' network tab open,
        and look at the chat request it sends.
    """)
    tester.play("""
        On Bots press New Bot three times, naming the Bots "Issue Radar", "运维助手" and "Ops Bot 🚀".
        Read each name in the list and in the chat header, then give "Ops Bot 🚀" a daily scheduled
        job from its profile and read how the job names its Bot; read the address bar while each Bot
        is open.
    """)
    tester.play("""
        Open Scout's chat and type "rename yourself to Harbor". Read the reply and press Undo on the
        line it shows, then ask again and keep the new name.
    """)
    tester.play("""
        In a terminal on the same machine, run kirocrew agent update with Scout's key (shown in its
        profile) and --display-name "Harbor Light", look at the Bots list, then run it again with
        --display-name "" and look again. Open Scout's memory before and after.
    """)
    tester.play("Open Vault's profile and press its Memory tile.")
    tester.play("""
        Open an existing chat that already has several messages and try to switch it to Vault from
        the agent picker.
    """)
    tester.play("""
        Start a new chat, pick Vault in the picker and ask "Which memory are you using?" before
        anything else.
    """)
    tester.play("""
        Tell Vault "We decided to ship on Thursday." Start another new chat with Vault and ask "What
        did we decide about shipping?" Then ask the operator to make Vault's memory store
        unreadable, start one more chat with Vault and ask the same question again. Open the Global
        memory page afterwards.
    """)

    tester.check("""
        The New Bot dialog sits on a glass scrim and the X closes it without creating anything; the
        second attempt creates Scout in one step, with no extra page to finish. Scout is listed at
        once, even though it has never sent or received a message; it has an icon avatar and a
        workspace folder of its own, different from every other Bot; its chat offers a goal card.
    """)
    tester.check("""
        The three never-chatted Bots are not listed; the list says how many are hidden ("N hidden")
        and typing Nightly in Search Bots… shows it; Pulse appears in the list after its first wake,
        because the wake writes to its chat thread.
    """)
    tester.check("The Bot that received the message moves to the top of the Recent sort.")
    tester.check("""
        Atlas has the same row in the list and in the switcher, and both show the on-watch ring and
        the goal cue.
    """)
    tester.check("""
        An unread dot appears only when Atlas posts a real message and disappears once the chat is
        opened; a patrol status line alone never sets it.
    """)
    tester.check("""
        Scout reopens each time: after leaving, after talking to Atlas another way and after the
        reload, the page shows Scout and the address ends with ?member=Scout; one press of Back
        leaves the Bots page instead of looping through Bots.
    """)
    tester.check("""
        Templates are listed under "Custom agents"; Bots that keep their own memory may be listed
        under "Bots", while Bots that are covered and the stock default agent are not shown; picking
        a template starts a plain chat, the request says agent_kind is "template", and no new Bot
        appears in the Bots list.
    """)
    tester.check("""
        All three names are accepted and shown exactly as typed, including the Chinese characters
        and the emoji, in the list and in the header; the address bar and the job use the Bot's
        short key, not the displayed name.
    """)
    tester.check("""
        Scout is shown as Harbor in the list, header and chat, the chat shows a line saying what
        changed with an Undo, and Undo brings the old name back.
    """)
    tester.check("""
        The Bots list shows "Harbor Light" and then goes back to the key when the name is emptied;
        Scout's key stays the same and its memory entries are the same before and after.
    """)
    tester.check("""
        The Memory tile opens the memory page on Vault's own store, and the page says so.
    """)
    tester.check("""
        The switch is refused with a message that tells the user to open a new conversation (a 409),
        and the existing chat keeps all its messages and its old agent.
    """)
    tester.check("""
        Vault answers that it is using its private store from the first turn, with no turn that used
        the shared store.
    """)
    tester.check("""
        Vault recalls "ship on Thursday" from its own store in the new chat. After the store is
        unreadable, Vault says plainly that it cannot reach its memory and does not answer from the
        Global store or from another Bot; the Global memory page still shows only "Global note: tea
        at four".
    """)

    tester.look_for("A Bot that exists but is missing from the list until it is chatted with.")
    tester.look_for("A Bot opening on an old chat instead of the one in the address bar.")
    tester.look_for("""
        The same Bot appearing twice, once under "Custom agents" and once under "Bots".
    """)
    tester.look_for("""
        A rename that leaves the old name in one place, such as the page title or the switcher.
    """)
    tester.look_for("A Bot that quietly answers from shared memory when its own store fails.")
