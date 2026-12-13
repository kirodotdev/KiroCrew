"""0.9.0 安装 bug 回归：退役路径 ``plan_retired_generated_seams`` 的白名单。

块A 把 ``dashboard/chat_title.py`` 加进 ``compatibility.json`` 的
``retired_generated_files``，却漏加进 ``crew_retirement.py`` 的"已批准退役
seam 白名单"集合。于是安装器遍历 retired 列表遇到 chat_title，不在白名单，
抛 ``unknown retired Crew seam`` 并 fail-closed 拒装。

本文件锁定修复，且证明 fail-closed 校验**未被削弱**：

* chat_title 作为白名单内的已批准退役项，能过白名单这一关（不抛 unknown）；
* 任意白名单外的 retired 项仍被 fail-closed 拒（unknown retired）；
* 全新安装/未曾装过 chat_title 补丁的情形：干净官方源被 inspect 判 clean，
  循环 ``continue``，根本走不到 ownership/snapshot 校验。

写法参考 ``tests/test_integration_install_boundaries.py``：只构造 target 与
一个临时 Crew 源目录，直接调退役 preflight，不做任何真实写入。
"""
from __future__ import annotations

from pathlib import Path

import pytest

from kiro_byo.host import integration_manager as im
from kiro_byo.host.crew_retirement import plan_retired_generated_seams

_PREFIX = "src/kiro_crew/"
_CHAT_TITLE = "src/kiro_crew/dashboard/chat_title.py"
#: 一个结构合法但不在白名单里的退役路径，用来证明 fail-closed 仍在。
_UNKNOWN_RETIRED = "src/kiro_crew/dashboard/not_approved_seam.py"

#: 干净官方 chat_title 源：无任何 BYO 痕迹，inspect 应判 clean。
_CLEAN_OFFICIAL_CHAT_TITLE = (
    "_TITLE_MODEL = 'auto'\n"
    "\n"
    "async def generate_title():\n"
    "    return await run_bg_oneliner(model=_TITLE_MODEL)\n"
)


def _make_target(tmp_path: Path, retired: list[str], *, seam_text: dict[str, str]):
    """构造一个最小 IntegrationTarget，并在临时 Crew 包里铺好退役 seam 源文件。

    seam_text: rel -> 文件内容；省略的 rel 不落盘（用来测 missing/unknown 分支）。
    """
    crew = tmp_path / "site" / "kiro_crew"
    crew.mkdir(parents=True)
    for rel, text in seam_text.items():
        dst = crew.joinpath(*rel[len(_PREFIX):].split("/"))
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_text(text, encoding="utf-8")
    app_home = tmp_path / "home"
    adapter = tmp_path / "adapter"
    target = im.IntegrationTarget(
        "0.14.0", crew, crew.parent, adapter, "test",
        {"files": []},
        {"generated_files": [], "created_files": [],
         "retired_generated_files": retired, "transformer": "test"},
    )
    return target, app_home


def test_chat_title_passes_the_whitelist_gate(tmp_path: Path):
    """chat_title 在白名单内：不再抛 ``unknown retired Crew seam``。

    干净官方源 -> inspect clean -> continue，退役计划为空而非报错。
    """
    target, app_home = _make_target(
        tmp_path, [_CHAT_TITLE],
        seam_text={_CHAT_TITLE: _CLEAN_OFFICIAL_CHAT_TITLE},
    )
    plans = plan_retired_generated_seams(target, app_home, "0.14.0")
    assert plans == []  # clean official source -> continue, no restore planned


def test_unknown_retired_seam_still_fails_closed(tmp_path: Path):
    """白名单外的任意退役项仍被拒——证明没有放开校验。"""
    target, app_home = _make_target(
        tmp_path, [_UNKNOWN_RETIRED],
        seam_text={_UNKNOWN_RETIRED: "x = 1\n"},
    )
    with pytest.raises(im.IntegrationError, match=r"unknown retired Crew seam"):
        plan_retired_generated_seams(target, app_home, "0.14.0")


def test_clean_official_chat_title_continues_without_ownership_check(tmp_path: Path):
    """全新安装路径：chat_title 从没被 BYO 改过，inspect=clean -> continue。

    这里故意**不**提供任何 previous/integration.json、overlay 快照或 pristine
    备份。若退役路径错误地在 clean 情形仍去查 ownership，就会因缺这些证据而
    抛错；断言不抛，正好证明 clean 分支的 continue 对"未曾安装过 chat_title
    补丁"的情形成立。
    """
    target, app_home = _make_target(
        tmp_path, [_CHAT_TITLE],
        seam_text={_CHAT_TITLE: _CLEAN_OFFICIAL_CHAT_TITLE},
    )
    # app_home 下没有 data/integration.json，也没有任何 overlay/backup。
    assert not (app_home / "data" / "integration.json").exists()
    plans = plan_retired_generated_seams(target, app_home, "0.14.0")
    assert plans == []
