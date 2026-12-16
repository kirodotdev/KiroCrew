"""The runner-exception classifier both GitHub monitors share."""

import errno
import os
import subprocess
import sys
from pathlib import Path

import pytest

from kiro_crew.github_runner import SetupError
from kiro_crew.monitoring.github_provider_errors import provider_exception_kind
from kiro_crew.monitoring.models import ProviderErrorKind
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS


def _setup_error(cause: BaseException) -> SetupError:
    error = SetupError("gh could not start")
    error.__cause__ = cause
    return error


@pytest.mark.parametrize(
    ("error", "kind"),
    [
        (subprocess.TimeoutExpired(["gh"], 30), ProviderErrorKind.TRANSIENT),
        (FileNotFoundError(errno.ENOENT, "gh"), ProviderErrorKind.SETUP),
        (_setup_error(OSError(errno.EMFILE, "too many open files")), ProviderErrorKind.TRANSIENT),
        (_setup_error(PermissionError(errno.EACCES, "denied")), ProviderErrorKind.SETUP),
        (SetupError("untrusted gh"), ProviderErrorKind.SETUP),
        (BlockingIOError(errno.EAGAIN, "temporarily unavailable"), ProviderErrorKind.TRANSIENT),
        (ConnectionResetError(errno.ECONNRESET, "connection reset"), ProviderErrorKind.TRANSIENT),
        (PermissionError(errno.EACCES, "denied"), ProviderErrorKind.SETUP),
    ],
)
def test_runner_exception_maps_to_transient_or_setup(
    error: BaseException, kind: ProviderErrorKind
) -> None:
    assert provider_exception_kind(error) is kind


def test_import_does_not_load_github_runner(tmp_path: Path) -> None:
    env = dict(os.environ)
    env["PYTHONPATH"] = str(Path(__file__).resolve().parents[1] / "src")
    env["KIROCREW_HOME"] = str(tmp_path / "crew")
    result = subprocess.run(
        [
            sys.executable,
            "-B",
            "-c",
            "import sys, kiro_crew.monitoring.github_provider_errors; "
            "assert 'kiro_crew.github_runner' not in sys.modules",
        ],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=FALLBACK_TIMEOUT_SECS,
    )
    assert result.returncode == 0, result.stderr
