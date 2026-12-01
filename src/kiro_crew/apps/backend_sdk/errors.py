"""The exceptions ``ctx.job`` and ``ctx.spawn`` raise, under a public spelling (seam level 22).

An in-process app that starts a job or a background agent catches what the context's
SDK raises. These are the gateway's own classes, bound from their owners when this
module is imported, not look-alikes, so an ``except`` written against either spelling
catches both. Naming an exception grants nothing.
"""

from __future__ import annotations

from kiro_crew.apps import job_sdk, spawn_sdk

__all__ = ["JobError", "SpawnError", "UnknownJobKind"]

#: The base of every refusal ``ctx.job`` raises (``apps.job_sdk.JobError``), a
#: ``RuntimeError``.
JobError = job_sdk.JobError

#: Raised by ``ctx.job`` when a job kind has no registered runner
#: (``apps.job_sdk.UnknownJobKind``), a :data:`JobError`.
UnknownJobKind = job_sdk.UnknownJobKind

#: Raised by ``ctx.spawn`` when the host declined or could not start the agent
#: (``apps.spawn_sdk.SpawnError``), a ``RuntimeError``. ``declined`` is ``True`` for a
#: host-pressure decline worth backing off on and ``False`` for a fault no wait fixes;
#: gate a back-off on that flag, never on the class alone.
SpawnError = spawn_sdk.SpawnError
