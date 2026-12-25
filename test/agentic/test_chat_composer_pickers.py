"""Story chat-composer-pickers, for an AI tester. It has no gate, so it only reports. README.md says how to read it.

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
        Before the story, give the tester a disposable project named pickers-demo with folders docs/
        and src/ (src/main.py and src/util.py in it), a .github/ folder and a .git folder.
        """,
        """
        Make sure the agent has at least one skill the tester can pick with $, and that another
        agent has a skill with a different name, so the list can be checked.
        """,
        """
        Prepare a saved-workflow candidate: a two-step workflow the tester can save under the name
        "Release check".
        """,
        """
        For the wedged-gateway-menus variant, make the gateway stop answering menu requests on
        request and restore it afterwards.
        """,
        """
        For the near-context-limit variant, use a model with a small context window (for example
        8k), or fill the chat to about 85% before the paste.
        """,
        "For the chinese-ime variant, have a Chinese input method installed on the host.",
    ],
    known_issues="""
        #2272 #2287 #5036 #5052 #19147 #17929 #14771 #14931 #7418 #7062 #5678 #6314 #22409 #11643
        #10579 #1491 #20936 #19459 #22211 #20004 #23767 #23915 #25458 #14759 #14933 #29666
    """,
)
@linux
@agentic.budget(minutes=45)
@agentic.variant(
    "chinese-ime",
    change="""
        In the project with the .github folder, type "@.git": the list must suggest ".github/". Type
        "$": the list must show only the skills of the agent this chat uses, not other agents'
        skills. Switch to a Chinese input method and type the full-width yen sign "￥" in an empty
        composer: the skills list must open as it does for "$".
    """,
    known_issues="#5678 #6314 #22409",
)
@agentic.variant(
    "wedged-gateway-menus",
    change="""
        Ask the operator to make the gateway stop answering menu requests. Type "/" in an empty
        composer and wait: after about 15 seconds the menu must say it failed to load, not spin
        forever. Type "$" the same way. Press Enter while a menu is loading: the Enter must not be
        swallowed, and the typed text must send or the menu must say why not.
    """,
    known_issues="#7418 #7062",
)
@agentic.variant(
    "optimize-during-turn",
    change="""
        Use a real model. Send "Write a 600-word story about a lighthouse." and, while it is
        writing, type "make a plan for the garden" in the composer, click + and then Optimize. The
        draft must be rewritten with no new requirements added. Press Escape while it is optimizing:
        only the optimize stops, and the running turn goes on.
    """,
    known_issues="#23767 #23915 #25458",
)
@agentic.variant(
    "near-context-limit",
    change="""
        Use the small-context model or the nearly full chat from the operator. Paste enough text to
        reach or pass the context limit and press Enter. A warning at about 90% must appear and the
        first Enter must be held, and a second Enter must send the message.
    """,
    known_issues="#14759 #14933",
)
def test_chat_composer_pickers(tester):
    """Composer pickers and helpers: @ mentions, $ skills, / commands, model picker, optimizer and
    context meter

    As someone who points my agent at files, skills and saved workflows from the composer, I want
    the @, $ and / pickers to insert what I chose, to leave text alone when nothing matches, and the
    optimizer and context meter to keep my draft intact, so that I can compose precise requests
    quickly without losing a mention or a draft.
    """
    tester.play("""
        Open the project pickers-demo and start a new chat. Type "Look at @docs" and pick the docs
        folder from the list. Switch to another chat in the sidebar and back. Then press Backspace
        in the composer until the whole @docs token is gone.
    """)
    tester.play("""
        Type "@src/ma", pick src/main.py. Select across the whole mention with the mouse and type
        "x". Pick the mention again, select it and cut it with Ctrl+X (Cmd+X on macOS), then paste
        with Ctrl+V. Pick it again, select some other typed text and drag it over the mention. Pick
        it once more, and press Backspace right after it.
    """)
    tester.play("""
        Clear the composer, type "compare these with" and put the caret in the middle of that text.
        Open the Files panel and drag the row src/util.py into the composer at the caret.
    """)
    tester.play('Clear the composer, type "./" and press Tab twice.')
    tester.play("""
        Clear the composer, type "$", pick a skill from the list and read the composer. Clear it,
        type "$../../etc/passwd" and send it.
    """)
    tester.play("""
        Send "/xyz" and press Enter. Send "$nomatch" and press Enter. Send "@nomatch" and press
        Enter.
    """)
    tester.play("""
        Type "which model is this" in the composer and, before sending, open the model picker and
        pick a different model.
    """)
    tester.play("""
        Open Settings and turn on both context meter toggles. In the chat, make the composer narrow
        by dragging the window or the split divider until it is under 400 px wide, and read the
        meter.
    """)
    tester.play("""
        Type "Read @src/ and @src/main.py and summarise what changed" and click + then Optimize.
        Wait for it to finish. Then type "Check https://example.com/page?key=EXAMPLEKEY123 and say
        what it is" and click Optimize. Then type a draft of 5 sentences, click Optimize and press
        Cancel while it runs.
    """)
    tester.play("""
        Open Workflows, save the prepared two-step workflow as "Release check", and go back to the
        chat. Type "/workflow " and pick "Release check" from the list.
    """)

    tester.check("""
        The @docs token becomes a folder chip, the chip is still there after switching to another
        chat and back, and deleting the token removes the chip with it.
    """)
    tester.check("""
        Typing over, cutting, pasting, dropping onto or backspacing next to a mention removes the
        whole mention and its chip, never half of it.
    """)
    tester.check("""
        Dropping the Files row inserts an @ mention at the drop point, in the middle of the text,
        and uploads nothing.
    """)
    tester.check("""
        The first Tab completes the directory with a trailing "/" and the second Tab shows the next
        level.
    """)
    tester.check("""
        Picking a skill inserts $name and appends the skill's body, and "$../../etc/passwd" loads no
        file.
    """)
    tester.check("""
        "/xyz", "$nomatch" and "@nomatch" each send as an ordinary message on the first Enter.
    """)
    tester.check("""
        Picking a model closes the menu and leaves the caret in the composer with the typed text.
    """)
    tester.check("""
        The meter reads like "NN% · XK/YK" at normal width and shows the percentage only when the
        composer is narrow.
    """)
    tester.check("""
        The optimizer keeps the @ chips and rewrites the rest. When its rewrite would drop or alter
        the URL, the draft is left unchanged. Cancel restores the original draft.
    """)
    tester.check("""
        The slash menu lists saved workflows filtered by the slug typed, and picking one fills
        "/workflow release-check " in the composer.
    """)

    tester.look_for("A chip that disappears or stays after its text is gone.")
    tester.look_for("Any menu that stays open after a choice, or an Enter that does nothing.")
    tester.look_for("A draft that changes when you only opened a menu.")
