#!/usr/bin/env python3
"""Static architecture gate for the canonical 0.11 layered ACP package.

Checks source module resolution without loading providers or user credentials.
A deliberate new top-level module requires explicit review of ROOT_MODULES.
"""
import ast
import json
import runpy
from importlib.util import resolve_name
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LAYERS = frozenset({"acp", "cardinal", "host", "runtime", "session", "models", "diagnostics", "platform"})
ROOT_MODULES = frozenset(['__init__', '__main__', 'adaptive_routing', 'agent_projection', 'bailian_contract', 'bootstrap_patch', 'capabilities', 'cli', 'code_intelligence', 'config', 'credential_store', 'crew_document_read', 'data_encoding', 'errors', 'host_acp_evidence', 'i18n', 'knowledge_language_guard', 'learned_tiers', 'mode_lifecycle', 'mode_plugin_install', 'mode_registry', 'native_local_metadata', 'native_specs', 'native_tools', 'paths', 'plugin_archive_names', 'policy_packs', 'presentation_language', 'process_isolation', 'process_manager', 'process_role', 'protocol', 'provider_catalog', 'provider_products', 'resource_contracts', 'sandbox', 'secure_http', 'specialist_contracts', 'specialist_router', 'specialist_tool_evidence', 'specialized_audio', 'specialized_images', 'specialized_media', 'specialized_media_reference', 'specialized_retrieval', 'specialized_speech', 'specialized_structured', 'specialized_text', 'specialized_transport', 'specialized_video', 'specialized_vision', 'state_io', 'stream_text', 'tool_center', 'web_read', 'web_tools', 'web_ui'])
FUNCTIONAL_MODULES = frozenset({"accounts"})
ENTRY = ("accounts/service.py", "acp/acp_adapter.py", "acp/acp_server.py", "cardinal/system.py", "runtime/turn_runner.py", "runtime/agent_loop.py", "host/integration_manager.py")

def verify(root=ROOT):
    pkg = root / "src/kiro_byo"
    issues = []
    extra = {f.stem for f in pkg.glob("*.py")} - ROOT_MODULES
    if extra:
        issues.append("Unreviewed root modules: " + ", ".join(sorted(extra)))
    for layer in sorted(LAYERS | FUNCTIONAL_MODULES):
        if not (pkg / layer / "__init__.py").is_file():
            issues.append("Missing canonical layer: " + layer)
    for entry in ENTRY:
        if not (pkg / entry).is_file():
            issues.append("Missing entry: " + entry)
    for retired in ("cardinal.py", "acp_adapter.py", "acp_server.py", "turn_runner.py", "integration_manager.py", "crew11_model_labels.py", "crew12_patch.py"):
        if (pkg / retired).exists():
            issues.append("Retired flat module: " + retired)
    for f in [*pkg.rglob("*.py"), *(root / "backend").rglob("*.py"), *(root / "integration").rglob("*.py")]:
        if "__pycache__" in f.parts:
            continue
        try:
            tree = ast.parse(f.read_text(encoding="utf-8-sig"), filename=str(f))
        except (OSError, SyntaxError, UnicodeError) as exc:
            issues.append(str(exc)); continue
        if f.is_relative_to(pkg):
            parts = ("kiro_byo", *f.relative_to(pkg).with_suffix("").parts)
        elif f.is_relative_to(root / "backend"):
            parts = ("Core", *f.relative_to(root).with_suffix("").parts)
        else:
            parts = ()
        owner = ".".join(parts[:-1])
        for node in ast.walk(tree):
            names = []
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom):
                if node.level and owner:
                    try:
                        names = [resolve_name("." * node.level + (node.module or ""), owner)]
                    except ImportError:
                        issues.append(f"{f.relative_to(root)}:{node.lineno}: invalid relative import"); continue
                elif not node.level and node.module:
                    names = [node.module]
            for name in names:
                name = name.removeprefix("Core.src.").removeprefix("src.")
                if not name.startswith("kiro_byo."):
                    continue
                path = pkg.joinpath(*name.split(".")[1:])
                if not (path.with_suffix(".py").is_file() or (path / "__init__.py").is_file()):
                    issues.append(f"{f.relative_to(root)}:{node.lineno}: unresolved {name}")
    # Functional ownership is orthogonal to the eight physical package layers.
    registry = runpy.run_path(str(pkg / "cardinal/module_registry.py"))
    modules, groups = registry["MODULES"], registry["GROUPS"]
    names = [m.name for m in modules]
    if len(names) != 14 or len(set(names)) != 14 or len(groups) != 5:
        issues.append("Cardinal module inventory must contain 14 unique modules in five groups")
    if any(m.group not in groups for m in modules):
        issues.append("Unknown functional classification")
    if len(registry["ROOT_OWNERS"]) != sum(len(v.split()) for v in registry["ROOT_FILES"].values()):
        issues.append("Multiple owners declared for a root module")
    if set(registry["PREFIXES"].values()) | set(registry["ROOT_OWNERS"].values()) != {"Core", *names}:
        issues.append("Functional ownership rules do not match module inventory")
    owners = {name: 0 for name in ["Core", *names]}
    for f in sorted(pkg.rglob("*.py")):
        rel = f.relative_to(pkg).as_posix()
        owner = registry["owner_of"](rel)
        if owner not in owners:
            issues.append("Unclassified Cardinal source: " + rel)
        else:
            owners[owner] += 1
    dependency_gate = runpy.run_path(str(root / "scripts/verify_cardinal_dependencies.py"))["verify"](root)
    for edge in dependency_gate["new_owner_edges"]:
        issues.append(f"Unreviewed Cardinal owner dependency: {edge['from']} -> {edge['to']}")
    return {"passed": not issues, "layers": sorted(LAYERS),
            "groups": {g: [m.name for m in modules if m.group == g] for g in groups},
            "source_ownership": owners, "dependency_gate": dependency_gate, "issues": issues}

if __name__ == "__main__":
    report = verify()
    print(json.dumps(report, ensure_ascii=False, indent=2))
    raise SystemExit(0 if report["passed"] else 1)
