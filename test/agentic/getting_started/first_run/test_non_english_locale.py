"""Story firstrun-non-english-locale, for an AI tester. It has no gate, so it only reports. ../../README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic

from ...presets import linux_mac_and_windows


@agentic.story(
    priority="P2",
    sign_in="idc",
    preconditions={"machine": "crew-installed"},
    operator_steps=["Approve the sign-in with the test identity."],
    known_issues="#31490 #31685 #31204",
    also={"tier": "nightly", "persona": "new-user"},
)
@linux_mac_and_windows
@agentic.budget(minutes=30)
@agentic.variant("german", change="German (de).")
@agentic.variant("japanese", change="Japanese (ja).")
@agentic.variant("simplified-chinese", change="Simplified Chinese (zh-CN).")
@agentic.variant(
    "hindi",
    change="""
        Hindi (hi), a language the dashboard ships whose script is not Latin. Also open Settings and
        read every item in its navigation list.
    """,
    known_issues="#29783",
)
@agentic.variant(
    "unsupported-language",
    change="""
        A language the dashboard has no catalog for (for example Dutch). The dashboard should fall
        back to English cleanly and the language setting should say which languages exist.
    """,
)
@agentic.variant(
    "all-languages-and-auto",
    change="""
        After setup, open Settings, then General, then Language. Choose each of the 13 languages and
        then Auto, one after the other, without reloading, and read the page, a date and a number
        each time. The UI, dates and numbers change at once for every language, with no flash of
        English, and Auto names the language the browser reports.
    """,
    known_issues="#692 #852 #14228 #5543",
    also={"tier": "manual"},
)
@agentic.variant(
    "second-tab-follows",
    change="""
        Open the dashboard in a second browser tab. Change the language in the first tab, then look
        at the second tab. The second tab follows the change without a manual reload.
    """,
    known_issues="#3611",
    also={"tier": "manual"},
)
@agentic.variant(
    "french-generated-text",
    change="""
        Set the dashboard language to French (the dashboard.language setting is fr) and start two
        new sessions. Read the home suggestions, the tips, the summaries, the topic tags and the
        session titles. All of them are in French.
    """,
    known_issues="#19301 #19686 #2161",
    also={"tier": "manual"},
)
@agentic.variant(
    "starter-cards-language",
    change="""
        On a fresh install whose browser language is not English, read the starter cards on the
        first screen. The starter cards are in the browser's language, not English.
    """,
    known_issues="#20808",
    also={"tier": "manual"},
)
@agentic.variant(
    "command-bar-translated",
    change="""
        Open the command bar with Cmd or Ctrl and K, and type the words for "New session" in the
        current language. The command bar matches the translated words and lists that command.
    """,
    known_issues="#25760",
    also={"tier": "manual"},
)
@agentic.variant(
    "appimage-cjk-glyphs",
    change="""
        Use the Linux AppImage with the UI left in English. Open a chat that holds Japanese and
        Korean text. Every glyph should draw correctly, with no boxes and no mojibake.
    """,
    machines=["ubuntu-24.04-desktop"],
    known_issues="#17426",
    also={"placement": "desktop-client", "tier": "manual"},
)
def test_firstrun_non_english_locale(tester):
    """First run on a computer set to a language other than English

    As a new user whose computer and browser use German, Japanese or Simplified Chinese, I want
    sign-in and the first-run screens in my language, reading naturally, so that I can set up Kiro
    Crew without switching to English.
    """
    tester.play("""
        Set the OS and browser language to the variant's language before the story starts.
    """)
    tester.play("""
        Open the dashboard for the first time. Sign in with company SSO and go through every
        first-run screen with defaults.
    """)
    tester.play("""
        Send "Say hello and tell me one thing you can do for me." written in the variant's language.
    """)
    tester.play("""
        Open Settings → Remote Crew → Set up a new Crew and read the AWS checks and the crew sign-in
        text, without launching anything.
    """)
    tester.play("Find the language setting, switch to English, reload, then switch back.")

    tester.check("""
        Every screen uses the browser's language without being asked, including sign-in, errors and
        the first-run screens.
    """)
    tester.check("""
        No sentence is English pieces glued to translated ones, and no English punctuation or word
        order sits inside a translated sentence.
    """)
    tester.check("Dates, times and numbers use the language's format.")
    tester.check("The agent's first reply is in the language the user wrote in.")
    tester.check("The language setting applies at once and survives a reload.")

    tester.look_for("Every string left in English, with the screen it is on.")
    tester.look_for("Text that overflows or is cut off in the longer language.")
