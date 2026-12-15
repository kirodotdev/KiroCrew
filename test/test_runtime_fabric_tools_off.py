"""With the Runtime Fabric off, the tool lists are main's; on, they carry the fabric's part.

Each server's own ``tools/list`` builder is called as a tool server calls it, once with
no ``KIROCREW_RUNTIME_FABRIC`` (every test's default) and once with the
``runtime_fabric_on`` fixture. One pin per part the fabric adds: the ``mcp_servers``
argument of the four core tools and the sentences naming it, ``session_create`` and
``work_dispatch``'s arguments, the ``work_grant_mcp`` tool, ``work_ledger_read``'s
paging and ``accept_eval``'s settle. ``concurrency_cap`` is pinned with the store's
constants in ``test_work_ledger_tools``.
"""

from __future__ import annotations

import json
from typing import Any

import pytest

from kiro_crew import mcp_core_tool_list, mcp_dashboard_tool_list, mcp_work_tool_list
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS


def _tools(module: Any) -> dict[str, dict[str, Any]]:
    return {tool["name"]: tool for tool in module._list_tools()}


def _props(tool: dict[str, Any]) -> set[str]:
    return set(tool["inputSchema"]["properties"])


@pytest.fixture(params=[False, True], ids=["off", "on"])
def fabric(request) -> bool:
    if request.param:
        request.getfixturevalue("runtime_fabric_on")
    else:
        request.getfixturevalue("monkeypatch").setenv("KIROCREW_RUNTIME_FABRIC", "0")
    return request.param


@pytest.mark.parametrize(
    "name, sentence",
    [
        ("spawn_run", "Name the MCP servers the tasks call"),
        ("spawn_continue", "add an MCP server a run reported missing"),
        ("spawn_sub_agents", "Name the MCP servers the sub-agents call"),
        ("task_run", "Name the MCP servers the steps call"),
    ],
)
def test_the_core_tools_take_mcp_servers_only_with_the_fabric_on(fabric, name, sentence):
    tool = _tools(mcp_core_tool_list)[name]
    assert ("mcp_servers" in _props(tool)) is fabric
    assert (sentence in tool["description"]) is fabric


def test_workflow_run_names_mcp_servers_only_with_the_fabric_on(fabric):
    tool = _tools(mcp_core_tool_list)["workflow_run"]
    assert ("mcp_servers" in tool["description"]) is fabric


def test_session_create_takes_mcp_servers_only_with_the_fabric_on(fabric):
    assert ("mcp_servers" in _props(_tools(mcp_dashboard_tool_list)["session_create"])) is fabric


def test_work_dispatch_takes_its_batch_and_mcp_servers_only_with_the_fabric_on(fabric):
    tool = _tools(mcp_dashboard_tool_list)["work_dispatch"]
    for name in ("items", "retry_unbound", "mcp_servers"):
        assert (name in _props(tool)) is fabric, name
    assert ("MANY ITEMS" in tool["description"]) is fabric
    assert (
        tool["description"].startswith(
            "Dispatch one work item per call (several go in one block): "
            "work_ledger_record action=create, then session_create, then "
            "work_ledger_record action=bind"
        )
        is not fabric
    )


def test_work_grant_mcp_is_listed_only_with_the_fabric_on(fabric):
    assert ("work_grant_mcp" in _tools(mcp_dashboard_tool_list)) is fabric


def test_work_ledger_read_pages_a_summary_only_with_the_fabric_on(fabric):
    tool = _tools(mcp_work_tool_list)["work_ledger_read"]
    for name in ("summary", "limit", "after"):
        assert (name in _props(tool)) is fabric, name
    assert ("summary=true" in tool["description"]) is fabric
    compact = tool["inputSchema"]["properties"]["compact"]["description"]
    assert compact.startswith("Status columns and the orphaned / stale /") is not fabric


def test_accept_eval_settles_only_with_the_fabric_on(fabric):
    tool = _tools(mcp_work_tool_list)["accept_eval"]
    for name in ("settle", "close_workers"):
        assert (name in _props(tool)) is fabric, name
    assert ("Without settle it is read-only" in tool["description"]) is fabric
    assert (" Read-only: settle a pass" in tool["description"]) is not fabric
    assert tool["description"].endswith("in a later step.") is not fabric


#: The five texts the fabric rewrites: on, each is the runtime fabric's byte for
#: byte, so the job-tool budgets in ``test_job_tools`` hold as they do with it on.
FIVE = [
    (mcp_work_tool_list, "work_ledger_read", None),
    (mcp_work_tool_list, "work_ledger_read", "compact"),
    (mcp_work_tool_list, "accept_eval", None),
    (mcp_work_tool_list, "accept_eval", "items"),
    (mcp_dashboard_tool_list, "work_dispatch", None),
]


