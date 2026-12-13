#!/usr/bin/env python3
"""Check BYO's five UI locale resources against actual translation calls.

Runs with Python stdlib, without touching runtime/UI behavior.

Examples:
  python scripts/verify_locales.py
  python scripts/verify_locales.py --app-zip BYO_Core.zip --report-dir locale_report

Dynamic translation keys cannot be exhaustively proven by regex; report their
prefix families, preserve them when finding candidate dead keys, and enforce
known engine-panel error codes explicitly.
"""
from __future__ import annotations

import argparse
import csv
import json
import re
import sys
import zipfile
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LOCALE_ROOT = ROOT / "src" / "kiro_byo" / "locales"
LANGUAGES = ("zh-CN", "zh-TW", "en", "ja", "ko")
REQUIRED_PANEL_KEYS = frozenset("""
actual_engine actual_unverified available bundle_missing component doctor
 doctor_not_current error install install_confirm install_doctor_ok install_help
 installed_unverified limit missing processing proof_missing session_proof subtitle
 title unsigned_notice unverified windows_only host_selector_guide
""".split())
DIRECT_CALL = re.compile(r"\b(?:tr|tOptional)\s*\(\s*(['\"])([^'\"\r\n]+)\1")
TEMPLATE_CALL = re.compile(r"\b(?:tr|tOptional)\s*\(\s*`([^`\r\n]+)`")
PLACEHOLDER = re.compile(r"\{v\d+\}")
ENGINE_CODE = re.compile(r"\bENGINE_[A-Z0-9_]+\b")


def load_locale(data: bytes, label: str) -> dict[str, str]:
    if data.startswith(b"\xef\xbb\xbf"):
        raise ValueError(f"{label}: UTF-8 BOM is not allowed")
    duplicate = []

    def detect_pairs(pairs):
        output = {}
        for key, value in pairs:
            if key in output:
                duplicate.append(key)
            output[key] = value
        return output

    content = json.loads(data.decode("utf-8"), object_pairs_hook=detect_pairs)
    if not isinstance(content, dict):
        raise ValueError(f"{label}: JSON object expected")
    if duplicate:
        raise ValueError(f"{label}: duplicate keys: {duplicate[:10]}")
    if not all(isinstance(k, str) and isinstance(v, str) for k, v in content.items()):
        raise ValueError(f"{label}: all keys and values must be strings")
    if list(content) != sorted(content):
        raise ValueError(f"{label}: keys must be sorted")
    return content


def referenced_keys() -> tuple[dict[str, list[str]], dict[str, list[str]]]:
    """Discover literal calls and dynamic prefix families across UI source files."""
    literals: dict[str, set[str]] = defaultdict(set)
    families: dict[str, set[str]] = defaultdict(set)
    for source in sorted((ROOT / "ui").rglob("*")):
        if not source.is_file() or source.suffix not in {".js", ".jsx", ".mjs", ".ts", ".tsx"}:
            continue
        content = source.read_text(encoding="utf-8")
        for match in DIRECT_CALL.finditer(content):
            value = match.group(2)
            suffix = content[match.end(): match.end() + 32].lstrip()
            location = f"{source.relative_to(ROOT)}:{content.count(chr(10), 0, match.start()) + 1}"
            if suffix.startswith("+"):
                families[value].add(location)
            else:
                literals[value].add(location)
        for match in TEMPLATE_CALL.finditer(content):
            value = match.group(1)
            location = f"{source.relative_to(ROOT)}:{content.count(chr(10), 0, match.start()) + 1}"
            if "${" in value:
                families[value.split("${", 1)[0]].add(location)
            else:
                literals[value].add(location)
        for match in re.finditer(r"\bnew CapabilityImportError\('([a-z_]+)'", content):
            key = f"model_json.validation.{match.group(1)}"
            location = f"{source.relative_to(ROOT)}:{content.count(chr(10), 0, match.start()) + 1}"
            literals[key].add(location)
        # one finite mapping in UI: tr({ chat:'probe.test_chat', ... }[kind])
        for match in re.finditer(r"\btr\(\{([\s\S]*?)\}\s*\[kind\]\)", content):
            location = f"{source.relative_to(ROOT)}:{content.count(chr(10), 0, match.start()) + 1}"
            for key in re.findall(r":\s*['\"]([a-z][\w.]+)['\"]", match.group(1)):
                literals[key].add(location)
    return ({k: sorted(v) for k, v in literals.items()},
            {k: sorted(v) for k, v in families.items()})


