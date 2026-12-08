"""The level-61 backend SDK names for the classes the AWS CLI and artifact library raise.

What is pinned: every name is published at seam level 61 from its submodule; each one IS
the gateway's own class (identity, not a look-alike), the same object the bound context
hands out (``ctx.aws_cli.AWSError``, ``ctx.artifact_library.NotFound``, ``.Invalid``), so
an ``except`` written against either spelling catches what the other raises; the classes
left unnamed (``ctx.aws_cli.Refused``, ``.HardeningFailed``, the ``hostData`` refusal)
stay caught by a name an app already has; and touching the package without these names
loads none of their owners. Naming a class grants nothing.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from kiro_crew import artifacts
from kiro_crew.apps import aws_cli_harden, aws_cli_sdk
from kiro_crew.apps import backend_sdk as sdk
from kiro_crew.apps import host_data_grants
from kiro_crew.apps.artifact_library_sdk import ArtifactLibrarySDK
from kiro_crew.apps.aws_cli_sdk import AwsCliSDK
from kiro_crew.apps.backend_sdk import aws_errors, host_data_errors
from kiro_crew.deploy import engine
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

_LEVEL = 61
_SRC = Path(__file__).resolve().parents[1] / "src"

_NAMES = {
    "AWSError": (aws_errors, engine.AWSError),
    "ArtifactNotFoundError": (host_data_errors, artifacts.ArtifactNotFoundError),
    "ArtifactValidationError": (host_data_errors, artifacts.ArtifactValidationError),
}


@pytest.mark.parametrize("name", sorted(_NAMES))
def test_each_name_is_the_gateways_own_class_published_at_level_sixty_one(name) -> None:
    module, owner = _NAMES[name]
    assert sdk._LAZY_EXPORTS[name] == module.__name__.rsplit(".", 1)[1]
    assert sdk._EXPORT_LEVELS[name] == _LEVEL
    assert name in sdk.__all__
    assert getattr(sdk, name) is owner
    assert getattr(module, name) is owner
    assert sdk.SDK_LEVEL >= _LEVEL


def test_the_aws_classes_are_the_ones_the_bound_context_hands_out() -> None:
    aws = AwsCliSDK("probe-app")
    assert aws.AWSError is sdk.AWSError
    assert aws.Refused is aws_cli_sdk.AwsCliRefused
    assert aws.HardeningFailed is aws_cli_harden.BucketHardeningFailed


def test_the_library_classes_are_the_ones_the_bound_context_hands_out() -> None:
    library = ArtifactLibrarySDK("probe-app")
    assert library.NotFound is sdk.ArtifactNotFoundError
    assert library.Invalid is sdk.ArtifactValidationError


def test_an_except_on_either_spelling_catches_what_the_seam_raises() -> None:
    with pytest.raises(sdk.AWSError):
        raise aws_cli_harden.BucketHardeningFailed(
            "s3:PutBucketTagging", aws_cli_harden.STEP_FAILED, (), "tagging failed"
        )
    with pytest.raises(PermissionError) as refused:
        raise aws_cli_sdk.AwsCliRefused(aws_cli_sdk.CONSENT_REQUIRED)
    assert refused.value.reason == aws_cli_sdk.CONSENT_REQUIRED
    with pytest.raises(PermissionError) as denied:
        raise host_data_grants.HostDataRefused(host_data_grants.NOT_APPROVED)
    assert denied.value.reason == host_data_grants.NOT_APPROVED
    assert not issubclass(sdk.AWSError, PermissionError)


#: A seam class with no SDK name, and the name an app already has that catches it.
_CAUGHT_BY_BASE = {
    "AwsCliRefused": (aws_cli_sdk.AwsCliRefused, PermissionError),
    "BucketHardeningFailed": (aws_cli_harden.BucketHardeningFailed, engine.AWSError),
    "HostDataRefused": (host_data_grants.HostDataRefused, PermissionError),
}


@pytest.mark.parametrize("name", sorted(_CAUGHT_BY_BASE))
def test_a_class_an_app_catches_by_its_base_gets_no_sdk_name(name) -> None:
    owner, base = _CAUGHT_BY_BASE[name]
    assert issubclass(owner, base)
    assert name not in sdk.__all__
    assert name not in sdk._LAZY_EXPORTS


def test_importing_the_package_loads_none_of_the_owners(tmp_path) -> None:
    probe = (
        "import sys\n"
        "import kiro_crew.apps.backend_sdk as sdk\n"
        "print(sdk.SDK_LEVEL)\n"
        "print('kiro_crew.deploy.engine' in sys.modules, 'kiro_crew.artifacts' in sys.modules,"
        " 'kiro_crew.apps.backend_sdk.aws_errors' in sys.modules)\n"
    )
    env = {
        **os.environ,
        "PYTHONPATH": str(_SRC),
        "KIROCREW_SPAWNED": "1",
        "KIROCREW_APP_NAME": "probe-app",
    }
    done = subprocess.run(
        [sys.executable, "-c", probe],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=FALLBACK_TIMEOUT_SECS,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    level, loaded = done.stdout.split("\n")[:2]
    assert level == str(sdk.SDK_LEVEL)
    assert loaded == "False False False"
