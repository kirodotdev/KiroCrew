"""Pin runtime facts the packaged docs state against the code that owns them.

The docs under ``src/kiro_crew/docs`` ship with the package and are read by
running agents, so a stale sentence there is wrong runtime guidance. Each test
reads the owning source of truth and checks the doc agrees with it.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DOCS = ROOT / "src" / "kiro_crew" / "docs"


def _doc(name: str) -> str:
    return (DOCS / name).read_text(encoding="utf-8")


def test_decisions_doc_states_every_local_model_download_size() -> None:
    from kiro_crew.decisions.local_models import LOCAL_MODELS

    text = _doc("decisions.md")
    for model in LOCAL_MODELS:
        gb = model.download_bytes / 1e9
        shown = f"{gb:.2f}" if gb < 1 else f"{gb:.1f}"
        assert f"about {shown} GB" in text, (model.id, shown)


def test_decisions_doc_documents_the_wake_judge_providers() -> None:
    from kiro_crew.config.sections import JUDGE_PROVIDERS

    text = _doc("decisions.md")
    assert "decisions.nudge_wake.provider" in text
    for provider in JUDGE_PROVIDERS:
        assert f"| `{provider}`" in text, provider


def test_decisions_model_route_example_names_only_kiro_served_ids() -> None:
    registry = json.loads(
        (ROOT / "src" / "kiro_crew" / "model_registry.json").read_text(encoding="utf-8")
    )
    served = {
        entry["providers"]["acp"]
        for entry in registry.values()
        if isinstance(entry, dict) and entry.get("providers", {}).get("acp")
    }
    block = re.search(r'"model_route": (\{.*?\})', _doc("decisions.md"), re.S)
    assert block, "model_route example not found in decisions.md"
    route = json.loads(block.group(1))
    assert set(route) == {"simple", "medium", "complex"}, route
    assert set(route.values()) <= served, set(route.values()) - served


#: Bold text on the Decisions page that is emphasis or a term, not a label of the UI.
#: Everything else in bold is a label and has to be one the English catalog holds.
_DECISIONS_NOT_LABELS = {
    "Which skill to load.",
    "Which model answers a chat message.",
    "What a mid-turn message does.",
    "Whether a watching loop should wake its session.",
    "Whether speech was meant for the desktop agent.",
    "Which step comes next in a short desktop task.",
    "Its default is `2000`, about the last two or three turns.",
    "ceiling",
    'Every level starts empty, which means "leave it alone".',
    "nothing a decision point collects leaves the machine",
    "Use",  # The first word of "Use {{name}}"; the page gives a whole one beside it.
    "Your Jev API key is not sent",
    "This can cost more.",
    "Nothing is kept.",
    "Tool output is never sent.",
    "act",
    "reply",
    "none",
}
_BOLD = re.compile(r"\*\*(.+?)\*\*", re.S)


def _catalog_labels() -> tuple[set[str], list[re.Pattern[str]]]:
    """Every English UI string, and a pattern for each of the page's own that takes a value.

    Only the Decisions card's and the desktop agent's: a short one from another page
    (``Remove {{name}}``) would match a label that is wrong.
    """
    plain: set[str] = set()
    filled: list[re.Pattern[str]] = []

    def walk(node: object, key: str = "") -> None:
        if isinstance(node, dict):
            for name, item in node.items():
                walk(item, name)
            return
        text = str(node).replace("{{productName}}", "Kiro Crew").removesuffix(".")
        parts = re.split(r"\{\{.+?\}\}", text)
        if len(parts) == 1:
            plain.add(text)
        elif key.startswith(("decisions_", "take_heard_")) and re.search(
            "[A-Za-z]", "".join(parts)
        ):
            filled.append(re.compile(".+".join(map(re.escape, parts))))

    for name in ("en.manual.json", "en.json"):
        path = ROOT / "website" / "src" / "i18n" / "locales" / name
        walk(json.loads(path.read_text(encoding="utf-8")))
    return plain, filled


def test_decisions_doc_names_every_label_as_the_page_draws_it() -> None:
    """A label that is renamed in the catalog fails here until the guide follows."""
    plain, filled = _catalog_labels()
    bold = {" ".join(found.split()) for found in _BOLD.findall(_doc("decisions.md"))}
    unknown = {
        text
        for text in bold - _DECISIONS_NOT_LABELS
        if text.removesuffix(".") not in plain
        and not any(form.fullmatch(text.removesuffix(".")) for form in filled)
    }
    assert unknown == set()
    # An entry goes with the text it excuses.
    assert _DECISIONS_NOT_LABELS <= bold


def test_every_doc_gives_a_decisions_switch_its_whole_title() -> None:
    plain, _filled = _catalog_labels()
    paths = [
        *sorted(DOCS.rglob("*.md")),
        ROOT / "docs" / "system-specs" / "modules" / "decisions.md",
        ROOT / "docs" / "feature-map" / "README.md",
    ]
    titles = {
        (path.name, " ".join(found.split()))
        for path in paths
        for found in re.findall(r"\*(Also send [^*]+)\*", path.read_text(encoding="utf-8"))
    }
    assert {name for name, _title in titles} >= {"decisions.md", "computer-use.md", "README.md"}
    assert {(name, title) for name, title in titles if title not in plain} == set()


def test_feishu_doc_names_only_registered_security_subcommands() -> None:
    package = ROOT / "src" / "kiro_crew"
    # The parser is cli.py plus the cli_parser_* registrars it calls.
    parser_files = [package / "cli.py", *sorted(package.glob("cli_parser_*.py"))]
    cli = "\n".join(path.read_text(encoding="utf-8") for path in parser_files)
    registered = set(re.findall(r'sec_sub\.add_parser\(\s*"([a-z-]+)"', cli))
    assert registered, "security subcommands not found in cli.py"
    named = set(re.findall(r"`kirocrew security ([a-z-]+)`", _doc("feishu-integration.md")))
    assert named and named <= registered, named - registered


def test_index_settings_table_uses_the_dashboard_tab_labels() -> None:
    locale = json.loads(
        (ROOT / "website" / "src" / "i18n" / "locales" / "en.manual.json").read_text(
            encoding="utf-8"
        )
    )
    labels = {tab["label"] for tab in locale["settings"]["tabs"].values()}
    text = _doc("index.md")
    section = text.split("## Settings reference", 1)[1].split("\n## ", 1)[0]
    rows = [line for line in section.splitlines() if line.startswith("| ") and "---" not in line]
    names = {row.split("|")[1].strip() for row in rows[1:]}
    # Privacy's label lives outside settings.tabs, and Webhooks/Secrets carry
    # their own keys there; every other row must be a real tab label.
    unknown = names - labels - {"Privacy", "Webhooks", "Secrets"}
    assert not unknown, unknown
    # Import / Export is a part of General now, not a tab of its own.
    for label in ("General", "Usage", "Agent Harness", "Connections & MCP"):
        assert label in names, label
