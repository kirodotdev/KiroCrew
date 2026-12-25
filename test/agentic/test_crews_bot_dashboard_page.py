"""Story crews-bot-dashboard-page, for an AI tester. It has no gate, so it only reports. README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic

from .presets import linux


@agentic.story(
    priority="P1",
    sign_in="idc",
    operator_steps=[
        """
        Before the story, make a Bot "Atlas" that works as the conductor (it has the default
        conductor page), a brand-new Bot "Pebble" that has never been given a page, and a Bot
        "Marsh" that has a goal and uses a template page.
        """,
        """
        Before the story, seed an older dashboard page for a Bot "Relic" that was stored in the old
        block format (a view with blocks).
        """,
    ],
    known_issues="#19706 #21191 #20370 #20974 #21296 #20048 #22560 #23212 #23209 #23576 #23203",
)
@linux
@agentic.budget(minutes=35)
@agentic.variant(
    "two-tabs-open",
    change="""
        Keep Pebble's Dashboard tab open in a second browser tab while the first tab asks Pebble to
        apply and roll back a page. Both tabs must show the same page without a reload.
    """,
)
def test_crews_bot_dashboard_page(tester):
    """My Bot builds its own Dashboard page, and I can change it, undo it and answer from it

    As a user who wants one page that shows what my Bot is doing, I want the Bot to save and change
    its own Dashboard tab and keep it up to date, so that I can see its state and answer its
    questions without reading the whole chat.
    """
    tester.play("""
        Open the Dashboard tab for Atlas and then for Pebble. On Pebble's page, read what is offered
        and look at the count next to "Needs you".
    """)
    tester.play("""
        Ask Pebble "Save a page with the heading Hello Dashboard and a list of today's tasks, and
        apply it." Look at the Dashboard tab, then ask "Roll that back" and look again.
    """)
    tester.play("""
        Ask Pebble "Put a card in Needs you asking which colour I prefer, red or blue." Open the
        Dashboard tab, then answer "blue" in the chat and look at the tab again.
    """)
    tester.play("""
        Open the Dashboard tab for Marsh, which has a goal on a template page. Read the offer card,
        answer Yes, and then restart the gateway and open the tab again.
    """)
    tester.play("""
        Ask Pebble to run one background job with no goal ("Count the files in my home folder").
        Wait for the message that starts with [Worker report] and open the Dashboard tab.
    """)
    tester.play("""
        Open the Dashboard tab for Relic, look at what it shows, edit one line and save, and open it
        once more.
    """)

    tester.check("""
        Atlas opens on the conductor's default page. Pebble shows suggestions with a face and three
        prompts to click, and the "Needs you" count only counts items that are still open.
    """)
    tester.check("""
        The new page shows at once after "apply", without a reload, and "roll back" brings the
        previous page back.
    """)
    tester.check("""
        The card shows in Needs you with the count raised by one, and after the answer in the chat
        the card folds away and the count goes down by one.
    """)
    tester.check("""
        The offer card appears once; Yes builds the page from the template; after the gateway
        restart the offer card appears again.
    """)
    tester.check("The Dashboard page is updated and lists the worker that ran the job.")
    tester.check("""
        The old page shows as readable sections instead of an error or blank page; after saving, the
        page opens as a normal HTML page.
    """)

    tester.look_for("A page that needs a reload to show a Bot's change.")
    tester.look_for("A Needs-you count that stays after the question is answered.")
