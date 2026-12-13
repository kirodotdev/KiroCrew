"""Root entry is compact but every numbered legacy rule remains in Core docs."""
import re
from pathlib import Path

CORE = Path(__file__).resolve().parents[1]


def test_agentry_only_links_stable_docs_and_migrated_rules_stay_complete():
    entry = (CORE / 'AGENTS.md').read_text(encoding='utf-8')
    architecture = (CORE / 'docs/ARCHITECTURE.md').read_text(encoding='utf-8')
    assert len(entry.splitlines()) <= 5
    assert 'docs/ARCHITECTURE.md' in entry
    assert 'docs/INSTALLATION.md' in entry
    rules = re.findall(r'^(\d+)\.\s+(.+)$', architecture, re.MULTILINE)
    assert [int(index) for index, _ in rules] == list(range(1, 25))
    assert all(body.strip() for _, body in rules)


def test_gating_documentation_preserves_release_block():
    doc = (CORE / 'docs/INSTALLATION.md').read_text(encoding='utf-8')
    for needle in ('verify_all.py', 'verify_055_plugin_integration.py',
                   '未能运行', 'release_approved=false', 'Windows'):
        assert needle in doc
