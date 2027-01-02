"""Owner actions: what only the machine's owner may do, from a page or from a chat that asked.

:mod:`~kiro_crew.owner_actions.executor` runs each core-owned kind; the page routes and the
chat request flow both call it, and :class:`~kiro_crew.owner_actions.model.Actor` says on
the audit row how the owner's yes came.
"""
