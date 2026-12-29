"""The write bounds of a crewmate's goal record, as plain numbers.

:mod:`kiro_crew.member_goals` refuses a write past them, and the ``kirocrew-mate`` tool
schemas (``validation_parts.opt_in_server_schemas``) cap the same fields. The schemas
are built at import in every helper that loads the validation facade, so they read the
bounds here and do not load the record module and :mod:`kiro_crew.dashboard_frame`.
"""

from __future__ import annotations

#: The record is injected into every session of the crewmate, so each
#: part is capped on WRITE (refused, never truncated) and the whole stays small.
#: One goal's text. There is no cap on how many goals or key results a record
#: holds: the crewmate is guided toward a small set, the user decides, and the
#: whole record stays inside ``member_goals._RECORD_MAX_BYTES``.
LONG_TERM_MAX_CHARS = 2000
GOAL_TEXT_MAX_CHARS = LONG_TERM_MAX_CHARS
KR_TEXT_MAX_CHARS = 200
#: A target: a number ("27", "80%") or a word ("yes").
KR_VALUE_MAX_CHARS = 40
#: A reading: free text, a number or a short qualitative note.
KR_READING_MAX_CHARS = 120
#: One saved weekly or monthly report: its title and its Markdown body.
REPORT_TITLE_MAX_CHARS = 200
REPORT_MAX_CHARS = 40_000
#: A report saved as a whole HTML page, in bytes of UTF-8: the crewmate
#: Dashboard page's own ceiling, since the viewer opens a report in that page's
#: sandbox (``dashboard_frame.MAX_PAGE_BYTES``, spelled here because this module
#: imports no ``dashboard_frame``; a test pins the two equal).
REPORT_HTML_MAX_BYTES = 3 * 1024 * 1024
#: The crewmate's notes (``save_notes``): what its briefing injects, which is
#: ``members.MEMBER_BRIEFING_MAX_CHARS`` (spelled here because this module
#: imports no ``members``; a test pins the two equal).
NOTES_MAX_CHARS = 4000
