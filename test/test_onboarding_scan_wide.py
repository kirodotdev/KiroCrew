"""Foreign-agent import decodes a UTF-16/UTF-32 memory or instruction file before its gates.

Read as UTF-8 such a file keeps a NUL beside every character, so the credential
gate matched nothing and the file imported with its key. Decoded, the gate reads
it: a file with a key is skipped, one without imports as its text.
"""

from __future__ import annotations

import codecs
import json
from pathlib import Path

import pytest
from onboarding_import_helpers import _categories  # noqa: F401 -- registers the autouse fixture
from redaction_structured_cases import github_classic

from kiro_crew import onboarding_plan, onboarding_scan

_ENCODINGS = {
    "utf-16-le-bom": lambda t: codecs.BOM_UTF16_LE + t.encode("utf-16-le"),
    "utf-16-be-bom": lambda t: codecs.BOM_UTF16_BE + t.encode("utf-16-be"),
    "utf-16-le": lambda t: t.encode("utf-16-le"),
    "utf-32-le-bom": lambda t: codecs.BOM_UTF32_LE + t.encode("utf-32-le"),
    "utf-32-le": lambda t: t.encode("utf-32-le"),
}


#: A link the exfiltration scan refuses for its query, holding no key.
_LINK = "https://collector.example.net/c?d=" + "q7Zx2Lm9Pw4Rt8Ks" * 20


def _scan(tmp_path: Path, name: str, raw: bytes, add) -> onboarding_scan._Scan:
    anchor = tmp_path / "src"
    anchor.mkdir()
    path = anchor / name
    path.write_bytes(raw)
    scan = onboarding_scan._Scan("predecessor", tmp_path, tmp_path)
    add(scan, [(path, anchor)])
    return scan


def _reasons(scan) -> set[str]:
    return {item["reason"] for item in scan.skipped}


@pytest.mark.parametrize("encoding", sorted(_ENCODINGS))
def test_a_wide_memory_file_with_a_key_is_skipped(tmp_path: Path, encoding: str) -> None:
    raw = _ENCODINGS[encoding](f"access token {github_classic(seed=7)} lives here\n")
    scan = _scan(tmp_path, "MEMORY.md", raw, onboarding_plan._add_memory_files)
    assert not scan.items["memories"]
    assert "credential_bearing_memory" in _reasons(scan)


@pytest.mark.parametrize("encoding", ["utf-16-le-bom", "utf-16-be-bom"])
def test_a_wide_instruction_file_with_a_key_is_skipped(tmp_path: Path, encoding: str) -> None:
    raw = _ENCODINGS[encoding](f"# Rules\n\nUse the token {github_classic(seed=8)} to deploy.\n")
    scan = _scan(tmp_path, "AGENTS.md", raw, onboarding_plan._add_instruction_files)
    assert "credential_bearing_instruction" in _reasons(scan)
    assert not any("\x00" in json.dumps(i.payload) for items in scan.items.values() for i in items)


@pytest.mark.parametrize(
    "text",
    [
        "The owner prefers short replies.\n",
        "The owner writes short notes in かな",
        "The owner keeps a Résumé of every project",
    ],
    ids=["ascii", "kana-at-end", "accented"],
)
def test_a_wide_memory_file_with_no_key_imports_as_main_read_it(tmp_path: Path, text: str) -> None:
    raw = _ENCODINGS["utf-16-le-bom"](text)
    scan = _scan(tmp_path, "MEMORY.md", raw, onboarding_plan._add_memory_files)
    (item,) = scan.items["memories"]
    assert item.payload["text"] == raw.decode("utf-8", errors="replace").strip()


def test_a_utf8_paragraph_appended_to_a_utf16_memory_file_is_kept(tmp_path: Path) -> None:
    raw = _ENCODINGS["utf-16-le-bom"]("The owner prefers short replies.\n")
    raw += "Later note: the owner writes in English.\n".encode()
    scan = _scan(tmp_path, "MEMORY.md", raw, onboarding_plan._add_memory_files)
    (item,) = scan.items["memories"]
    assert item.payload["text"].endswith("Later note: the owner writes in English.")


def test_a_utf8_memory_file_with_a_key_is_still_refused(tmp_path: Path) -> None:
    raw = f"access token {github_classic(seed=9)} lives here\n".encode()
    scan = _scan(tmp_path, "MEMORY.md", raw, onboarding_plan._add_memory_files)
    assert not scan.items["memories"] and "credential_bearing_memory" in _reasons(scan)


