"""The backend SDK's Node lookups, Python child argv, suspend-aware clock and pack reaper.

Seam level 22. What is pinned: each name is the gateway's own helper, looked up at call
time so nothing is a copy, and published at level 22; the reaper removes only a stale
``tmp_pack_*`` and offers no age of its own; and the argv builder only builds a list.
"""

from __future__ import annotations

import inspect
import os
import sys
from pathlib import Path

from kiro_crew import env, git_tmp_packs, platform_compat
from kiro_crew.apps import backend_sdk as sdk
from kiro_crew.apps.backend_sdk import git_packs as sdk_git_packs
from kiro_crew.apps.backend_sdk import process as sdk_process
from kiro_crew.apps.backend_sdk import tools as sdk_tools

_ROUTES = {
    "find_node_tool": "tools",
    "isolated_python_argv": "tools",
    "node_bin_dirs": "tools",
    "awake_now": "process",
    "reap_stale_tmp_packs": "git_packs",
}


def test_every_name_is_exported_at_seam_level_twenty_two() -> None:
    for name, module in _ROUTES.items():
        assert name in sdk.__all__ and name in dir(sdk), name
        assert sdk._LAZY_EXPORTS[name] == module, name
        assert sdk._EXPORT_LEVELS[name] == 22 <= sdk.SDK_LEVEL, name
        assert callable(getattr(sdk, name)), name
    assert {"find_node_tool", "isolated_python_argv", "node_bin_dirs"} <= set(sdk_tools.__all__)
    assert "awake_now" in sdk_process.__all__
    routed = {name for name, module in sdk._LAZY_EXPORTS.items() if module == "git_packs"}
    assert routed == set(sdk_git_packs.__all__)


# ── Node ────────────────────────────────────────────────────────────────────


def test_node_bin_dirs_is_the_gateway_search(monkeypatch) -> None:
    dirs = ["/h/.local/share/mise/installs/node/22.1.0/bin", "/h/.volta/bin"]
    monkeypatch.setattr(env, "node_bin_dirs", lambda: tuple(dirs))
    assert sdk.node_bin_dirs() == tuple(dirs)


def test_find_node_tool_passes_its_arguments_and_reads_no_answer_of_its_own(monkeypatch) -> None:
    asked: list[tuple] = []

    def lookup(name: str, base_path: str | None = None) -> str | None:
        asked.append((name, base_path))
        return {"npm": "/opt/node/bin/npm", "npx": ""}.get(name)

    monkeypatch.setattr(env, "find_node_tool", lookup)
    assert sdk.find_node_tool("npm") == "/opt/node/bin/npm"
    assert sdk.find_node_tool("npx", "/usr/bin") is None
    assert sdk.find_node_tool("node") is None
    assert asked == [("npm", None), ("npx", "/usr/bin"), ("node", None)]


# ── the Python child argv ───────────────────────────────────────────────────


def test_isolated_python_argv_is_the_gateway_argv() -> None:
    argv = sdk.isolated_python_argv("-m", "pip", "--version")
    assert argv == platform_compat.isolated_python_argv("-m", "pip", "--version")
    assert argv[0] == sys.executable
    assert argv[-3:] == ["-m", "pip", "--version"]
    forced = sdk.isolated_python_argv("-m", "pip", force_isolation=True)
    assert forced == [sys.executable, "-s", "-m", "pip"]


def test_isolated_python_argv_keeps_a_stronger_isolation_flag() -> None:
    assert sdk.isolated_python_argv("-I", "-m", "pip", force_isolation=True) == [
        sys.executable,
        "-I",
        "-m",
        "pip",
    ]


def test_isolated_python_argv_forwards_its_keywords(monkeypatch) -> None:
    seen: list[tuple] = []

    def fake(*args, executable=None, force_isolation=False):
        seen.append((args, executable, force_isolation))
        return ("py", *args)

    monkeypatch.setattr(platform_compat, "isolated_python_argv", fake)
    assert sdk.isolated_python_argv("-c", "pass", executable="py") == ["py", "-c", "pass"]
    assert seen == [(("-c", "pass"), "py", False)]


# ── the clock ───────────────────────────────────────────────────────────────


def test_awake_now_is_the_gateway_clock(monkeypatch) -> None:
    assert isinstance(sdk.awake_now(), float)
    monkeypatch.setattr(platform_compat, "awake_now", lambda: 1234.5)
    assert sdk.awake_now() == 1234.5


# ── the pack reaper ─────────────────────────────────────────────────────────


def _pack_dir(tmp_path: Path) -> Path:
    pack = tmp_path / "clone" / ".git" / "objects" / "pack"
    pack.mkdir(parents=True)
    return pack


def test_reap_removes_only_a_stale_temporary_pack(tmp_path: Path) -> None:
    pack = _pack_dir(tmp_path)
    stale = pack / "tmp_pack_stale1"
    fresh = pack / "tmp_pack_fresh1"
    kept = pack / "pack-0001.pack"
    for path in (stale, fresh, kept):
        path.write_bytes(b"x")
    # An mtime at the epoch is older than any threshold; the fresh one was just written.
    os.utime(stale, (1, 1))
    os.utime(kept, (1, 1))
    reaped = sdk.reap_stale_tmp_packs(tmp_path / "clone")
    assert [os.path.normcase(p) for p in reaped] == [os.path.normcase(str(stale))]
    assert not stale.exists()
    assert fresh.exists() and kept.exists()


def test_reap_offers_no_age_and_uses_the_gateway_threshold(monkeypatch) -> None:
    assert list(inspect.signature(sdk.reap_stale_tmp_packs).parameters) == ["clone"]
    seen: list[tuple] = []

    def fake(clone, *, max_age_s=git_tmp_packs.TMP_PACK_MAX_AGE_S, now=None):
        seen.append((clone, max_age_s, now))
        return ["gone"]

    monkeypatch.setattr(git_tmp_packs, "reap_stale_tmp_packs", fake)
    assert sdk.reap_stale_tmp_packs("repo") == ["gone"]
    assert seen == [("repo", git_tmp_packs.TMP_PACK_MAX_AGE_S, None)]
