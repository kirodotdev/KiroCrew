"""Native Crew code identity and cache isolation; no tool execution or network."""
import json
import sys
from concurrent.futures import ThreadPoolExecutor
from types import ModuleType

import pytest

from kiro_byo.runtime import mcp_client as mcp
from kiro_byo.paths import use_app_home

ENTRY = {"name": "kirocrew-core", "type": "stdio", "command": "crew-test",
         "args": ["mcp-core"], "env": [{"name":"SESSION", "value":"not-persisted"}]}
NAME = "kirocrew-core"
TOOL = {"name":"example", "description":"example schema", "inputSchema":{"type":"object"}}

@pytest.fixture(autouse=True)
def clear_cache():
    mcp.McpManager.clear_process_catalog_cache()
    yield
    mcp.McpManager.clear_process_catalog_cache()


def manager(home):
    with use_app_home(home):
        return mcp.McpManager([ENTRY])


def remember(manager, tool=TOOL):
    server = manager.servers[NAME]
    server.tools = [tool]
    manager._remember_tools(server)


def cache_file(home):
    return home / "data/mcp_catalog_cache_v1.json"


def test_uses_native_crew_code_identity(monkeypatch):
    host = ModuleType("kiro_crew")
    host.__path__ = []
    api = ModuleType("kiro_crew.code_fingerprint")
    api.code_fingerprint = lambda: "mtime:actual-host-version"
    monkeypatch.setitem(sys.modules, "kiro_crew", host)
    monkeypatch.setitem(sys.modules, "kiro_crew.code_fingerprint", api)
    assert mcp._crew_build_fingerprint() == "mtime:actual-host-version"


def test_native_identity_unavailable_does_not_reuse_or_persist(tmp_path, monkeypatch):
    monkeypatch.setattr(mcp, "_crew_build_fingerprint", lambda: None)
    first = manager(tmp_path)
    remember(first)
    assert not cache_file(tmp_path).exists()
    assert not manager(tmp_path).catalog_cache_hits


def test_native_build_change_invalidates_cache(tmp_path, monkeypatch):
    monkeypatch.setattr(mcp, "_crew_build_fingerprint", lambda: "host-A")
    remember(manager(tmp_path))
    assert manager(tmp_path).catalog_cache_hits == {NAME}
    monkeypatch.setattr(mcp, "_crew_build_fingerprint", lambda: "host-B")
    assert not manager(tmp_path).catalog_cache_hits


def test_cache_is_not_a_live_grant(tmp_path, monkeypatch):
    monkeypatch.setattr(mcp, "_crew_build_fingerprint", lambda: "host-A")
    remember(manager(tmp_path))
    mcp.McpManager.clear_process_catalog_cache()
    restored = manager(tmp_path)
    assert restored.catalog_cache_hits == {NAME}
    assert restored.bindings
    assert not restored.is_live_binding(next(iter(restored.bindings)))


def test_homes_and_worker_threads_remain_isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(mcp, "_crew_build_fingerprint", lambda: "host-A")
    a, b = tmp_path / "a", tmp_path / "b"
    first, second = manager(a), manager(b)
    with use_app_home(b), ThreadPoolExecutor(max_workers=1) as pool:
        pool.submit(remember, first).result(timeout=5)
    assert cache_file(a).is_file() and not cache_file(b).exists()
    assert not manager(b).catalog_cache_hits
    remember(second, {**TOOL,"name":"second"})
    assert "second" not in cache_file(a).read_text()
    assert '"name":"example"' not in cache_file(b).read_text()
    assert "not-persisted" not in cache_file(a).read_text()
    mcp.McpManager.clear_process_catalog_cache()
    assert manager(a).servers[NAME].tools[0]["name"] == "example"
    assert manager(b).servers[NAME].tools[0]["name"] == "second"


def test_legacy_cache_is_not_consumed(tmp_path, monkeypatch):
    monkeypatch.setattr(mcp, "_crew_build_fingerprint", lambda: "host-A")
    key = mcp.McpManager._catalog_key(manager(tmp_path).servers[NAME])
    f = cache_file(tmp_path); f.parent.mkdir(exist_ok=True)
    f.write_text(json.dumps({"schema_version":1,"catalogues":{key:[TOOL]}}))
    mcp.McpManager.clear_process_catalog_cache()
    assert not manager(tmp_path).catalog_cache_hits


def test_redirected_cache_is_not_overwritten(tmp_path, monkeypatch):
    monkeypatch.setattr(mcp, "_crew_build_fingerprint", lambda: "host-A")
    target = tmp_path / "unrelated.json"; target.write_text("keep")
    f = cache_file(tmp_path); f.parent.mkdir()
    try:
        f.symlink_to(target)
    except OSError:
        pytest.skip("symlink unavailable")
    remember(manager(tmp_path))
    assert target.read_text() == "keep"


def test_cache_write_failure_does_not_break_live_discovery(tmp_path, monkeypatch):
    from kiro_byo import state_io
    monkeypatch.setattr(mcp, "_crew_build_fingerprint", lambda: "host-A")
    def fail(*args, **kwargs):
        raise OSError("fixture disk unavailable")
    monkeypatch.setattr(state_io, "_atomic_json_write", fail)
    first = manager(tmp_path)
    remember(first)
    assert first.servers[NAME].tools == [TOOL]


def test_existing_other_process_cache_entry_survives_write(tmp_path, monkeypatch):
    monkeypatch.setattr(mcp, "_crew_build_fingerprint", lambda: "host-A")
    first = manager(tmp_path)
    f = cache_file(tmp_path); f.parent.mkdir()
    other = "b" * 64
    f.write_text(json.dumps({"schema_version":2,"catalogues":{other:[TOOL]}}))
    remember(first)
    assert other in json.loads(f.read_text())["catalogues"]
