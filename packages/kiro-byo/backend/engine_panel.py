"""Windows native-engine setup for the BYO App settings panel.

This is a deliberately narrow BYO-owned installer, not a Crew backend plugin:
- only a bundled, build-attested Windows ACP executable can be staged;
- never changes Crew config, source, registry, global environment or sessions;
- never claims an actual engine without host-correlated ACP evidence;
- host restart remains closed until supported on the actual target RC1.

Its import is side-effect free so the App's route registration remains light.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import uuid
from typing import Any, Callable, Mapping

if __package__ and "." in __package__:
    from ..src.kiro_byo import __version__ as VERSION
else:
    from kiro_byo import __version__ as VERSION
BINARY = "kiro-byo-acp.exe"
BUILD_MANIFEST = "BYO-ACP-BUILD.json"
_MAX_BINARY_BYTES = 1024 * 1024 * 1024
_MAX_MANIFEST_BYTES = 16384


class EnginePanelError(ValueError):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def _regular_file(path: Path, *, max_bytes: int) -> bool:
    try:
        info = path.lstat()
        return (stat.S_ISREG(info.st_mode)
                and not path.is_symlink()
                and 0 < info.st_size <= max_bytes
                and not (getattr(info, "st_file_attributes", 0) & 0x400))
    except OSError:
        return False


def _safe_directory(path: Path) -> bool:
    """Reject link/junction redirection at every existing ancestor."""
    try:
        for ancestor in (path, *path.parents):
            if not ancestor.exists() and not ancestor.is_symlink():
                continue
            info = ancestor.lstat()
            if not stat.S_ISDIR(info.st_mode) or stat.S_ISLNK(info.st_mode):
                return False
            if getattr(info, "st_file_attributes", 0) & 0x400:
                return False
        return True
    except OSError:
        return False


def _build_files(app_root: Path) -> tuple[Path, Path]:
    return app_root / "native" / BINARY, app_root / "native" / BUILD_MANIFEST


def _hash(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def verify_bundle(app_root: Path) -> dict[str, str]:
    """Reject unsigned/unexpected bundle metadata, corrupt and non-PE files.

    SHA256 detects corruption; it is not an official digital signature.
    """
    exe, manifest = _build_files(app_root)
    if not _regular_file(exe, max_bytes=_MAX_BINARY_BYTES):
        raise EnginePanelError("ENGINE_EXE_MISSING", "BYO App 尚未随附 Windows ACP EXE。")
    if not _regular_file(manifest, max_bytes=_MAX_MANIFEST_BYTES):
        raise EnginePanelError("ENGINE_MANIFEST_MISSING", "BYO Windows 构建清单缺失。")
    if not _safe_directory(exe.parent):
        raise EnginePanelError("ENGINE_BUNDLE_UNSAFE", "BYO 运行组件目录含有重解析链接。")
    try:
        meta = json.loads(manifest.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as exc:
        raise EnginePanelError("ENGINE_MANIFEST_INVALID", "BYO Windows 构建清单不可解析。") from exc
    if not isinstance(meta, dict) or set(meta) != {
        "schema_version", "file", "version", "sha256", "build_source", "official_signed"
    } or (meta.get("schema_version") != 1 or meta.get("file") != BINARY or
          meta.get("version") != VERSION or meta.get("official_signed") is not False or
          meta.get("build_source") != "Build-Windows-ACP-Exe.ps1" or
          not isinstance(meta.get("sha256"), str) or
          re.fullmatch(r"[a-f0-9]{64}", meta["sha256"]) is None):
        raise EnginePanelError("ENGINE_MANIFEST_INVALID", "BYO Windows 构建清单字段不符合当前契约。")
    with exe.open("rb") as stream:
        if stream.read(2) != b"MZ":
            raise EnginePanelError("ENGINE_EXE_INVALID", "随包运行组件不是 Windows PE 可执行文件。")
    if _hash(exe) != meta["sha256"]:
        raise EnginePanelError("ENGINE_HASH_MISMATCH", "随包运行组件 SHA256 校验失败。")
    return {"sha256": meta["sha256"], "version": meta["version"]}


def _root(environ: Mapping[str, str]) -> Path:
    local = environ.get("LOCALAPPDATA", "")
    if not local or not Path(local).is_absolute():
        raise EnginePanelError("ENGINE_LOCALAPPDATA_MISSING", "找不到 Windows 用户数据目录 LOCALAPPDATA。")
    root = Path(local) / "KiroBYO"
    if not _safe_directory(root):
        raise EnginePanelError("ENGINE_PATH_UNSAFE", "BYO 数据目录包含链接或重解析点，已拒绝操作。")
    return root


def _candidate_paths(environ: Mapping[str, str], kind: str) -> list[Path]:
    local = Path(environ.get("LOCALAPPDATA") or "C:/_absent")
    profile = Path(environ.get("USERPROFILE") or "C:/_absent")
    if kind == "crew":
        return [local / "Programs" / "KiroCrew" / "KiroCrew.exe",
                Path(environ.get("ProgramFiles") or "C:/_absent") / "KiroCrew" / "KiroCrew.exe",
                Path(environ.get("ProgramFiles(x86)") or "C:/_absent") / "KiroCrew" / "KiroCrew.exe"]
    return [local / "Programs" / "Kiro" / "bin" / "kiro-cli.exe",
            local / "kiro-cli" / "bin" / "kiro-cli.exe",
            profile / ".kiro" / "bin" / "kiro-cli.exe"]


def _find_executable(environ: Mapping[str, str], kind: str) -> Path:
    name = "KiroCrew.exe" if kind == "crew" else "kiro-cli.exe"
    values = _candidate_paths(environ, kind)
    system = shutil.which(name, path=environ.get("PATH"))
    if system:
        values.append(Path(system))
    found = [p for p in values if _regular_file(p, max_bytes=_MAX_BINARY_BYTES)
             and _safe_directory(p.parent)]
    if not found:
        raise EnginePanelError(
            "ENGINE_CREW_NOT_FOUND" if kind == "crew" else "ENGINE_KIRO_NOT_FOUND",
            "无法自动检测 KiroCrew 桌面程序。" if kind == "crew" else "无法自动检测官方 kiro-cli。",
        )
    # Multiple different candidates are ambiguous: do not guess a host executable.
    distinct = {str(p.resolve()).casefold(): p.resolve() for p in found}
    if len(distinct) > 1:
        raise EnginePanelError("ENGINE_PATH_AMBIGUOUS", "检测到多个安装路径，无法安全确定目标。")
    return next(iter(distinct.values()))


def project_host_and_native_status(
    observed: dict[str, Any], native: dict[str, Any], app_root: Path,
) -> dict[str, Any]:
    """Keep independent host integration and native override states distinct.

    This is intentionally not an ACP session verdict. The source adapter being
    packaged says only which installer may be offered, not whether the installed
    RC2 host passes its source contract or has started the BYO ACP process.
    """
    result = dict(observed)
    result["legacy_patches_present"] = bool(result.get("has_recorded_state"))
    result["deployment_mode"] = (
        "source-guarded-acp-gateway" if
        (app_root / "integration" / "kiro_crew" / "current" / "overlay").is_dir()
        else "native-executable-override"
    )
    result["native_engine"] = native
    return result


def panel_snapshot(app_root: Path, *, environ: Mapping[str, str] | None = None,
                   platform: str | None = None) -> dict[str, Any]:
    """Read-only; presence of a config file is NEVER session or doctor proof."""
    env = os.environ if environ is None else environ
    os_name = sys.platform if platform is None else platform
    bundle_error = ""
    digest = ""
    try:
        digest = verify_bundle(app_root)["sha256"]
    except EnginePanelError as exc:
        bundle_error = exc.code
    installed = False
    if os_name == "win32":
        try:
            bin_path = _root(env) / "bin" / BINARY
            installed = bool(digest and _regular_file(bin_path, max_bytes=_MAX_BINARY_BYTES)
                             and _hash(bin_path) == digest)
        except (EnginePanelError, OSError):
            pass
    # The optional 0.5.0-style *source-guarded host integration* is a separate
    # installation path and does not require a bundled Windows EXE.  Resource
    # presence is NOT host compatibility or approval; /integration audits that.
    host_integration_available = (
        app_root / "integration" / "kiro_crew" / "current" / "overlay"
    ).is_dir()
    return {
        "host_integration_available": host_integration_available,
        "recommended_install_path": (
            "host_source_preflight" if host_integration_available else "native_exe"
        ),
        "platform_supported": os_name == "win32",
        "bundle_verified": bool(digest),
        "bundle_error": bundle_error,
        "component_installed": installed,
        "doctor_verified": False,  # must be checked on the real machine; not a persisted claim
        "host_acp_verified": False,  # no trusted RC1 session-correlation hook
        "actual_engine": "unverified",
        "official_signed": False,
        "setup_action": "install" if os_name == "win32" and digest else "blocked",
        "notes": "安装状态不是当前 ACP 引擎证据；不改 KiroCrew 文件或全局环境变量。",
    }


def _run_probe(argv: list[str], env: dict[str, str], *, timeout: int = 20,
               require_version: bool = False,
               runner: Callable[..., Any] = subprocess.run) -> None:
    try:
        result = runner(argv, env=env,
                        stdout=subprocess.PIPE if require_version else subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL, timeout=timeout, check=False,
                        **({"text": True} if require_version else {}))
        if result.returncode != 0:
            raise EnginePanelError("ENGINE_PROBE_FAILED", "运行组件/doctor 检查失败；未写入启动配置。")
        if require_version:
            output = result.stdout or ""
            if not isinstance(output, str) or re.search(rf"(?<![\d.]){re.escape(VERSION)}(?![\d.])", output[:4096]) is None:
                raise EnginePanelError("ENGINE_VERSION_MISMATCH", f"随包运行组件版本不符合 BYO {VERSION}。")
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise EnginePanelError("ENGINE_PROBE_FAILED", "运行组件/doctor 超时或无法启动；未写入启动配置。") from exc


def install_component(app_root: Path, data_home: Path, *,
                      environ: Mapping[str, str] | None = None,
                      platform: str | None = None,
                      runner: Callable[..., Any] = subprocess.run) -> dict[str, Any]:
    """Install a bundled Windows EXE into BYO-owned LOCALAPPDATA, without restarting Crew.

    Staging is transactional. Any failure before commit leaves previous config
    untouched. On a machine with unverified host restart, no switch is attempted.
    """
    os_name = sys.platform if platform is None else platform
    if os_name != "win32":
        raise EnginePanelError("ENGINE_WINDOWS_REQUIRED", "运行组件安装仅支持 Windows 桌面版。")
    env = dict(os.environ if environ is None else environ)
    meta = verify_bundle(app_root)
    root = _root(env)
    crew = _find_executable(env, "crew")
    cli = _find_executable(env, "cli")
    if crew == cli:
        raise EnginePanelError("ENGINE_PATH_UNSAFE", "宿主与官方 CLI 路径不能相同。")
    # Use the EXISTING BYO data home; never make a blank directory and claim
    # it contains the user's Provider configuration.
    home = data_home.resolve(strict=True)
    if not home.is_dir() or not _safe_directory(home):
        raise EnginePanelError("ENGINE_HOME_INVALID", "当前 BYO 数据目录不可用或含有重解析链接。")
    agent = "kirocrew"
    userprofile = Path(env.get("USERPROFILE") or "C:/_absent")
    saved_agent = userprofile / ".kiro" / "agents" / (agent + ".json")
    if not _regular_file(saved_agent, max_bytes=4 * 1024 * 1024):
        raise EnginePanelError("ENGINE_AGENT_NOT_FOUND", "找不到现有 kirocrew Agent；请先在官方 KiroCrew 中完成 Agent 设置。")
    config_file = root / "native-launch.json"
    bin_dir = root / "bin"
    target = bin_dir / BINARY
    if not _safe_directory(bin_dir):
        raise EnginePanelError("ENGINE_PATH_UNSAFE", "运行组件安装目录含有重解析链接。")
    if config_file.exists():
        if not _regular_file(config_file, max_bytes=8192):
            raise EnginePanelError("ENGINE_CONFIG_CONFLICT", "已有启动配置不是普通文件。")
        try:
            previous = json.loads(config_file.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError) as exc:
            raise EnginePanelError("ENGINE_CONFIG_CONFLICT", "已有启动配置无法读取；不会覆盖。") from exc
        if not isinstance(previous, dict) or previous.get("schema_version") != 1:
            raise EnginePanelError("ENGINE_CONFIG_CONFLICT", "已有启动配置不兼容；不会覆盖。")
    else:
        previous = None
    if target.exists():
        if not _regular_file(target, max_bytes=_MAX_BINARY_BYTES) or _hash(target) != meta["sha256"]:
            raise EnginePanelError("ENGINE_EXISTING_EXE_CONFLICT", "已有不同的 BYO EXE，不能在运行时覆盖。")
    root.mkdir(parents=True, exist_ok=True)
    bin_dir.mkdir(parents=True, exist_ok=True)
    bundled, _ = _build_files(app_root)
    staging = bin_dir / (".staging-" + uuid.uuid4().hex + ".exe")
    staged_written = False
    created_target = False
    try:
        shutil.copyfile(bundled, staging)
        staged_written = True
        if _hash(staging) != meta["sha256"]:
            raise EnginePanelError("ENGINE_HASH_MISMATCH", "运行组件复制后校验失败。")
        # Synthetic command checks are not host ACP evidence. Do not persist
        # their output (it might contain account, Agent or credential data).
        _run_probe([str(staging), "--version"], env, require_version=True, runner=runner)
        _run_probe([str(staging), "acp", "--help"], env, runner=runner)
        _run_probe([str(cli), "whoami"], env, runner=runner)
        _run_probe([str(cli), "agent", "validate", "--path", str(saved_agent)], env, runner=runner)
        doctor_env = env.copy()
        doctor_env.update({"KIROCREW_KIRO_BIN": str(staging),
                           "KIRO_BYO_REAL_KIRO_CLI": str(cli),
                           "KIRO_BYO_HOME": str(home)})
        _run_probe([str(staging), "doctor", "--agent", agent, "--json"], doctor_env,
                   timeout=45, runner=runner)
        payload = {"schema_version": 1, "crew_exe": str(crew), "byo_acp_exe": str(target),
                   "real_kiro_cli_exe": str(cli), "byo_home": str(home),
                   "agent_for_doctor": agent}
        if previous is not None and previous != payload:
            raise EnginePanelError("ENGINE_CONFIG_CONFLICT", "已有启动配置与本次检测不一致；不会覆盖。")
        # Do not replace an installed running engine. Files are immutable by
        # default and the user's original config is left untouched on errors.
        if not target.exists():
            os.replace(staging, target)
            staged_written = False
            created_target = True
        if previous is None:
            cfg_temp = root / (".native-launch-" + uuid.uuid4().hex + ".json")
            try:
                cfg_temp.write_text(json.dumps(payload, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
                os.replace(cfg_temp, config_file)
            finally:
                if cfg_temp.exists():
                    cfg_temp.unlink()
        return {
            "component_installed": True,
            "doctor_checked_once": True,
            "host_acp_verified": False,
            "actual_engine": "unverified",
            "restart_performed": False,
            "official_signed": False,
        }
    except Exception:
        # Installing a *new* EXE must be atomic with installing its launcher
        # config. Preserve a previously installed target/config untouched.
        if created_target and not config_file.exists():
            try:
                target.unlink()
            except OSError:
                pass
        raise
    finally:
        if staged_written and staging.exists():
            staging.unlink()



def source_patch_snapshot(app_root: Path) -> dict[str, Any]:
    """Read-only RC3 settings projection, without EXE detection or staging."""
    overlay = app_root / "integration" / "kiro_crew" / "current" / "overlay"
    return {
        "deployment_mode": "source-guarded-acp-gateway",
        "recommended_install_path": "host_source_preflight",
        "host_integration_available": overlay.is_dir(),
        "independent_executable_required": False,
        "bundle_verified": False,
        "component_installed": False,
        "actual_engine": "unverified",
        "host_acp_verified": False,
        "setup_action": "integration_preflight",
        "notes": "仅使用 Crew Python 宿主源码补丁，安装前检查全部源码接缝（含动态定义所有者），备份并支持回滚；不安装独立 EXE。",
    }
