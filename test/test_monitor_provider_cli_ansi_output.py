"""A provider CLI's output reads as UTF-8, or Windows ``az`` output as the ANSI code page.

On Windows ``az`` runs its bundled Python isolated, so ``PYTHONUTF8`` never
reaches it, and it writes a pipe in the ANSI code page: cp1252 on a Western
European install. The Azure DevOps monitor parses that output as JSON. ``glab``
writes UTF-8 and keeps the strict read. One test runs a real stand-in child
through ``run_provider_cli``; the rest drive the decode helper.
"""

from __future__ import annotations

import json
import locale
import sys

import pytest

from kiro_crew import platform_compat
from kiro_crew.monitoring import provider_cli as provider_cli_module
from kiro_crew.monitoring.provider_cli import run_provider_cli
from kiro_crew.sel import SecurityEventLog
from kiro_crew.testing.wait import default_timeout

#: What the Windows ``az`` writes for a pull request titled "Bitte prüfen".
_CP1252_JSON = b'{"title": "Bitte pr\xfcfen"}\r\n'


class _HostView:
    """``platform_compat`` as provider_cli.py reads it on one OS; other readers keep the host."""

    def __init__(self, *, windows: bool) -> None:
        self.IS_WINDOWS = windows

    def __getattr__(self, name: str) -> object:
        return getattr(platform_compat, name)


@pytest.fixture
def windows_ansi(monkeypatch):
    monkeypatch.setattr(provider_cli_module, "platform_compat", _HostView(windows=True))
    # A gateway in UTF-8 mode (the desktop app sets PYTHONUTF8=1) answers UTF-8
    # for the preferred encoding; the code page az writes is still cp1252.
    monkeypatch.setattr(locale, "getpreferredencoding", lambda do_setlocale=True: "utf-8")
    monkeypatch.setattr(locale, "getencoding", lambda: "cp1252")


def test_az_output_in_the_ansi_code_page_reads_on_windows(monkeypatch, tmp_path, windows_ansi):
    monkeypatch.setattr(SecurityEventLog, "_instance", None)
    log = SecurityEventLog(base_dir=tmp_path / "sel", sync=True)
    monkeypatch.setattr(provider_cli_module, "sel", lambda: log)
    monkeypatch.setattr(provider_cli_module, "resolve_provider_cli", lambda _e: sys.executable)
    monkeypatch.setattr(
        provider_cli_module,
        "sandboxed_spawn_argv",
        lambda argv, **kwargs: (argv, kwargs["env"], None),
    )
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home"))
    # A host's own Azure CLI dirs (CI runner images set them) sit outside
    # HOME/.azure, which run_provider_cli refuses before it starts the child.
    monkeypatch.delenv("AZURE_CONFIG_DIR", raising=False)
    monkeypatch.delenv("AZURE_EXTENSION_DIR", raising=False)
    monkeypatch.delenv("KIROCREW_POD", raising=False)
    # stderr is UTF-8 that cp1252 would also read, as "Ã¼": UTF-8 is tried first.
    code = (
        f"import sys; sys.stdout.buffer.write({_CP1252_JSON!r}); "
        "sys.stderr.buffer.write('Warnung: überprüft'.encode('utf-8'))"
    )

    proc = run_provider_cli("az", ["-c", code], timeout=default_timeout())

    assert json.loads(proc.stdout) == {"title": "Bitte prüfen"}
    assert proc.stderr == "Warnung: überprüft"
    rows = [
        (event["outcome"], event["error"])
        for event in reversed(log.recent())
        if event["operation"] == "monitor.az_probe"
    ]
    assert rows == [("invoked", ""), ("completed", "")]


def test_ansi_output_off_windows_is_still_refused(monkeypatch):
    monkeypatch.setattr(provider_cli_module, "platform_compat", _HostView(windows=False))
    monkeypatch.setattr(locale, "getencoding", lambda: "cp1252")

    with pytest.raises(UnicodeDecodeError):
        provider_cli_module._decode_output("az", _CP1252_JSON)


def test_glab_output_stays_utf8_only_on_windows(windows_ansi):
    with pytest.raises(UnicodeDecodeError):
        provider_cli_module._decode_output("glab", _CP1252_JSON)


def test_a_byte_the_ansi_code_page_leaves_undefined_is_refused_not_replaced(windows_ansi):
    with pytest.raises(UnicodeDecodeError):
        provider_cli_module._decode_output("az", b'{"title": "\x81"}')
