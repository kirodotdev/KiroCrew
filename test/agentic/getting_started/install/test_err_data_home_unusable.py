"""Story err-data-home-unusable, for an AI tester. It has no gate, so it only reports. ../../README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic


@agentic.story(
    priority="P1",
    sign_in="builder_id",
    preconditions={"machine": "crew-installed"},
    variants_only=True,
    also={"tier": "nightly", "persona": "new-user"},
)
@agentic.machines("ubuntu-24.04-min", "macos-arm64", "windows-11")
@agentic.budget(minutes=15)
@agentic.variant(
    "files-owned-by-root",
    change="""
        Before the story, as root, make the files in the user's data folder (~/.kiro/crew) belong to
        root, the state that running Kiro Crew once with sudo while it kept the user's home folder
        (for example `sudo -E kirocrew gateway`) leaves behind. Then start Kiro Crew as the user.
        The message must say the files belong to another account and give the command that hands
        them back.
    """,
    machines=["ubuntu-24.04-min", "macos-arm64"],
)
@agentic.variant(
    "not-writable",
    change="""
        The data folder exists and belongs to the user, but the user cannot write to it (its
        permissions were set read-only, as a restored backup or a read-only mount can leave it).
        Start Kiro Crew. It must refuse to start with a clear message, not a traceback.
    """,
    machines=["ubuntu-24.04-min", "macos-arm64"],
    known_issues="#29826",
)
@agentic.variant(
    "config-syntax-error",
    change="""
        Before the story, config.json in the data folder was edited by hand and left with a syntax
        error (one missing comma), as pasting a snippet from a guide can leave it. Start Kiro Crew
        and open the dashboard. The start message or the dashboard must name the file and the line,
        the first-run screens must still be skippable, and changing the theme in the dashboard must
        not wipe the user's other values.
    """,
)
@agentic.variant(
    "config-written-with-bom",
    change="""
        The user finished the first-run screens and changed the theme yesterday. Before the story,
        config.json was rewritten with Windows PowerShell 5.1's `Set-Content -Encoding UTF8`, which
        adds a byte-order mark, the way a PowerShell snippet changes a value. Start the app.
        Settings must load as they were, and the first-run screens must not come back.
    """,
    machines=["windows-11"],
    preconditions={"machine": "crew-signed-in"},
)
@agentic.variant(
    "config-non-utf8-byte",
    change="""
        Before the story, save config.json in the data folder (~/.kiro/crew) with a stray non-UTF-8
        byte inside a string value (for example the latin-1 letter é written as the single byte
        0xE9, as an editor that defaults to latin-1 leaves behind), and note the file's checksum.
        Start Kiro Crew. The start message or the dashboard must say that config.json cannot be read
        as UTF-8 text, name the file, and say how to fix it; no traceback may appear and the gateway
        must keep running. Then change one setting in the dashboard (the theme). Saving must refuse
        with a clear reason or repair the file only after saying so; the original bytes must never
        be silently replaced with defaults: the file's checksum afterwards must equal the one noted
        before, unless the dashboard said it repaired the file.
    """,
    machines=["ubuntu-24.04-min", "macos-arm64"],
    known_issues="#29237",
    also={"tier": "manual"},
)
def test_err_data_home_unusable(tester):
    """Kiro Crew cannot use its data folder or settings file when it starts

    As a new user whose Kiro Crew data folder or settings file got into a bad state in my first days
    (a command run with sudo, a folder I cannot write, a settings file I edited by hand), I want
    Kiro Crew to tell me which file or folder is the problem and the one thing to do about it, so
    that I can fix it without reinstalling or losing what I already set up.
    """
    tester.play("""
        Kiro Crew was installed with the README's one-line install (the desktop app on Windows) and
        started once. Set up the condition the variant names before the story starts.
    """)
    tester.play("""
        Start Kiro Crew the way the installer said (`kirocrew gateway`, or open the app) and read
        everything the terminal or the window prints.
    """)
    tester.play("Try to open the dashboard and reach the first-run screens or a chat.")
    tester.play("""
        When something fails, read the message and do exactly what it says. Count the attempts until
        the dashboard works.
    """)
    tester.play("""
        Once it works, change one setting in the dashboard (the theme), stop Kiro Crew, start it
        again, and check the setting is kept.
    """)

    tester.check("""
        The problem is reported within 10 s of starting, in one message that names the file or
        folder and what is wrong with it (owned by another account, not writable, not valid JSON at
        a given line), in the user's words (rubric M1, M3).
    """)
    tester.check("""
        The message gives the one fix for this OS as a command the user can paste, or a button in
        the dashboard; it never says only "permission denied" or "internal error" (rubric M2, M5).
    """)
    tester.check("No traceback is shown for any of these states (rubric M4).")
    tester.check("""
        After the fix, Kiro Crew starts with what the user had before (settings, sign-in, chats),
        and nothing tells them to reinstall (rubric M6).
    """)
    tester.check("""
        A settings file that cannot be read is never silently replaced with defaults; saving a
        setting in the dashboard either fixes the file or refuses and says why.
    """)
    tester.check("""
        The first-run screens can always be finished or closed, even while the settings file cannot
        be saved.
    """)

    tester.look_for("""
        Today an unusable data folder can end the start with "❌ Cannot persist state: …"; record
        what follows the colon and whether it names a fix.
    """)
    tester.look_for("""
        Whether `kirocrew doctor` names the same file and the same fix as the start message.
    """)
    tester.look_for("""
        Every message that points at a path, and whether that path exists on this OS.
    """)
