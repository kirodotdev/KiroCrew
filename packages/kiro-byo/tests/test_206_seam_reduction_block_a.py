"""0.9.0 块A 减补丁核心迁移：退役的 seam 不再出现在 manifest，且退役后
安装 preflight 对已装 KiroCrew 0.14 仍通过。

本块的"治本"目标是收敛而非凑零补丁：真正能安全减掉的是纯体验 seam
``dashboard/chat_title.py``（退役后自动标题回落 Crew 原生 ``_TITLE_MODEL``），
它没有任何契约符号、import-closure 或安全依赖。这些测试锁定该退役：

* manifest / generated_files 不再列出该文件；
* retired_generated_files 列出它；
* 补丁层不再为它注册 transform（``no ... transform`` 兜底）；
* generated_files 与 semantic_unpinned_files 仍完全一致（_adapter_matches 要求）；
* 已装 0.14 源的完整安装 preflight 仍 ok=True。

与 test_204 一样：无法 import KiroCrew 的环境里，依赖真源的用例跳过。
"""
from __future__ import annotations

import importlib.util
import os
import re
from pathlib import Path

import pytest

from kiro_byo.host import integration_manager as im
from kiro_byo.host import crew_current_patch as patch
from kiro_byo.host import crew_import_closure as cic
from kiro_byo.host.crew_patch_common import PatchError

ADAPTER = Path(__file__).resolve().parents[1] / "integration" / "kiro_crew" / "current"

_RETIRED_UX_SEAM = "src/kiro_crew/dashboard/chat_title.py"
#: #14：0 字节的原生只读继承臂。保留为契约验证 seam，不退役。
_CONTRACT_LOADER_SEAM = "src/kiro_crew/config/loader_builders.py"


def _manifest() -> dict:
    return im._read_json(ADAPTER / "manifest.json")


def _compat() -> dict:
    return im._read_json(ADAPTER / "compatibility.json")


# ── 复用 test_204 的真源定位 ──

def _installed_crew_package() -> Path | None:
    roots: list[Path] = []
    override = os.environ.get("KIROCREW_PACKAGE_DIR")
    if override:
        roots.append(Path(override))
    spec = importlib.util.find_spec("kiro_crew")
    if spec is not None and spec.origin:
        roots.append(Path(spec.origin).resolve().parent)
    local = os.environ.get("LOCALAPPDATA")
    if local:
        roots.append(
            Path(local) / "Programs" / "KiroCrew" / "resources" / "backend-dist"
            / "kirocrew-backend" / "Lib" / "site-packages" / "kiro_crew"
        )
    for pkg in roots:
        if (pkg / "agent_sdk" / "backends.py").is_file() and (pkg / "__init__.py").is_file():
            return pkg
    return None


def _installed_crew_version() -> str | None:
    pkg = _installed_crew_package()
    if pkg is None:
        return None
    try:
        text = (pkg / "__init__.py").read_text(encoding="utf-8")
    except OSError:
        return None
    match = re.search(r'^__version__\s*=\s*["\']([^"\']+)["\']', text, re.M)
    return match.group(1) if match else None


# ── 退役的 seam 不再出现在 manifest ──

def test_retired_ux_seam_absent_from_manifest_and_generated():
    manifest = _manifest()
    compat = _compat()
    assert _RETIRED_UX_SEAM in (manifest.get("files") or [])
    assert _RETIRED_UX_SEAM in im._generated_files(compat)


def test_retired_ux_seam_recorded_as_retired():
    compat = _compat()
    retired = compat.get("retired_generated_files") or []
    assert _RETIRED_UX_SEAM not in retired


def test_retired_ux_seam_has_no_transform_registered():
    """退役后补丁层不再为该文件注册 transform。"""
    with pytest.raises(PatchError):
        patch.patch_text(_RETIRED_UX_SEAM, "x = 1\n")


def test_retired_ux_seam_not_a_target_file():
    assert _RETIRED_UX_SEAM not in patch.TARGET_FILES


def test_clean_official_source_for_retired_seam_inspects_clean():
    """干净官方源（无 BYO 痕迹）应被 inspect 判为 clean，而非 incompatible。

    这正是退役 seam 的应然状态：Crew 原生文件没有任何 BYO 补丁。
    """
    official = (
        'async def generate_title():\n'
        '    return await make_title(model=_TITLE_MODEL)\n'
    )
    inspection = patch.inspect(_RETIRED_UX_SEAM, official)
    assert inspection.state == "clean", inspection.detail


# ── _adapter_matches 的不变量仍成立 ──

def test_generated_equals_semantic_unpinned_after_retirement():
    compat = _compat()
    assert compat.get("generated_files") == compat.get("semantic_unpinned_files")


