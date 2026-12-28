"""The office parser child's work done in the test process, for tests of its callers.

Import the fixture by name, with ``# noqa: F401``, to register it. The real child
and its limits are ``test_office_extract.py``'s subject.
"""

from __future__ import annotations

import json

import pytest


@pytest.fixture
def office_in_process(monkeypatch):
    """Answer each parse here, through the wire format, and start no child."""
    from kiro_crew import office_extract, office_extract_child

    def run(_self, op, data, *, deadline, **args):
        reply = json.loads(json.dumps(office_extract_child.answer({"op": op, **args}, data)))
        if "result" in reply:
            return reply["result"]
        if reply["error"] == "parse":
            raise office_extract.OfficeParseFailed(reply["detail"])
        raise office_extract.OfficeParseStopped(reply["error"])

    monkeypatch.setattr(office_extract.OfficeExtractor, "run", run)
