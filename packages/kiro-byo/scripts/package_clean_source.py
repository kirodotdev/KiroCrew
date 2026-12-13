#!/usr/bin/env python3
"""Build and verify the single, four-directory BYO source ZIP.

Uses only the Python standard library. Does not modify runtime code or user data.
A future file outside the reviewed source layout is rejected, not silently shipped.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import stat
import zipfile
from pathlib import Path, PurePosixPath

PARTS = ("Core", "Tiga", "Dyna", "Gaia")
CORE_TOP = {
    "AGENTS.md", "BUILD_INFO.json", "INSTALL.txt", "README.md",
    "Recover-Crew-Startup.cmd", "Recover-Crew-Startup.ps1", "VERSION",
    "app.json", "configure.ps1", "install_crew.py", "manage.ps1", "pyproject.toml",
    "cardinal_module_manifest.json", "manage_cardinal_modules.py",
}
CORE_DIRS = {"assets", "backend", "config", "docs", "integration", "scripts", "src", "tests", "tools", "ui"}
PLUGIN_TOP = {
    "Tiga": {"README.md", "build.py", "manifest.json", "policy.json"},
    "Dyna": {"README.md", "build.py", "manifest.json", "policy.json"},
    "Gaia": {"README.md", "build.py", "manifest.json", "policy.json"},
}
GAIA_DIRS = set()
REQUIRED = {
    "Core/app.json", "Core/BUILD_INFO.json", "Core/README.md",
    "Core/src/kiro_byo/acp/acp_adapter.py", "Core/src/kiro_byo/web_ui.py",
    "Core/src/kiro_byo/host/integration_manager.py", "Core/ui/index.mjs",
    "Core/ui/ui_common.mjs", "Core/ui/overview_page.mjs", "Core/ui/providers_page.mjs",
    "Core/ui/models_page.mjs", "Core/ui/modes_page.mjs", "Core/ui/accounts_page.mjs",
    "Core/ui/tasks_page.mjs", "Core/ui/records_page.mjs", "Core/ui/settings_page.mjs",
    "Core/docs/INSTALLATION.md", "Core/scripts/build_release.py",
    "Core/scripts/verify_055_plugin_integration.py",
    "Tiga/manifest.json", "Tiga/policy.json", "Dyna/manifest.json", "Dyna/policy.json",
    "Gaia/manifest.json", "Gaia/policy.json",
}
IGNORED_DIRS = {"__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache", ".git", ".venv", "node_modules", "dist", "build", "target"}
BLOCKED_NAMES = {".env", ".env.local", "providers.json", "native_tools.json", "acp_agents.json", "account_authorizations.json", "tool_providers.json", ".ds_store"}
PUBLIC_CONFIG_FILES = {"providers.example.json", "native_tools.example.json", "acp_agents.example.json", "tool_providers.example.json", "architecture_budget.json"}
BLOCKED_SUFFIXES = {".zip", ".whl", ".exe", ".dll", ".so", ".dylib", ".rlib", ".a", ".lib", ".pdb", ".log", ".pyc", ".pyo", ".bak", ".tmp", ".patch", ".pem", ".key", ".pfx", ".p12", ".lnk"}


def validate_name(name: str, *, directory: bool = False) -> None:
    normalized = name[:-1] if name.endswith("/") else name
    p = PurePosixPath(normalized)
    parts = p.parts
    if p.as_posix() != normalized or not parts or parts[0] not in PARTS or name.startswith("/") or "\\" in name or ":" in name:
        raise ValueError(f"unrecognized source path: {name}")
    if any(x in (".", "..") for x in name.split("/")):
        raise ValueError(f"unsafe path: {name}")
    validate_windows_parts(parts)
    if len(parts) == 1:
        if not directory:
            raise ValueError(f"file at top level is forbidden: {name}")
        return
    reject_native_experiment(p)
    if (any(x.startswith(".") for x in parts[1:])
            or any(x.lower() in BLOCKED_NAMES for x in parts[1:])):
        raise ValueError(f"sensitive/hidden artifact: {name}")
    if any(x in IGNORED_DIRS for x in parts):
        raise ValueError(f"generated directory in archive: {name}")
    if not directory and p.suffix.lower() in BLOCKED_SUFFIXES:
        raise ValueError(f"generated binary or archive in source: {name}")
    if parts[0] == "Core":
        if len(parts) > 2 and parts[1] == "config" and not directory and (len(parts) != 3 or parts[2] not in PUBLIC_CONFIG_FILES):
            raise ValueError(f"non-example configuration must not be distributed: {name}")
        if len(parts) == 2:
            if parts[1] not in CORE_TOP and not directory:
                raise ValueError(f"unreviewed Core root file: {name}")
        elif parts[1] not in CORE_DIRS:
            raise ValueError(f"unreviewed Core directory: {name}")
        if normalized.startswith("Core/src/kiro_byo/policy_packs/") or "gaia_private" in parts:
            raise ValueError(f"private/plugin payload must not be embedded in Core: {name}")
    elif parts[0] in ("Tiga", "Dyna"):
        if len(parts) != 2 or parts[1] not in PLUGIN_TOP[parts[0]]:
            raise ValueError(f"unexpected policy-plugin file: {name}")
    else:
        if len(parts) == 2:
            if parts[1] not in PLUGIN_TOP["Gaia"] and not directory:
                raise ValueError(f"unexpected Gaia root file: {name}")
        elif parts[1] not in GAIA_DIRS:
            raise ValueError(f"unexpected Gaia directory: {name}")


def validate_windows_parts(parts: tuple[str, ...]) -> None:
    # Win32 removes trailing spaces/dots and reserves device basenames even
    # with extensions. Reject instead of rewriting archive member identities.
    for part in parts:
        stem = part.split('.', 1)[0].rstrip(' ').upper()
        if (part.endswith((' ', '.'))
                or any(ord(c) < 32 or c in '<>:"/\\|?*' for c in part)
                or stem in {'CON', 'PRN', 'AUX', 'NUL', 'CONIN$', 'CONOUT$'}
                or re.fullmatch(r'(?:COM|LPT)[1-9¹²³]', stem)):
            raise ValueError(f'Windows invalid path component: {part!r}')


def register_case_path(seen: dict[str, str], name: str) -> None:
    # Windows extraction must not merge case-distinct files or directories.
    parts = PurePosixPath(name).parts
    validate_windows_parts(parts)
    for i in range(1, len(parts) + 1):
        prefix = '/'.join(parts[:i])
        prior = seen.setdefault(prefix.casefold(), prefix)
        if prior != prefix:
            raise ValueError(f'Windows case collision: {prior} / {prefix}')


def reject_native_experiment(path: PurePosixPath) -> None:
    # The retired experiment is not part of the source or production package.
    parts = {part.casefold() for part in path.parts}
    if (parts & {"rust_scheduler", ".cargo", "cargo.toml", "cargo.lock",
                 "rust-toolchain", "rust-toolchain.toml", "verify_rust_scheduler.py",
                 "verify_rust_batch.py", "test_cardinal_native_gate.py"}
            or path.suffix.lower() == ".rs"):
        raise ValueError(f"retired native experiment: {path}")


def iter_files(root: Path, *, ignore: set[str], skip_top: set[str]):
    """Prune generated/mutable subtrees before scanning them; never follow redirects."""
    def check(p: Path) -> None:
        if p.is_symlink() or (hasattr(p, 'is_junction') and p.is_junction()):
            raise ValueError(f"redirected source path: {p}")
    def on_error(error: OSError) -> None:
        raise error
    check(root)
    for folder, dirs, names in os.walk(root, topdown=True, onerror=on_error, followlinks=False):
        parent = Path(folder)
        for name in dirs + names:
            check(parent / name)
        dirs[:] = [name for name in dirs if name not in ignore
                   and not (parent == root and name in skip_top)]
        for name in names:
            path = parent / name
            if not stat.S_ISREG(path.lstat().st_mode):
                raise ValueError(f"non-regular source file: {path}")
            yield path


def collect_files(root: Path) -> list[tuple[str, Path]]:
    if not all((root / part).is_dir() for part in PARTS):
        raise ValueError("Core/, Tiga/, Dyna/, Gaia/ are all required")
    items: list[tuple[str, Path]] = []
    for part in PARTS:
        for p in iter_files(root / part, ignore=IGNORED_DIRS,
                            skip_top={"data"} if part == "Core" else set()):
            rel = p.relative_to(root)
            name = rel.as_posix()
            if p.name in (".DS_Store",) or p.suffix in (".pyc", ".pyo"):
                continue
            validate_name(name)
            items.append((name, p))
    case_paths: dict[str, str] = {}
    for name, _ in items:
        register_case_path(case_paths, name)
    existing = {name for name, _ in items}
    missing = REQUIRED - existing
    if missing:
        raise ValueError(f"missing required source: {sorted(missing)}")
    info = json.loads((root / "Core/BUILD_INFO.json").read_text(encoding="utf-8"))
    if info.get("release_approved") is not False:
        raise ValueError("unverified source must retain release_approved=false")
    return sorted(items)


def check_zip(path: Path) -> dict[str, object]:
    with zipfile.ZipFile(path) as archive:
        seen: set[str] = set()
        case_paths: dict[str, str] = {}
        roots = set()
        file_names: set[str] = set()
        directory_names: set[str] = set()
        for info in archive.infolist():
            validate_name(info.filename, directory=info.is_dir())
            register_case_path(case_paths, info.filename)
            member = PurePosixPath(info.filename)
            parents = {p.as_posix() for p in member.parents if p.parts}
            name = member.as_posix()
            if parents & file_names or (name in file_names if info.is_dir() else name in directory_names):
                raise ValueError(f'Windows file/directory collision: {info.filename}')
            directory_names.update(parents)
            if info.is_dir():
                directory_names.add(name)
            if info.filename in seen:
                raise ValueError(f"duplicate ZIP member: {info.filename}")
            seen.add(info.filename)
            roots.add(info.filename.split("/")[0])
            mode = (info.external_attr >> 16) & 0o170000
            if mode == stat.S_IFLNK:
                raise ValueError(f"symlink member forbidden: {info.filename}")
            if not info.is_dir():
                if mode not in (0, stat.S_IFREG):
                    raise ValueError(f"non-regular member: {info.filename}")
                file_names.add(info.filename)
                archive.read(info)  # checks CRC
        if roots != set(PARTS):
            raise ValueError(f"unexpected root directories: {sorted(roots)}")
        if missing := REQUIRED - file_names:
            raise ValueError(f"missing required source members: {sorted(missing)}")
        meta = json.loads(archive.read("Core/BUILD_INFO.json"))
        if meta.get("release_approved") is not False:
            raise ValueError("archive claims unverified release approval")
        return {"status": "PASS", "top_level": list(PARTS), "source_files": len(file_names),
                "bytes_zip": path.stat().st_size, "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
                "release_approved": False}


def build(root: Path, output: Path) -> dict[str, object]:
    root = root.resolve()
    output = output.resolve()
    if output.is_relative_to(root):
        raise ValueError("output ZIP must be outside input source tree")
    files = collect_files(root)
    output.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as archive:
        for part in PARTS:
            zi = zipfile.ZipInfo(part + "/", (2026, 11, 16, 0, 0, 0))
            zi.create_system = 3
            zi.external_attr = (stat.S_IFDIR | 0o755) << 16
            archive.writestr(zi, b"")
        for name, path in files:
            zi = zipfile.ZipInfo(name, (2026, 11, 16, 0, 0, 0))
            zi.create_system = 3
            zi.external_attr = (stat.S_IFREG | 0o644) << 16
            archive.writestr(zi, path.read_bytes(), compress_type=zipfile.ZIP_DEFLATED, compresslevel=9)
    return check_zip(output)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--source-root", type=Path, help="Directory directly containing Core/Tiga/Dyna/Gaia")
    group.add_argument("--check", type=Path, help="Audit an already-created four-directory ZIP")
    parser.add_argument("--output", type=Path, help="Output ZIP (required for --source-root)")
    args = parser.parse_args()
    if args.source_root and args.output is None:
        parser.error("--source-root requires --output")
    print(json.dumps(build(args.source_root, args.output) if args.source_root else check_zip(args.check),
                     ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