def verify_app_zip(zip_path: Path, locale_data: dict[str, dict[str, str]]) -> list[str]:
    issues = []
    with zipfile.ZipFile(zip_path) as archive:
        members = archive.namelist()
        for language in LANGUAGES:
            suffix = "/src/kiro_byo/locales/" + language + ".json"
            matches = [name for name in members if name.endswith(suffix)]
            if len(matches) != 1:
                issues.append(f"App ZIP expected one {suffix}, found {len(matches)}")
                continue
            try:
                data = load_locale(archive.read(matches[0]), matches[0])
            except (ValueError, UnicodeError) as error:
                issues.append(str(error))
                continue
            if data != locale_data[language]:
                issues.append(f"App ZIP {language}: differs from current source resource")
        # After the index.mjs modularisation the UI is several files; every
        # committed ui/*.mjs must be present and byte-identical in the App ZIP.
        for local in sorted((ROOT / "ui").glob("*.mjs")):
            suffix = "/ui/" + local.name
            matches = [name for name in members if name.endswith(suffix)]
            if len(matches) != 1:
                issues.append(f"App ZIP expected one {suffix}, found {len(matches)}")
            elif archive.read(matches[0]) != local.read_bytes():
                issues.append(f"App ZIP {suffix} differs from current source")
    return issues


def audit(app_zip: Path | None = None) -> dict:
    messages: dict[str, dict[str, str]] = {}
    issues = []
    for language in LANGUAGES:
        file = LOCALE_ROOT / (language + ".json")
        messages[language] = load_locale(file.read_bytes(), str(file.relative_to(ROOT)))
    references, dynamic = referenced_keys()
    panel = {"harness.panel." + leaf for leaf in REQUIRED_PANEL_KEYS}
    declared_codes = set(ENGINE_CODE.findall((ROOT / "backend" / "engine_panel.py").read_text(encoding="utf-8")))
    required = set(references) | panel | {"harness.panel.error." + code for code in declared_codes}
    all_keys = set().union(*(set(mapping) for mapping in messages.values()))
    for language, values in messages.items():
        missing = sorted(required - set(values))
        empty = sorted(key for key, value in values.items() if not value.strip())
        if missing:
            issues.append(f"{language}: {len(missing)} code-referenced / mandatory keys missing: {', '.join(missing)}")
        if empty:
            issues.append(f"{language}: {len(empty)} empty keys: {', '.join(empty)}")
    for key in sorted(required & all_keys):
        variants = {language: sorted(set(PLACEHOLDER.findall(values[key]))) for language, values in messages.items()
                    if key in values}
        if len({tuple(variant) for variant in variants.values()}) > 1:
            issues.append(f"placeholder mismatch: {key}: {variants}")
    # A dynamic family represents runtime-computed labels. Do not call its
    # existing keys unused, and never delete data based on this approximation.
    used = {key for key in required if key in all_keys}
    used.update(key for key in all_keys if any(key.startswith(prefix) for prefix in dynamic if prefix))
    candidates = sorted(all_keys - used)
    if app_zip is not None:
        issues.extend(verify_app_zip(app_zip, messages))
    return {
        "status": "pass" if not issues else "fail",
        "languages": list(LANGUAGES),
        "locale_key_counts": {lang: len(values) for lang, values in messages.items()},
        "mandatory_panel_keys": sorted(panel),
        "mandatory_panel_missing": {lang: sorted(panel - set(values)) for lang, values in messages.items()},
        "literal_references": references,
        "dynamic_prefixes": dynamic,
        "declared_engine_codes": sorted(declared_codes),
        "missing_per_locale": {lang: sorted(required - set(values)) for lang, values in messages.items()},
        "unused_candidate_keys": candidates,
        "unused_note": "Candidates lack identifiable static references; dynamic namespaces, backend/native tools, and external calls may use them. Not safe to delete automatically.",
        "app_zip_checked": str(app_zip) if app_zip else None,
        "issues": issues,
    }


