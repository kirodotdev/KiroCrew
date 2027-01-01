"""Runtime Fabric's side of :mod:`kiro_crew.metrics.schema`: a label is cleaned once.

The labels of a count are a few dozen words, and one turn counts the same ones many
times over, while asking the redactor about one costs about 30 microseconds.
"""

from __future__ import annotations

import re
from typing import Dict, Union

from kiro_crew.metrics import schema

#: How many labels are remembered. A full table starts over: labels are a closed set of
#: words, so only a caller that breaks that contract fills it.
UNCHANGED_MAX = 1024

#: Labels the redactor gave back as they were, and no other: one it changed can hold a
#: secret, so it is asked about that one at every count.
_UNCHANGED: set[str] = set()

#: A label whose answer depends on its text alone. A link is none: which hosts and
#: prefixes the platform trusts decides over one, and that can change while the process
#: runs.
_PLAIN = re.compile(r"[A-Za-z0-9_.: -]*")


def clean_attrs(
    attrs: Dict[str, Union[str, int, bool, float]],
) -> Dict[str, Union[str, int, bool, float]]:
    """:func:`schema.validate_attrs` after its count check, asking once per plain label."""
    return {key: _clean(value) if isinstance(value, str) else value for key, value in attrs.items()}


def _clean(label: str) -> str:
    if label in _UNCHANGED:
        return label
    cleaned = schema.redact(label)
    if cleaned == label and _PLAIN.fullmatch(label):
        if len(_UNCHANGED) >= UNCHANGED_MAX:
            _UNCHANGED.clear()
        _UNCHANGED.add(label)
    return cleaned
