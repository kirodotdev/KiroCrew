"""Story firstrun-chapters-first-mate, for an AI tester. It has no gate, so it only reports. ../../README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic


@agentic.story(priority="P0", sign_in="builder_id", also={"tier": "rc", "persona": "new-user"})
@agentic.machines("macos-arm64", "ubuntu-24.04-min", "windows-11")
@agentic.budget(minutes=20)
@agentic.variant(
    "reload-mid-tour",
    change="""
        Reload the browser halfway through the customize screens. The user should return to where
        they were, with answers kept.
    """,
    known_issues="#20581",
)
@agentic.variant(
    "never-signed-in",
    change="""
        Gateway installed but never signed in. The user should be asked to sign in before or at the
        greeting, and never told their session expired.
    """,
    machines=["macos-arm64", "ubuntu-24.04-min", "windows-11", "ubuntu-24.04-server"],
    preconditions={"machine": "crew-installed"},
    known_issues="#29699 #29755",
)
@agentic.variant(
    "replay",
    change="""
        After finishing, open /onboarding and replay the flow. Check it does not create a second
        first mate.
    """,
)
@agentic.variant(
    "keyboard-only",
    change="""
        Use only the keyboard (Tab, Shift+Tab, Enter, Space, the arrow keys, Escape) from sign-in to
        the first reply. Every control must be reachable in a sensible order, show where focus is,
        and keep focus on the new screen after each step.
    """,
)
@agentic.variant(
    "kiro-theme-tour",
    change="""
        Look at the colors and theme of the first-run screens and of the tour that ends them
        (Schedule, Apps, Sessions). Reload the browser in the middle of that tour, then open
        /onboarding and play it again. The screens and the tour use the Kiro theme with no leftover
        theme from an earlier install, the tour resumes at the same step after the reload, and
        /onboarding plays it again from the start.
    """,
    known_issues="#12 #83 #20582",
    also={"tier": "manual"},
)
@agentic.variant(
    "bot-welcome-in-other-language",
    change="""
        Set the dashboard language to German (or Japanese) before creating anything. On Bots, press
        New bot in the switcher at the top, type a name, leave the rest as it is and create it: its
        chat opens.
        Then ask it to track a small goal and turn on its check-ins. Its welcome message and its
        replies about the goal and the check-ins must be written in that language, with no English
        sentences left in them, and a Bot created afterwards in English still welcomes the user in
        English. Do not wait for the first check-in: it starts up to 59 minutes after its time and
        may write nothing in the chat. If one writes there during the run, it must be in that
        language too.
    """,
    known_issues="#24966",
    also={"tier": "manual"},
)
@agentic.variant(
    "crews-and-bots-after-first-run",
    change="""
        Go through the first-run screens, then do these in place of the other main steps. Step 1: On
        this fresh data home, open Bots in the left rail. The one Bot there opens by itself. Read
        its chat before typing anything, then choose Show the full roster in the switcher at the top
        and read the list. Step 2: Answer the Bot's question about what to call it with a new name
        (for example "Scout"), read its reply, then leave for another page and open the Bot again.
        Step 3: Read every label on the Bots page, its New bot dialog and the page header, and note
        each place that says Mate, Mates or crewmate instead of Bot or Bots. Step 4: Open the side
        panel with the Dashboard & files button in the Bot's header and note which tab it lands on,
        then click the pill in the header. Check 1: No intro dialog or welcome modal opens in front
        of Bots on a fresh data home, and the list shows exactly one entry, named "Bot". Check 2:
        The Bot speaks first with "Hi! I'm your first bot." once, without the user typing, and asks
        what to call it. Check 3: Answering with a name renames the Bot in the list, the header and
        the chat; the second visit opens as an ordinary landing, with no repeated greeting or name
        question. Check 4: Every label on the Bots page, in its dialogs and in the header says "Bot"
        or "Bots", or "bot" after another word (for example "New bot" and "Search bots…"), never
        "Mate", "Mates" or "crewmate". Check 5: The first Bot opens with its side panel closed, and
        the panel opens on its Dashboard tab. The header pill opens a profile card with the tabs
        Sessions, Schedules, Goals and Profile.
    """,
    known_issues="#17156 #23222 #24987 #18406 #18904 #27563 #20965 #26452 #15280 #16317 #24966",
    also={"tier": "manual"},
)
@agentic.variant(
    "apps-after-first-run",
    change="""
        After the first-run screens, open the sidebar and the Apps page. The sidebar shows only the
        core surfaces, with no Task Runner and no Channels row, and no built-in app is enabled. Cmd
        or Ctrl and K opens the Command Bar. Apps offers Discover (/apps) and Library
        (/apps/library).
    """,
    known_issues="#985 #4890 #6213",
    also={"tier": "manual"},
)
def test_firstrun_chapters_first_mate(tester):
    """First run in the dashboard, through the First Mate welcome

    As a new user who has just installed and signed in, I want the first-run screens to set Kiro
    Crew up for me and my first mate to introduce itself when I open it in Bots, so that I
    understand what it can do and end up in a working chat.
    """
    tester.play("Open the dashboard for the first time on this machine.")
    tester.play("""
        Go through every first-run screen in order (how to start, import, customize, schedule, apps,
        sessions), choosing defaults and reading each one. Import shows only when it finds the setup
        of another agent on this machine.
    """)
    tester.play("""
        Open Bots in the left rail. The one Bot there, your first mate, opens by itself. When it
        greets you, answer its questions (give it a name when asked).
    """)
    tester.play("Follow the mate's tour of its tabs if it offers one.")
    tester.play('Ask the mate "What can you do for me today?" and read the reply.')

    tester.check("""
        Every first-run screen says why it is asking, and can be skipped or finished without a dead
        end.
    """)
    tester.check("""
        The mate's greeting is a real reply (not an error or placeholder) that arrives within 30 s
        of opening its chat, asks for its name, explains what a Bot is, and says that it shows you
        around once it has a name.
    """)
    tester.check("The tour lands on the tabs it names.")
    tester.check("The final reply is useful and specific to Kiro Crew.")
    tester.check("Total time from first page to a useful reply is under 5 minutes.")

    tester.look_for("Changelog modal or feature video stacked on top of the first-run screens.")
    tester.look_for("""
        Any screen that assumes the user knows a term ("harness", "ACP", "Bot") without explaining
        it.
    """)
