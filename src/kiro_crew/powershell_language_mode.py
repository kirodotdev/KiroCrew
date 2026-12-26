"""Whether Windows PowerShell runs in FullLanguage on this host.

Constrained Language Mode, the mode an AppLocker or WDAC policy imposes, refuses
``Add-Type``, ``New-Object`` and .NET method calls. The SAPI voice scripts and the
headless desktop update's signature check and installer helper
(:mod:`kiro_crew.platform.desktop_installer_update`) need them, so voice
resolution (:mod:`kiro_crew.voice_reply`) and the overnight update
(:mod:`kiro_crew.update_overnight`) ask :func:`full_language` before they offer
what would then fail.
"""

from __future__ import annotations

import logging
import subprocess
from functools import cache

from kiro_crew import platform_compat
from kiro_crew.sandbox import scrub_env

logger = logging.getLogger(__name__)


@cache
def full_language(powershell: str) -> bool:
    """Return False when *powershell* answers a language mode other than FullLanguage.

    BLOCKING. The mode comes from the host's policy, so one probe per process
    answers it for each PowerShell path; its argv is fixed and its environment
    scrubbed, without ``PSModulePath``. A probe that cannot run says nothing about
    the mode and answers True.
    """
    try:
        proc = platform_compat.run_killing_tree_on_timeout(
            [
                powershell,
                "-NoProfile",
                "-NonInteractive",
                "-NoLogo",
                "-Command",
                "$ExecutionContext.SessionState.LanguageMode",
            ],
            env=platform_compat.windows_powershell_env(scrub_env()),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=15,
            creationflags=platform_compat._SUBPROCESS_NO_WINDOW,
        )
    except (OSError, subprocess.SubprocessError):
        logger.warning("Windows PowerShell language mode probe failed to run")
        return True
    mode = proc.stdout.decode(errors="replace").strip() if proc.returncode == 0 else ""
    if mode and mode != "FullLanguage":
        logger.warning("Windows PowerShell runs in %s mode, not FullLanguage", mode)
        return False
    return True
