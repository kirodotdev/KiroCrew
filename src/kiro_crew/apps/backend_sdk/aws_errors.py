"""The exceptions ``ctx.aws_cli`` raises, publicly (seam level 61).

An in-process app that runs the AWS CLI through the gateway catches what the context's
SDK raises, and it writes those ``except`` clauses at module level, before any hook has
handed it a context. ``ctx.aws_cli.AWSError`` and ``ctx.aws_cli.HardeningFailed`` exist
only on a bound context, so a module could not name either at import. These are the
gateway's own classes, bound from their owners when this module is imported, not
look-alikes, so an ``except`` written against either spelling catches both. Naming an
exception grants nothing: every call still goes through ``ctx.aws_cli`` and its grant.
"""

from __future__ import annotations

from kiro_crew.apps import aws_cli_harden, aws_cli_sdk
from kiro_crew.deploy import engine

__all__ = ["AWSError", "AwsCliRefused", "BucketHardeningFailed"]

#: Raised by ``ctx.aws_cli.checked`` when the AWS CLI exits non-zero, with the deploy
#: engine's own failure text (``deploy.engine.AWSError``), an ``Exception``. It is also
#: ``ctx.aws_cli.AWSError``.
AWSError = engine.AWSError

#: Raised by every ``ctx.aws_cli`` call it refused having run nothing
#: (``apps.aws_cli_sdk.AwsCliRefused``, a ``PermissionError``); ``reason`` says why. It
#: is also ``ctx.aws_cli.Refused``.
AwsCliRefused = aws_cli_sdk.AwsCliRefused

#: Raised by ``ctx.aws_cli.harden_bucket`` when a hardening step did not complete
#: (``apps.aws_cli_harden.BucketHardeningFailed``), an :data:`AWSError` with ``step``,
#: ``reason`` and ``completed``. It is also ``ctx.aws_cli.HardeningFailed``.
BucketHardeningFailed = aws_cli_harden.BucketHardeningFailed
