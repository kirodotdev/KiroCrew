"""``cli.sh`` neither probes for kiro-cli nor sends a user to install it.

Every chat runs Kiro Crew's own KAS engine, which the one-line install downloads
itself, so the script does not look for ``kiro-cli`` or warn about the ``unzip``
the Linux Kiro CLI installer needs.
"""

from __future__ import annotations

from pathlib import Path

CLI_SH = Path(__file__).resolve().parents[1] / "cli.sh"


def test_cli_sh_does_not_probe_for_kiro_cli() -> None:
    text = CLI_SH.read_text(encoding="utf-8")
    assert "_unzip_notice" not in text
    assert "command -v kiro-cli" not in text
    assert "the Kiro CLI installer (https://kiro.dev/cli/) needs it" not in text
