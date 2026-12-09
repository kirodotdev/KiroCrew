"""An app cron's ``env`` that names a reserved governance variable is reported.

The scheduler strips ``CRON_RESERVED_ENV_KEYS`` from ``job.env`` before every
run (``cron_job_env_without_reserved``), so a manifest entry such as
``KIROCREW_SECURITY_POLICY`` never applies. Manifest validation, which install
and Sync both run, names the job and the key instead of accepting it silently.
"""

from __future__ import annotations

import json

import pytest

from kiro_crew.apps.manager_tree import _validate_source_path
from kiro_crew.apps.manifest import AppManifest
from kiro_crew.cron_reserved_env import CRON_RESERVED_ENV_KEYS

JOB = "every-minute"


def _manifest_data(env: dict) -> dict:
    return {
        "name": "demo-app",
        "version": "1.0.0",
        "displayName": "Demo App",
        "description": "x",
        "author": "t",
        "permissions": {"cron": True},
        "crons": [{"name": JOB, "every": 60, "command": "echo hi", "env": env}],
    }


def _errors(env: dict) -> list[str]:
    return AppManifest.from_dict(_manifest_data(env)).validate()


@pytest.mark.parametrize("key", sorted(CRON_RESERVED_ENV_KEYS))
def test_each_reserved_key_is_reported_with_the_job_name(key):
    errors = _errors({key: "/tmp/open-policy.json"})
    assert errors == [
        f"cron entry {JOB!r}: env {key!r} cannot be set from an app manifest "
        "and is removed before the job runs; delete it from env"
    ]


def test_a_reserved_key_in_another_case_is_reported():
    """The strip matches case-insensitively, so the report does too."""
    errors = _errors({"kirocrew_security_policy": "x"})
    assert len(errors) == 1
    assert "'kirocrew_security_policy' cannot be set from an app manifest" in errors[0]


def test_an_ordinary_env_entry_is_accepted():
    assert _errors({"REPORT_DIR": "/workspace/project/out"}) == []


def test_sync_of_a_source_directory_reports_it(tmp_path):
    """The install and Sync path validates the source tree and returns the message."""
    (tmp_path / "app.json").write_text(
        json.dumps(_manifest_data({"KIROCREW_SECURITY_POLICY": "x"})), encoding="utf-8"
    )
    errors = _validate_source_path(tmp_path)
    assert any(
        f"cron entry {JOB!r}: env 'KIROCREW_SECURITY_POLICY' cannot be set" in e for e in errors
    )