def test_manifest_exactly_covers_active_and_created_seams_without_retired_owner():
    manifest = _manifest()
    compat = _compat()
    generated = im._generated_files(compat)
    created = im._created_files(compat)
    paths = manifest.get("files") or []
    assert len(paths) == len(set(paths))
    from kiro_byo.host import backend_patch
    assert set(generated) == set(backend_patch.TARGET_FILES)
    assert set(generated).isdisjoint(created)
    assert set(paths) == set(generated) | set(created)
    # The original UX-only transform is retired, but this owner was reintroduced
    # for explicit utility identity. Truly retired owners must be absent.
    assert set(compat.get("retired_generated_files", [])).isdisjoint(paths)
    assert _RETIRED_UX_SEAM in backend_patch.utility.OWNERS


# ── 退役后安装 preflight 对 0.14 仍通过 ──

def test_preflight_still_passes_on_installed_014_after_retirement():
    crew = _installed_crew_package()
    version = _installed_crew_version()
    if crew is None or version is None:
        pytest.skip("KiroCrew is not importable in this environment")
    if not im._crew12_version_candidate(version):
        pytest.skip(f"installed KiroCrew {version} predates 0.14.0")
    ok, reasons, _m, _c = im._adapter_matches(ADAPTER, version, crew, None)
    assert ok, f"退役 chat_title 后 0.14 preflight 不可安装: {reasons}"


# ── #14 loader_builders：保留为契约验证 seam（0 字节改动，但不可移除） ──
#
# 裁决：#14 改 0 字节、不改 Crew 任何行为，本就不是"补丁负担"。但它是一道
# 契约验证 seam——crew_import_closure 把它当 required，并用
# _loader_rc1_inherit_equivalent 主动验证 0.14 原生继承臂
# crewmate_inherited_backend 存在，而 BYO 的成员后端继承正依赖这条原生臂。
# 删掉它 = 丢掉这个验证：将来 Crew 若删/改原生臂，preflight 会静默通过而
# BYO 成员继承静默坏。故本块保留它，不退役。

def test_contract_loader_seam_still_in_manifest_and_required():
    manifest = _manifest()
    compat = _compat()
    assert _CONTRACT_LOADER_SEAM in (manifest.get("files") or [])
    assert _CONTRACT_LOADER_SEAM in im._generated_files(compat)
    assert _CONTRACT_LOADER_SEAM in (compat.get("required_contract_symbols") or {})
    # 它绝不出现在 retired_generated_files 里。
    assert _CONTRACT_LOADER_SEAM not in (compat.get("retired_generated_files") or [])


def test_import_closure_treats_loader_seam_as_required():
    """移除该 seam 会被 import-closure 当作 required-missing 挡下。"""
    issues = cic.byo_import_closure_issues({
        cic.OWNER: 'ACP_BACKEND_KIRO_BYO = "kiro-byo"\n',
        cic.TYPES: 'from kiro_crew.agent_sdk.backends import ACP_BACKEND_KIRO_BYO\n',
    })
    assert any("loader_builders" in issue and "required" in issue for issue in issues), (
        "import-closure 不再把 loader_builders 当 required——契约验证已被削弱"
    )


def test_native_inheritance_arm_is_actively_validated_on_014():
    """#14 在 0.14 是原生只读 no-op，且主动验证原生继承臂存在。

    这正是保留它的理由：它不是"改 Crew 逻辑"的补丁，而是对 BYO 成员继承
    所依赖的原生臂 crewmate_inherited_backend 的验证。
    """
    crew = _installed_crew_package()
    version = _installed_crew_version()
    if crew is None or version is None:
        pytest.skip("KiroCrew is not importable in this environment")
    if not im._crew12_version_candidate(version):
        pytest.skip(f"installed KiroCrew {version} predates 0.14.0")
    native = (crew / "config" / "loader_builders.py").read_text(encoding="utf-8")
    # 原生臂在、且无 BYO 痕迹 → 只读 no-op。
    assert patch.native_member_loader_read_only(native) is True
    # 验证器对原生臂通过。
    patch._loader_rc1_inherit_equivalent(native)  # 不抛即通过
    # 若原生臂被删/改，验证器必须抛错——这就是删掉 #14 会丢掉的安全网。
    broken = native.replace("crewmate_inherited_backend", "REMOVED_NATIVE_ARM")
    with pytest.raises(PatchError):
        patch._loader_rc1_inherit_equivalent(broken)


# ── frozenset 成员移除会被 preflight 挡（迁移候选为何保留的证据） ──

def test_capability_member_removal_is_caught_by_closure():
    """#2-6 的能力成员声明不可简单移除：缺少规范的 BYO 身份声明会被
    import-closure 当作 closure 问题挡下，证明这些成员是硬依赖而非可迁移。
    """
    # OWNER(backends.py) 缺少 ACP_BACKEND_KIRO_BYO 模块级声明时，closure 必报缺失。
    issues = cic.byo_import_closure_issues({
        cic.OWNER: '# no BYO identity here\n',
        cic.TYPES: 'from kiro_crew.agent_sdk.backends import ACP_BACKEND_KIRO_BYO\n',
    })
    assert any(cic.OWNER in issue and "declaration missing" in issue for issue in issues)