@pytest.mark.parametrize("module, name, arg", FIVE)
def test_the_five_descriptions_are_the_trunks_on_and_mains_off(fabric, module, name, arg):
    from kiro_crew import fabric_texts_on

    tool = _tools(module)[name]
    text = tool["inputSchema"]["properties"][arg] if arg else tool
    trunk = fabric_texts_on.ON_TEXTS[f"desc:{name}" + (f".{arg}" if arg else "")]
    assert (text["description"] == trunk) is fabric


@pytest.mark.parametrize(
    "module", [mcp_core_tool_list, mcp_dashboard_tool_list, mcp_work_tool_list]
)
def test_a_second_list_is_the_first_byte_for_byte(fabric, module):
    """Nothing is appended twice or popped from a shared dict: each list is built fresh."""
    first = json.dumps(module._list_tools(), sort_keys=True)
    assert json.dumps(module._list_tools(), sort_keys=True) == first


def test_an_on_list_after_an_off_one_in_one_process_still_carries_the_arguments(monkeypatch):
    """Off pops from fresh copies only: a shared constant popped off would leave the
    later on list without the fabric's arguments."""
    modules = (mcp_core_tool_list, mcp_dashboard_tool_list, mcp_work_tool_list)
    for module in modules:
        module._list_tools()
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "1")
    core, dash, work = (_tools(m) for m in modules)
    assert "mcp_servers" in _props(core["spawn_run"])
    assert {"mcp_servers"} <= _props(dash["session_create"])
    assert {"items", "retry_unbound", "mcp_servers"} <= _props(dash["work_dispatch"])
    assert {"summary", "limit", "after"} <= _props(work["work_ledger_read"])
    assert {"settle", "close_workers"} <= _props(work["accept_eval"])


#: Each server's whole ``tools/list`` with the fabric off, by sha256 of its sorted JSON,
#: as a fresh process on a fresh home lists it (this suite's own floor changes a list).
#: The person's home is a fresh one too: the core list names the agents under
#: ``~/.kiro/agents``, so the real ``HOME`` would make the digest this host's.
# main a0c32180523 value: sha256(json.dumps(<module>._list_tools(), sort_keys=True)) with
# KIROCREW_HOME and HOME both empty folders and KIRO_HOME / XDG_* unset
MAINS_LIST_SHAS = {
    "mcp_core_tool_list": "acb5b87f427c3bc8fcc5bfe01be853b1c048e5347d40b7f21e78f130a3a50a23",
    "mcp_dashboard_tool_list": "bd66b6c5da17c182a28bdc784457e36c35ec78652a0aa2a74ac4dda992b03032",
    "mcp_work_tool_list": "f197169ff5e4552836f363d2161a7cde7e311e901a61d4822c86622a454a45f3",
}
#: Main's ``propose_hook`` names this platform's hook shell (``server_request._hook_shell``,
#: cmd.exe on Windows), so its sentences are put back to the POSIX ones the digest was
#: taken with: a no-op off Windows, and every other byte is still compared.
_LIST_SHAS_SCRIPT = """
import hashlib, json, importlib, sys
texts = {}
for name in ("mcp_core_tool_list", "mcp_dashboard_tool_list", "mcp_work_tool_list"):
    tools = importlib.import_module("kiro_crew." + name)._list_tools()
    texts[name] = json.dumps(tools, sort_keys=True)
from kiro_crew.mcp_tools.catalog.server_request import _hook_shell
for name, text in texts.items():
    for here, posix in zip(_hook_shell(sys.platform), _hook_shell("linux")):
        text = text.replace(json.dumps(here)[1:-1], json.dumps(posix)[1:-1])
    print(name, hashlib.sha256(text.encode()).hexdigest())
"""


def test_an_off_list_is_mains_byte_for_byte(tmp_path):
    import os
    import subprocess
    import sys
    from pathlib import Path

    import kiro_crew

    env = {k: v for k, v in os.environ.items() if not k.startswith("KIROCREW_")}
    for name in ("KIRO_HOME", "XDG_CONFIG_HOME", "XDG_DATA_HOME"):
        env.pop(name, None)
    home = tmp_path / "person"
    home.mkdir()
    env["HOME"] = env["USERPROFILE"] = str(home)
    env["KIROCREW_HOME"] = str(tmp_path / "crew")
    env["PYTHONPATH"] = str(Path(kiro_crew.__file__).parent.parent)
    out = subprocess.run(
        [sys.executable, "-c", _LIST_SHAS_SCRIPT],
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=FALLBACK_TIMEOUT_SECS,
        check=True,
    ).stdout
    assert dict(line.split() for line in out.splitlines()) == MAINS_LIST_SHAS
