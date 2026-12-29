"""A self-managed GitLab on its own port is read by the host the owner listed.

``glab api --hostname`` refuses ``host:port``; ``GITLAB_HOST`` takes it.
"""

from __future__ import annotations

import subprocess

import pytest

from kiro_crew.monitoring import gitlab_merge_request, provider_cli


@pytest.mark.parametrize("own_token", [True, False])
def test_the_host_goes_to_glab_in_its_environment(monkeypatch, own_token: bool) -> None:
    ran: dict = {}

    def run(executable, argv, *, timeout, credentials):
        ran.update(
            argv=argv, env=provider_cli.provider_cli_env(executable, credentials=credentials)
        )
        return subprocess.CompletedProcess(argv, 0, '[{"iid": 1}]', "")

    monkeypatch.setenv("GITLAB_HOST", "elsewhere.example")
    monkeypatch.setenv("GITLAB_TOKEN", "placeholder")
    monkeypatch.setattr(gitlab_merge_request, "run_provider_cli", run)
    monkeypatch.setattr(gitlab_merge_request, "gitlab_ambient_token_allowed", lambda _h: own_token)

    assert gitlab_merge_request.read_gitlab_api("gl.example:8443", "projects/1") == [{"iid": 1}]
    assert ran["argv"] == ["api", "projects/1"]
    assert ran["env"]["GITLAB_HOST"] == "gl.example:8443"
    assert ("GITLAB_TOKEN" in ran["env"]) is own_token
