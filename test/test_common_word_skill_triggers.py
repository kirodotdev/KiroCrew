"""These built-in skills fire on their own topic and stay quiet on the prose pinned below.

A trigger phrase fires when 70% of its words appear anywhere in the message, so a
phrase made only of common words fires on prose that merely uses them: "record" on
"Record a table of the results", "session expired" on "session" in one sentence and
"expired" in another. A phrase of four or more words fires with any one word
missing, so "look at the change" fires on "look at the" alone. With trigger
matching on (``skills.max_triggered`` above 0) each such match injects the whole
skill body into an unrelated turn. These cases pin the topic phrases that must
still fire and the prose that must not.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from kiro_crew.skills import SkillsLoader
from kiro_crew.trigger_match import MIN_TRIGGER_OVERLAP, trigger_score, words_of

BUILTIN = Path(__file__).resolve().parent.parent / "src" / "kiro_crew" / "builtin_skills"


def _score(skill: str, text: str) -> tuple[float, bool]:
    # The loader's own parser, not a reimplementation of it.
    triggers = SkillsLoader._parse_frontmatter(BUILTIN / skill / "SKILL.md")["triggers"]
    return trigger_score(triggers, words_of(text))


@pytest.mark.parametrize(
    ("skill", "text"),
    [
        ("browser-recording", "record a video of the settings flow"),
        ("browser-recording", "make a gif of the wizard"),
        ("browser-recording", "I need a screen recording of the modal opening"),
        ("browser-auth", "the page is behind a login wall"),
        ("browser-auth", "it stops at a captcha"),
        ("browser-auth", "it asks for a 2fa code"),
        ("frontend-design-workflow", "show me mockups before you build it"),
        ("frontend-design-workflow", "redesign the settings panel"),
        ("frontend-design-workflow", "add a new component to the sidebar"),
        ("widgets", "make a chart of CI duration"),
        ("widgets", "render the results as a styled table widget"),
        ("artifacts", "iterate on the CR queue widget"),
        ("artifacts", "revert the widget to the previous version"),
        ("session-summaries", "summarize this session"),
        ("web-verify", "add screenshots to the pr"),
        ("web-verify", "verify the ui before you push"),
        ("kirocrew-dev/writing-tests", "fix the flaky test in the cron suite"),
        ("web-browse", "Open https://example.com in the browser and show me the page."),
        ("web-browse", "show me this site"),
        ("crystallize", "save this as a skill"),
        ("crystallize", "turn this into a skill"),
        ("crystallize", "create an active skill from this session"),
        ("feature-request", "I have a feature request"),
        ("debug-gateway", "my fix did not land in the gateway"),
        ("debug-gateway", "did my fix land in the gateway?"),
        ("best-of-n", "run this on three models side by side"),
        ("best-of-n", "best of n on this task"),
        ("best-of-n", "compare models on one task"),
        ("find-sources", "find sources on vector databases for my library"),
        ("find-sources", "find web sources about rate limiting"),
        ("artifacts", "save this widget"),
        ("artifacts", "save this report to my library"),
        ("artifacts", "list the artifacts in my library"),
        ("artifacts", "redo the widget with a dark theme"),
        ("computer-use", "open the desktop app and read its title"),
        ("computer-use", "what is on my screen right now?"),
        ("computer-use", "what is on screen?"),
        ("computer-use", "read the a11y tree of this window"),
        ("computer-use", "look at my screen and tell me which button to click"),
        ("computer-use", "click the Save button in the app"),
        ("computer-use", "type my name into the app"),
        ("dashboard", "redesign my dashboard"),
        ("dashboard", "Set up a dashboard showing what you're working on."),
        ("dashboard", "Show me the dashboard layouts you can use."),
        ("dashboard", "show me a different dashboard"),
        ("dashboard", "go back to the old dashboard"),
        ("dashboard", "build me a dashboard for the release"),
        ("feature-request", "file a github issue for this"),
        ("feature-request", "open a github issue for Kiro Crew"),
        ("feature-request", "I have a suggestion for the sidebar"),
        ("kirocrew-commands", "which kirocrew commands are there?"),
        ("kirocrew-commands", "how do I set up cron jobs, is there a kirocrew cron command?"),
        ("kirocrew-commands", "how to restart Kiro Crew"),
        ("kirocrew-commands", "what can you do?"),
        ("kirocrew-commands", "can Kiro Crew list my cron jobs?"),
        ("kirocrew-dev/babysit", "keep an eye on the deploy"),
        ("kirocrew-dev/babysit", "let me know when CI is green"),
        ("kirocrew-dev/babysit", "let me know when CI fails"),
        ("web-preview", "show me a preview of the site"),
        ("web-preview", "serve this folder on a local port"),
        ("web-preview", "start the dev server"),
        ("web-preview", "serve the app on port 8000"),
        ("web-preview", "preview this site"),
        ("web-preview", "preview this HTML file"),
        ("widgets", "explain the flow and make it visual"),
        ("widgets", "draw the numbers as a dashboard widget"),
        ("widgets", "render a widget showing Helm release times"),
        ("widgets", "create a bar chart of the build times"),
        ("widgets", "generate a chart of the test durations"),
        ("widgets", "can you chart this?"),
        ("code-review", "code review the diff on this branch"),
        ("code-review", "code review this pr for bugs"),
        ("code-review", "review the code changes on my branch"),
    ],
)
def test_topic_phrases_fire(skill: str, text: str) -> None:
    score, negated = _score(skill, text)
    assert not negated
    assert score >= MIN_TRIGGER_OVERLAP, f"{skill}: {text!r} scored {score}"


@pytest.mark.parametrize(
    ("skill", "text"),
    [
        ("browser-recording", "Record a table of the results and the fault for each test."),
        ("browser-recording", "Rebase after recording main's commit and the check name."),
        ("browser-recording", "record the flow of the review in the ledger"),
        ("browser-auth", "The session lease expired before the worker reported back."),
        ("browser-auth", "Please sign in to the portal and take over the review."),
        (
            "frontend-design-workflow",
            "Add a new section to the design doc and change the page title.",
        ),
        ("frontend-design-workflow", "The UI test failed after the last change."),
        ("frontend-design-workflow", "No visual diff; the change only touches the parser."),
        ("widgets", "Record a table of the results and the fault for each test."),
        ("artifacts", "Which Python version does the gateway run?"),
        ("session-summaries", "What is this test about?"),
        ("web-verify", "Take a look at the logs, the test passes."),
        ("web-verify", "Open a PR for the fix."),
        ("kirocrew-dev/writing-tests", "Fix a typo in the test name."),
        ("web-browse", "Show me the diff for the last commit."),
        ("web-browse", "Open the file in the editor."),
        ("crystallize", "Turn this into a list of steps."),
        ("crystallize", "Save this as a draft for later."),
        ("crystallize", "Create a branch from this commit."),
        ("crystallize", "Create an issue for the active incident."),
        ("crystallize", "Which skill is active in this session?"),
        ("feature-request", "I have an hour before the meeting."),
        ("debug-gateway", "Fix the import; it did not compile."),
        ("artifacts", "What have we got left to do?"),
        ("best-of-n", "Pick the best of the three options."),
        ("best-of-n", "Run the tests on several machines."),
        ("best-of-n", "Which models does the gateway offer?"),
        ("find-sources", "Find the sources of the memory leak."),
        ("find-sources", "Which library does the web server use?"),
        ("artifacts", "Which library parses the YAML files?"),
        ("artifacts", "Save this as a draft for later."),
        ("artifacts", "Redo the merge on the release branch."),
        ("artifacts", "Iterate over the rows and sum the totals."),
        ("computer-use", "The desktop build fails on Linux."),
        ("computer-use", "Nothing happens when I click the button."),
        ("computer-use", "Convert this type into a dataclass."),
        ("computer-use", "Check how it looks on a small screen."),
        ("computer-use", "Check the accessibility of the form labels."),
        ("computer-use", "Why does my screen reader read the label twice?"),
        ("dashboard", "The dashboard test fails on main."),
        ("dashboard", "Go back to the old version of the parser."),
        ("dashboard", "Show me a list of the open branches."),
        ("feature-request", "Fix GitHub issue 1234."),
        ("feature-request", "Apply the suggestion from the review."),
        ("kirocrew-commands", "Help me fix the memory leak."),
        ("kirocrew-commands", "Explain how to read the security log."),
        ("kirocrew-commands", "Run the setup script, then the eval commands."),
        ("kirocrew-dev/babysit", "Let me know if the plan looks wrong."),
        ("kirocrew-dev/babysit", "Put the keep list on an index page."),
        ("kirocrew-dev/babysit", "Do you know why CI fails locally?"),
        ("kirocrew-dev/babysit", "How does the caller know when a future is done?"),
        ("web-preview", "These flags serve no purpose now."),
        ("web-preview", "Write a short preview of the release notes."),
        ("widgets", "The dashboard login page is slow."),
        ("widgets", "No visual change is expected."),
        ("widgets", "Bump the Helm chart version."),
        ("code-review", "Review the logs and tell me what failed."),
        ("code-review", "Wait for the pull request to merge."),
        ("code-review", "Show me the diff of my changes."),
        ("code-review", "Legal review of the pull request is complete."),
        ("code-review", "The review of the diff appears in the release notes."),
        ("code-review", "Please update the pull request review template."),
        ("code-review", "Waiting for the pull request review to finish."),
        ("code-review", "Archive the review and the diff from last quarter."),
        ("code-review", "The design review covered the diff between versions."),
        ("code-review", "Document how a pull request review is routed."),
        ("code-review", "The weekly review cites the diff in policy."),
        ("code-review", "A pull request review is listed on the dashboard."),
        ("code-review", "Move the diff review checklist into docs."),
    ],
)
def test_ordinary_prose_does_not_fire(skill: str, text: str) -> None:
    score, _negated = _score(skill, text)
    assert score < MIN_TRIGGER_OVERLAP, f"{skill}: {text!r} scored {score}"
