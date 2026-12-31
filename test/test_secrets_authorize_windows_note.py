"""``kirocrew secrets authorize`` names the Windows limit once, and only on Windows.

On Windows, unless the agent runs under a harness with the Windows credential mask
(Low integrity), its account can read ``token_signing.key`` and could sign a policy of
its own. The command says so after an authorization there; on Linux and macOS, where
the sandbox hides the key, it prints nothing new, and the authorization itself is
unchanged everywhere.
"""

from __future__ import annotations

from test_secrets_authorize_cli import (  # noqa: F401  (autouse: precreates the policy dir)
    _gateway_owned_policy_directory,
    _run_authorize,
)

from kiro_crew import cli_commands, platform_compat
from kiro_crew.secrets_mediation.policy import load_authorization

_NOTE_START = "Note: on Windows, unless the agent runs under a harness with the Windows"


def _authorize(monkeypatch, tmp_path, capsys, windows: bool) -> str:
    # Only the command's own view of the platform changes: the shared flag stays
    # native, so the policy write (fsync_dir included) runs as on this host.
    class _View:
        IS_WINDOWS = windows

        def __getattr__(self, name):
            return getattr(platform_compat, name)

    # Through the facade, which mirrors the view into every cli_commands member.
    monkeypatch.setattr(cli_commands, "platform_compat", _View())
    _run_authorize(monkeypatch, tmp_path, secret_name="MY_API", origin="https://api.example.com")
    return capsys.readouterr().out


def test_windows_authorize_prints_the_limit_once(monkeypatch, tmp_path, capsys):
    out = _authorize(monkeypatch, tmp_path, capsys, windows=True)
    assert out.count(_NOTE_START) == 1
    assert "token_signing.key" in out
    # The authorization still succeeds and still loads for the owner's origin.
    assert "Authorized 'MY_API' for https://api.example.com (policy signed)." in out
    assert load_authorization(tmp_path, "MY_API").origin == "https://api.example.com"


def test_linux_and_macos_print_no_new_note(monkeypatch, tmp_path, capsys):
    out = _authorize(monkeypatch, tmp_path, capsys, windows=False)
    assert _NOTE_START not in out
    assert out.strip() == "Authorized 'MY_API' for https://api.example.com (policy signed)."


def test_remove_on_windows_prints_no_note(monkeypatch, tmp_path, capsys):
    _authorize(monkeypatch, tmp_path, capsys, windows=True)
    _run_authorize(monkeypatch, tmp_path, secret_name="MY_API", remove=True)
    out = capsys.readouterr().out
    assert _NOTE_START not in out
