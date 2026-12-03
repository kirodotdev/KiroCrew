"""git's dubious-ownership refusal: the one code and message the dashboard answers it with.

git refuses a repository whose top-level directory another user owns
(``fatal: detected dubious ownership in repository at '<path>'``) unless its
``safe.directory`` setting names the folder. Kiro Crew never adds the folder to
that setting and never runs git with a trust override: the refusal is git's own
guard and trusting the folder stays the user's choice, so the dashboard's job is
to name the cause and the setting. Worktree creation
(``dashboard/handlers/worktree.py``) and the Git panel's status, log and
branch-diff routes (``dashboard/file_api/git_panel.py``) answer it with these
three values, so the panel and the worktree card agree on one spelling.
"""

from __future__ import annotations

__all__ = [
    "GIT_DUBIOUS_OWNERSHIP_CODE",
    "GIT_DUBIOUS_OWNERSHIP_FRAGMENT",
    "GIT_DUBIOUS_OWNERSHIP_MESSAGE",
]

GIT_DUBIOUS_OWNERSHIP_CODE = "git_dubious_ownership"

#: The lowercase fragment of git's own ``fatal:`` line that identifies the refusal.
#: Readers run git in the C locale, so it is git's English wording.
GIT_DUBIOUS_OWNERSHIP_FRAGMENT = "detected dubious ownership"

GIT_DUBIOUS_OWNERSHIP_MESSAGE = (
    "git refuses this repository because another user owns it " "(see git's safe.directory setting)"
)
