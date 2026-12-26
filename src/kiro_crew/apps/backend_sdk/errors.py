"""The exceptions ``ctx.job``, ``ctx.spawn``, ``ctx.cron`` and ``ctx.slack`` raise, publicly.

An in-process app that starts a job or a background agent, reads its cron jobs or posts
to Slack catches what the context's SDK raises. These are the gateway's own classes,
bound from their owners when this module is imported, not look-alikes, so an ``except``
written against either spelling catches both. Naming an exception grants nothing. The job
and spawn classes are seam level 22, the cron store's level 27, the Slack seam's level 50.
"""

from __future__ import annotations

from kiro_crew.apps import job_sdk, slack_sdk, spawn_sdk
from kiro_crew.cron_service import store as cron_store

__all__ = [
    "AppSlackRefused",
    "AppSlackUnavailable",
    "AppSlackUnrecorded",
    "CronStoreUnreadable",
    "JobError",
    "SpawnError",
    "UnknownJobKind",
]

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

#: Raised by ``ctx.cron`` when the last load of the cron store could not read it
#: (``cron_service.store.CronStoreUnreadable``, a ``ValueError``): by
#: ``raise_if_store_unreadable`` and by a write refused so the empty in-memory list
#: never overwrites records still on disk.
CronStoreUnreadable = cron_store.CronStoreUnreadable

#: Raised by ``ctx.slack`` when it refused a call before touching Slack
#: (``apps.slack_sdk.AppSlackRefused``, a ``PermissionError``); ``code`` says why.
AppSlackRefused = slack_sdk.AppSlackRefused

#: Raised by ``ctx.slack`` when the gateway has no Slack connection
#: (``apps.slack_sdk.AppSlackUnavailable``, a ``RuntimeError``).
AppSlackUnavailable = slack_sdk.AppSlackUnavailable

#: Raised by ``ctx.slack.post`` when the message went out but could not be recorded as
#: the app's own (``apps.slack_sdk.AppSlackUnrecorded``, a ``RuntimeError``); ``ts`` is
#: the posted message's timestamp.
AppSlackUnrecorded = slack_sdk.AppSlackUnrecorded
