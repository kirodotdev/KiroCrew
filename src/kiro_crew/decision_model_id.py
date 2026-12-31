"""The one shape a decision model id may take.

A leaf module: it imports nothing from this package. The decision gate's scrub
reads the rule through ``decisions.types``, and boot reads it for an edition's
registry (``decision_models.validate_registry``), so both hold a model id to one
rule and boot loads no decision gate to do it.
"""

from __future__ import annotations

import re

#: The one shape a provider model id may take on the wire. ``provider.model``
#: lives in the agent-writable ``config.json`` and ``_to_wire`` sends it verbatim,
#: so without a bound it is a channel for anything an agent can write into that
#: file -- a credential it read, a message it wants to exfiltrate. A model id is a
#: short word of letters, digits, dots, dashes and underscores; nothing else is
#: sent, and the gate scrubs the word like the rest of the request besides.
MODEL_ID_RE = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9._-]{0,63}\Z")


def is_model_id(value: object) -> bool:
    """Whether *value* is a string :data:`MODEL_ID_RE` accepts."""
    return isinstance(value, str) and MODEL_ID_RE.fullmatch(value) is not None
