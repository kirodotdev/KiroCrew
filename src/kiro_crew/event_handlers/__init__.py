"""Source adapters for the event-routing core, one module per source.

Each module builds its source's :class:`~kiro_crew.event_core.BindingRegistry`
from collaborators the gateway injects at boot (predicates and the old service
callables). A module here imports ``kiro_crew.event_core`` and the standard
library only, never a sibling, the gateway, the dashboard or a session module
(``test/test_event_core_boundaries.py``).
"""
