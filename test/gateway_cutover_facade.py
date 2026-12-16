"""Kiro Crew's gateway cutover as one patch namespace, for the tests that drive it with
Dev Fleet's copy.

The cutover's code moved from Dev Fleet into :mod:`kiro_crew.gateway_cutover`, and the
copy's ``live`` module stayed a facade over those owners while these tests still reached
the cutover through it. The copy now carries the app's own tree, which reads the live
target only through Kiro Crew's route, so the facade the tests patch through is here: a
read is served by the owner that binds the name, and a write (``monkeypatch.setattr``,
``mock.patch``) reaches every owner holding it (:mod:`kiro_crew._facade_mirror`), so a
patch of a name two owners read (``live_target``, ``shutil``) reaches both, as it did.

``gateway_service`` is :mod:`kiro_crew.service.gateway_backends` under the name the
tests use, and ``repository`` and ``runtime`` are the copy's, which the cutover's spawn
seam and the fleet's target lookup run through in these tests. Plain module, never
collected.
"""

from __future__ import annotations

import importlib as _importlib
import sys

from kiro_crew import _facade_mirror
from kiro_crew.apps.builtins.dev_fleet import repository, runtime  # noqa: F401 - surface
from kiro_crew.service import gateway_backends as gateway_service  # noqa: F401 - surface

#: Owner modules, lowest layer first: the first holder of a name answers its reads.
_OWNERS = (
    "kiro_crew.gateway_cutover.host_tools",
    "kiro_crew.gateway_cutover.leases",
    "kiro_crew.gateway_cutover.service",
    "kiro_crew.gateway_cutover.plan",
    "kiro_crew.gateway_cutover.target",
    "kiro_crew.gateway_cutover.cutover",
)
for _owner in _OWNERS:
    _importlib.import_module(_owner)
_facade_mirror.install(sys.modules[__name__], _OWNERS, excluded=())
sys.modules[__name__].__class__ = _facade_mirror.MirroredModule