def save_report(result: dict, output_dir: Path) -> None:
    output_dir.mkdir(parents=True, exist_ok=True)
    (output_dir / "locale_audit.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    with (output_dir / "locale_unused_candidates.csv").open("w", encoding="utf-8", newline="") as out:
        writer = csv.writer(out)
        writer.writerow(("key", "classification"))
        writer.writerows((key, "candidate_only_do_not_delete") for key in result["unused_candidate_keys"])
    missing_table = "\n".join(
        f"| {language} | {len(result['missing_per_locale'][language])} | "
        f"{len(result['mandatory_panel_missing'][language])} | {result['locale_key_counts'][language]} |"
        for language in LANGUAGES)
    dynamic_table = "\n".join(
        f"- `{key}*`：{', '.join(locations)}" for key, locations in result["dynamic_prefixes"].items())
    markdown = ("# BYO 五语言资源一致性审计\n\n"
                f"- 状态：**{result['status'].upper()}**\n"
                f"- UI 静态翻译键引用：**{len(result['literal_references'])}**\n"
                f"- 运行时动态前缀：**{len(result['dynamic_prefixes'])}**\n"
                f"- 待核实的候选死键：**{len(result['unused_candidate_keys'])}**（不删除）\n"
                f"- App ZIP 联合比对：{result['app_zip_checked'] or '未执行'}\n\n"
                "| 语言 | 代码引用缺失 | 当前面板必需键缺失 | JSON 键数 |\n"
                "|---|---:|---:|---:|\n" + missing_table + "\n\n"
                "## 动态键使用区域（可能出现，但无法仅靠静态扫描确定具体后缀）\n\n"
                + dynamic_table + "\n\n"
                "## 真正缺失的键\n\n"
                + ("\n".join(f"- **{lang}**: {', '.join(keys)}" for lang, keys in result["missing_per_locale"].items() if keys)
                   or "无（当前源码与所选安装包检查范围内）。") + "\n\n"
                "## 候选死键\n\n"
                "全量清单见 `locale_unused_candidates.csv` 与 `locale_audit.json`。"
                "由于 native tools、后端和动态拼接也可能使用资源，**候选死键不得直接删除**。\n\n"
                "## 异常\n\n"
                + ("\n".join("- " + issue for issue in result["issues"]) or "无") + "\n")
    (output_dir / "locale_audit.md").write_text(markdown, encoding="utf-8")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--app-zip", type=Path, help="Compare UI and locales in a built Core App ZIP")
    parser.add_argument("--report-dir", type=Path, help="Output JSON, Markdown and CSV audit")
    args = parser.parse_args()
    try:
        result = audit(args.app_zip)
    except (ValueError, UnicodeError, OSError, zipfile.BadZipFile) as error:
        print(f"LOCALE AUDIT FAILED: {error}", file=sys.stderr)
        return 2
    if args.report_dir:
        save_report(result, args.report_dir)
    print(f"Locale audit: {result['status'].upper()} | "
          f"literal={len(result['literal_references'])}, dynamic={len(result['dynamic_prefixes'])}, "
          f"unused_candidates={len(result['unused_candidate_keys'])}")
    for language, missing in result["missing_per_locale"].items():
        print(f"  {language}: {result['locale_key_counts'][language]} keys; {len(missing)} missing")
    for error in result["issues"]:
        print("ERROR:", error, file=sys.stderr)
    return 0 if result["status"] == "pass" else 1


if __name__ == "__main__":
    raise SystemExit(main())
