"""The lesson tier names, with no imports from the package.

:mod:`kiro_crew.lesson_validation` serves these names to every caller. The input bounds
that every tool server loads before it lists its tools read the tier vocabulary, so it
lives apart from the lesson validation chain (injection receipts, memory routing and the
memory config sections) and a listing does not load that chain for four strings.
"""

from __future__ import annotations

#: A lesson whose author stated it is a standing rule: it applies to the session
#: regardless of what the user's current message is about.
LESSON_APPLIES_ALWAYS = "always"
#: A lesson whose author stated it is a past finding: worth having when the task
#: touches it, not something to carry into every unrelated conversation.
LESSON_APPLIES_ON_TOPIC = "on_topic"
#: A row whose author never stated which of the two it is. Every lesson written
#: before this field existed is in this class, and so is a row whose stored value
#: is not one of the two literals above. Readers give it the DIRECTIVE tier's
#: treatment, because demoting a real standing rule is the costlier mistake.
LESSON_APPLIES_UNSTATED = "unstated"

LESSON_APPLIES_VALUES = (LESSON_APPLIES_ALWAYS, LESSON_APPLIES_ON_TOPIC)
