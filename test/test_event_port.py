"""The Event port (``events.api.EventPort``) and its one form, ``events.local.LocalEvents``:
each call of the port is there with the port's own shape."""

from __future__ import annotations

import inspect

from kiro_crew.events import api
from kiro_crew.events.local import LocalEvents


def test_the_local_form_has_every_call_of_the_port_in_its_shape() -> None:
    calls = [name for name in vars(api.EventPort) if not name.startswith("_")]
    assert calls == ["put", "delete", "get", "page", "set_health"]
    for name in calls:
        port = inspect.signature(getattr(api.EventPort, name)).parameters
        local = inspect.signature(getattr(LocalEvents, name)).parameters
        # Every argument the port names, by the same name and kind; the form may take more.
        assert [(p.name, p.kind) for p in port.values()] == [
            (p.name, p.kind) for p in local.values() if p.name in port
        ], name
