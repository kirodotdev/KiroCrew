"""Pin packaged-doc claims that the agent reads at runtime to the code they describe.

``src/kiro_crew/docs`` ships with the package and is read by running agents, so a
claim there that drifts from the code misleads an agent, not only a human. Each test
here pairs one sentence or table cell with the code fact it states.
"""

import re
from pathlib import Path

import pytest

from kiro_crew.agent_sdk.backends import (
    ACP_BACKEND_ANTIGRAVITY,
    ACP_BACKEND_CLAUDE,
    ACP_BACKEND_CODEX,
    ACP_BACKEND_COPILOT,
    ACP_BACKEND_DEEPSEEK,
    ACP_BACKEND_GOOSE,
    ACP_BACKEND_OPENCODE,
    ACP_BACKEND_STRANDS,
)
from kiro_crew.computer_use.backend import UnsupportedBackend
from kiro_crew.computer_use.linux_driver import LinuxBackend
from kiro_crew.dashboard.upload_destination import DOCUMENT_CHANNELS
from kiro_crew.providers.mirrors import mirror_for
from kiro_crew.providers.mirrors.base import Concern, Disposition

DOCS = Path(__file__).parent.parent / "src" / "kiro_crew" / "docs"


def _read(name: str) -> str:
    return (DOCS / name).read_text(encoding="utf-8")


@pytest.mark.parametrize(
    ("backend", "disposition"),
    [
        (ACP_BACKEND_GOOSE, Disposition.TRANSLATED),
        (ACP_BACKEND_OPENCODE, Disposition.TRANSLATED),
        (ACP_BACKEND_STRANDS, Disposition.TRANSLATED),
        (ACP_BACKEND_ANTIGRAVITY, Disposition.NO_CHANNEL),
        (ACP_BACKEND_CLAUDE, Disposition.NO_CHANNEL),
        (ACP_BACKEND_CODEX, Disposition.NO_CHANNEL),
        (ACP_BACKEND_COPILOT, Disposition.WITHHELD),
        (ACP_BACKEND_DEEPSEEK, Disposition.WITHHELD),
    ],
)
def test_hooks_disposition_per_mirror_matches_the_spec_fields_page(backend, disposition):
    assert mirror_for(backend).rulings()[Concern.HOOKS].disposition is disposition
    doc = _read("agent-spec-fields.md")
    assert "`hooks` is `no-channel` on all four" not in doc
    assert (
        "`hooks` is `translated` on `goose`, `opencode` and `strands`, where Crew's\n"
        "  turn loop fires it; it is `no-channel` on `claude`, `codex`, `antigravity`\n"
        "  and `mistral-vibe` (the backend is `broker-only` and no mirror translates the\n"
        "  spec, so `hooks` never leaves Crew) and withheld on `deepseek` and `copilot`." in doc
    )


def test_deepseek_mirror_table_tracks_its_projection():
    doc = _read("agent-spec-fields.md")
    deepseek = mirror_for(ACP_BACKEND_DEEPSEEK).rulings()
    assert deepseek[Concern.MCP_SERVERS].disposition is Disposition.DELIVERED
    assert deepseek[Concern.TOOL_ALLOWLIST].disposition is Disposition.TRANSLATED
    assert deepseek[Concern.DENIED_TOOLS].disposition is Disposition.TRANSLATED
    assert deepseek[Concern.MODEL].disposition is Disposition.DELIVERED
    assert "| `deepseek` | `deepseek.py` | `mcpServers`" in doc
    assert "`MIRRORS` contains\n  the nine harnesses" in doc
    assert "| `deepseek` | none |" not in doc


def test_thread_agent_examples_use_the_bare_name_form():
    block = _read("agents.md").split("### Per-Thread (Slack)", 1)[1].split("###", 1)[0]
    assert "!ta set" not in block and "!ta status" not in block
    assert "!ta code-reviewer" in block


def _matrix_row(doc: str, label: str) -> dict[str, str]:
    lines = [ln for ln in doc.splitlines() if ln.startswith("|")]
    header = [c.strip() for c in lines[0].strip().strip("|").split("|")]
    for ln in lines:
        cells = [c.strip() for c in ln.strip().strip("|").split("|")]
        if cells[0] == label:
            return dict(zip(header[1:], cells[1:]))
    raise AssertionError(f"row {label!r} not found")


def test_weixin_file_send_cell_follows_the_document_channels():
    row = _matrix_row(_read("channel-capabilities.md"), "Sends a file back to you")
    assert "weixin" in DOCUMENT_CHANNELS
    assert row["Weixin"] == "✅"


def test_wecom_file_send_cell_follows_the_document_channels():
    row = _matrix_row(_read("channel-capabilities.md"), "Sends a file back to you")
    assert "wecom" in DOCUMENT_CHANNELS
    assert row["WeCom"] == "✅"


def test_linux_computer_use_is_documented_as_supported():
    # Linux runs on the built-in driver, the only one. ``driver`` in the keystone is
    # read by nothing, so the guide names ``"driver": "upstream"`` only in its note for
    # upgraders and never tells a reader to set a driver.
    from kiro_crew.computer_use import backend as backend_mod

    assert backend_mod.PLATFORM_LINUX in backend_mod._SUPPORTED_PLATFORM_IDS
    assert not issubclass(LinuxBackend, UnsupportedBackend)
    doc = _read("computer-use.md")
    assert "## Linux" in doc
    assert "Linux uses Kiro Crew's built-in driver" in doc
    assert "Linux uses the open-source driver" not in doc
    assert "XWayland" in doc
    assert '"not\nsupported on this platform" refusal' in doc
    assert "### The built-in Linux driver" in doc
    assert '"driver": "native"' not in doc
    note = doc.index("### If you used the downloaded driver")
    after = doc.index("\n## ", note)
    named = [m.start() for m in re.finditer(re.escape('"driver": "upstream"'), doc)]
    assert named, "the upgrade note names the old setting"
    assert all(note < at < after for at in named), "driver: upstream outside the upgrade note"


def test_the_windows_capture_deadline_in_the_guide_is_the_code_s():
    from kiro_crew.computer_use.capture_bound import CAPTURE_DEADLINE_SECS

    doc = _read("computer-use.md")
    assert f"is given up after {CAPTURE_DEADLINE_SECS:g} seconds" in doc