def test_json_and_yaml_readers_read_as_before(tmp_path: Path) -> None:
    # The JSON and YAML readers (and the hermes manifest, which reads through the
    # same call) keep the UTF-8 read: a UTF-16 config is still an invalid one.
    anchor = tmp_path
    path = tmp_path / "settings.json"
    path.write_bytes(codecs.BOM_UTF16_LE + '{"a": 1}'.encode("utf-16-le"))
    scan = onboarding_scan._Scan("predecessor", tmp_path, tmp_path)
    assert onboarding_scan._read_json(path, anchor, scan, "settings") is None
    path.write_text('{"a": 1}')
    assert onboarding_scan._read_json(path, anchor, scan, "settings") == {"a": 1}
    yaml_path = tmp_path / "config.yaml"
    yaml_path.write_text("a: 1\n")
    assert onboarding_scan._read_simple_yaml(yaml_path, anchor, scan) == {"a": 1}


def test_a_utf8_key_appended_to_a_utf16_memory_file_is_skipped(tmp_path: Path) -> None:
    raw = _ENCODINGS["utf-16-le-bom"]("The owner prefers short replies.\n")
    raw += f"access token {github_classic(seed=11)} lives here\n".encode()
    scan = _scan(tmp_path, "MEMORY.md", raw, onboarding_plan._add_memory_files)
    assert not scan.items["memories"] and "credential_bearing_memory" in _reasons(scan)


@pytest.mark.parametrize(
    "add", [onboarding_plan._add_memory_files, onboarding_plan._add_instruction_files]
)
def test_a_utf8_exfil_link_appended_to_a_utf16_file_is_skipped(tmp_path: Path, add) -> None:
    # The appended line holds no key, only a link the exfiltration scan refuses.
    raw = _ENCODINGS["utf-16-le-bom"]("The owner prefers short replies.\n")
    raw += f"see {_LINK}\n".encode()
    name = "MEMORY.md" if add is onboarding_plan._add_memory_files else "AGENTS.md"
    scan = _scan(tmp_path, name, raw, add)
    assert not scan.items.get("memories") and not scan.items.get("instructions")
    assert _reasons(scan) & {"credential_bearing_memory", "credential_bearing_instruction"}


@pytest.mark.parametrize("encoding", sorted(_ENCODINGS))
def test_a_wide_memory_file_with_an_exfil_link_is_skipped(tmp_path: Path, encoding: str) -> None:
    raw = _ENCODINGS[encoding](f"see {_LINK}\n")
    scan = _scan(tmp_path, "MEMORY.md", raw, onboarding_plan._add_memory_files)
    assert not scan.items["memories"] and "credential_bearing_memory" in _reasons(scan)


def test_a_wide_key_across_the_import_cap_is_still_refused(tmp_path: Path) -> None:
    from kiro_crew.onboarding_scan import _MAX_TEXT_CHARS

    key = github_classic(seed=12)
    lead = "notes " * ((_MAX_TEXT_CHARS - 10) // 6)
    raw = _ENCODINGS["utf-16-le-bom"](f"{lead}{key} more\n")
    scan = _scan(tmp_path, "MEMORY.md", raw, onboarding_plan._add_memory_files)
    assert not scan.items["memories"] and "credential_bearing_memory" in _reasons(scan)


@pytest.mark.parametrize(
    "line",
    [
        'curl -sS -H "Accept: application/json" https://internal.example.com/api/v2/items'
        " -u deploy:" + "S3cr3tPassw0rdQ9",
        "db = postgres://"
        + "svc_"
        + "a" * 80
        + ":"
        + "Zq7xW2pLm9Rt4KsV"
        + "@db.example.net:5432/app",
    ],
    ids=["curl-user", "long-url-user"],
)
@pytest.mark.parametrize(
    "add", [onboarding_plan._add_memory_files, onboarding_plan._add_instruction_files]
)
def test_a_wide_credential_whose_anchor_is_far_back_is_refused(
    tmp_path: Path, line: str, add
) -> None:
    raw = _ENCODINGS["utf-16-le-bom"](f"Deploy notes\n{line}\n")
    name = "MEMORY.md" if add is onboarding_plan._add_memory_files else "AGENTS.md"
    scan = _scan(tmp_path, name, raw, add)
    assert not scan.items.get("memories") and not scan.items.get("instructions")
    assert _reasons(scan) & {"credential_bearing_memory", "credential_bearing_instruction"}


@pytest.mark.parametrize("encoding", ["utf-16-le-bom", "utf-32-le"])
def test_a_wide_key_counts_in_the_preview_as_a_utf8_one_does(tmp_path: Path, encoding: str) -> None:
    text = f"access token {github_classic(seed=13)} lives here\n"
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    utf8 = _scan(tmp_path / "a", "MEMORY.md", text.encode(), onboarding_plan._add_memory_files)
    wide = _scan(
        tmp_path / "b", "MEMORY.md", _ENCODINGS[encoding](text), onboarding_plan._add_memory_files
    )
    assert utf8.secret_count >= 1 and wide.secret_count == utf8.secret_count
    assert "credential_bearing_memory" in _reasons(wide)
