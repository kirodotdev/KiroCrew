"""Regression tests for trailing-newline rejection in webapp_metadata validation."""

from __future__ import annotations

import pytest

from kiro_crew.validation import ARTIFACT_SAVE_SCHEMA, ValidationError, validate_tool_args


def _save_args(deploy_target: dict[str, str]) -> dict[str, object]:
    return {
        "name": "t",
        "content": "x",
        "kind": "webapp",
        "webapp_metadata": {"deploy_target": deploy_target},
    }


def test_webapp_metadata_deploy_target_valid_values_pass() -> None:
    cleaned = validate_tool_args(
        _save_args(
            {
                "public_url": "https://app.example.com/demo",
                "region": "us-east-1",
                "slug": "my-app-1",
            }
        ),
        ARTIFACT_SAVE_SCHEMA,
    )
    dt = cleaned["webapp_metadata"]["deploy_target"]
    assert dt["public_url"] == "https://app.example.com/demo"
    assert dt["region"] == "us-east-1"
    assert dt["slug"] == "my-app-1"


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("public_url", "https://app.example.com/demo\n"),
        ("region", "us-east-1\n"),
        ("slug", "my-app-1\n"),
    ],
)
def test_webapp_metadata_deploy_target_rejects_trailing_newline(field: str, value: str) -> None:
    with pytest.raises(ValidationError):
        validate_tool_args(_save_args({field: value}), ARTIFACT_SAVE_SCHEMA)
