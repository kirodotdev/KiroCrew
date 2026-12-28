"""The model fixtures read botocore's installed model whatever the AWS profile."""

from __future__ import annotations

import pytest
from botocore_model_helpers import installed_service_model

pytest.importorskip("botocore")


@pytest.mark.parametrize("service", ["lambda-microvms", "ssm"])
def test_a_profile_the_config_file_lacks_does_not_stop_the_model_load(
    service, monkeypatch, tmp_path
):
    monkeypatch.setenv("AWS_CONFIG_FILE", str(tmp_path / "gone" / "config"))
    monkeypatch.setenv("AWS_SHARED_CREDENTIALS_FILE", str(tmp_path / "gone" / "credentials"))
    monkeypatch.setenv("AWS_PROFILE", "no-such-profile")
    monkeypatch.setenv("AWS_DEFAULT_PROFILE", "no-such-profile")

    model = installed_service_model(service)

    assert model.service_name == service
    assert model.operation_names
