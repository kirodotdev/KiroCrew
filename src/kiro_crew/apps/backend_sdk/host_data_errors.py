"""The exceptions the ``permissions.hostData`` seams raise, publicly (seam level 61).

``ctx.aws_profiles``, ``ctx.artifact_library`` and ``ctx.host_exports`` refuse with
``HostDataRefused``, and the library read answers a missing or malformed slug with the
artifact store's own classes. An in-process app writes those ``except`` clauses at module
level, before any hook has handed it a context, where ``ctx.artifact_library.NotFound``
and ``.Invalid`` do not exist yet. These are the gateway's own classes, bound from their
owners when this module is imported, not look-alikes, so an ``except`` written against
either spelling catches both. Naming an exception grants nothing: every read and edit
still goes through its context seam and the ``hostData`` grant.
"""

from __future__ import annotations

from kiro_crew.apps import host_data_grants
from kiro_crew.artifact_store import model as artifact_model

__all__ = ["ArtifactNotFoundError", "ArtifactValidationError", "HostDataRefused"]

#: Raised by ``ctx.aws_profiles``, ``ctx.artifact_library`` and ``ctx.host_exports`` when
#: the gateway refused the call having read or written nothing
#: (``apps.host_data_grants.HostDataRefused``, a ``PermissionError``); ``reason`` is the
#: code.
HostDataRefused = host_data_grants.HostDataRefused

#: Raised by ``ctx.artifact_library.read`` for a slug the library does not hold
#: (``artifact_store.model.ArtifactNotFoundError``). It is also
#: ``ctx.artifact_library.NotFound``.
ArtifactNotFoundError = artifact_model.ArtifactNotFoundError

#: Raised by ``ctx.artifact_library.read`` for a malformed slug
#: (``artifact_store.model.ArtifactValidationError``). It is also
#: ``ctx.artifact_library.Invalid``.
ArtifactValidationError = artifact_model.ArtifactValidationError
