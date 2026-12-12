"""The exception ``ctx.aws_cli`` raises for a failed call, publicly (seam level 61).

An in-process app that runs the AWS CLI through the gateway catches what the context's
SDK raises, and it writes those ``except`` clauses at module level, before any hook has
handed it a context. ``ctx.aws_cli.AWSError`` exists only on a bound context, so a module
could not name it at import. This is the gateway's own class, bound from its owner when
this module is imported, not a look-alike, so an ``except`` written against either
spelling catches both, ``ctx.aws_cli.HardeningFailed`` included (a subclass). A refusal
(``ctx.aws_cli.Refused``) is a ``PermissionError``, which an app already names. Naming an
exception grants nothing: every call still goes through ``ctx.aws_cli`` and its grant.
"""

from __future__ import annotations

from kiro_crew.deploy import engine

__all__ = ["AWSError"]

#: Raised by ``ctx.aws_cli.checked`` when the AWS CLI exits non-zero, with the deploy
#: engine's own failure text (``deploy.engine.AWSError``), an ``Exception``. It is also
#: ``ctx.aws_cli.AWSError``, and the base of ``ctx.aws_cli.HardeningFailed``.
AWSError = engine.AWSError
