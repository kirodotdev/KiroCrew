"""``dashboard_save`` with ``view_file``, and a template past its field ceiling.

``view_file`` is read by the gateway through the outbound-file gate
(``dashboard/handlers/dashboard_view_file.py``): the roots come from the vetted
session's provider, a sensitive path, a leaf link and a path outside every root are
refused with the same sentence as a missing file. A template manifest past
``manifest.MAX_FIELDS`` loads its first fields and names the rest.
"""

from __future__ import annotations

import os
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from test_dashboard_save_tool import _client, _package_body, _Store

from kiro_crew import mcp_panel
from kiro_crew.artifact_store.dashboard_package import MAX_MODEL_FIELDS, parse_package
from kiro_crew.dashboard.handlers import agent_panel as routes
from kiro_crew.dashboard.handlers import dashboard_view_file
from kiro_crew.dashboard_templates.manifest import (
    MAX_FIELDS,
    ManifestError,
    check_parity,
    parse_manifest,
)
from kiro_crew.messaging import outbound_files

_PAGE = (
    '<p data-dashboard-field="open_prs"></p>\n<p data-dashboard-field="headline"></p>\n'
    "<!-- a page written to a file -->"
)


@pytest.fixture
def store(monkeypatch) -> _Store:
    s = _Store()
    monkeypatch.setattr(routes, "_dashboard_artifact_store", lambda: s, raising=False)
    return s


def _body_with_file(path: Path | str) -> dict[str, Any]:
    body = _package_body()
    del body["view"]
    body["view_file"] = str(path)
    return body


async def _save_with_provider(monkeypatch, provider: Any, body: dict[str, Any]):
    async with _client(monkeypatch) as client:
        state = client.server.app["state"]
        state.sessions = SimpleNamespace(get_provider=lambda _key: provider)
        resp = await client.post("/api/agent-panel/dashboard/save", json=body)
        return resp.status, await resp.json()


def _work(tmp_path: Path) -> tuple[Path, Any]:
    work = tmp_path / "work"
    work.mkdir()
    return work, SimpleNamespace(cwd=str(work), work_scratch_dir=None)


@pytest.mark.asyncio
async def test_a_page_in_the_working_directory_is_saved_as_view_html(monkeypatch, store, tmp_path):
    work, provider = _work(tmp_path)
    page = work / "page.html"
    page.write_bytes(_PAGE.encode("utf-8"))

    status, reply = await _save_with_provider(monkeypatch, provider, _body_with_file(page))

    assert status == 200, reply
    [record] = store.records.values()
    assert parse_package(record.content)["view"] == {"html": _PAGE}


@pytest.mark.asyncio
async def test_every_refused_path_answers_as_a_missing_file(monkeypatch, store, tmp_path):
    work, provider = _work(tmp_path)
    outside = tmp_path / "elsewhere.html"
    outside.write_bytes(_PAGE.encode("utf-8"))
    link = work / "link.html"
    try:
        link.symlink_to(work / "target.html")
        (work / "target.html").write_bytes(_PAGE.encode("utf-8"))
    except OSError:  # Windows without the symlink privilege: the other four still run
        link = work / "missing-link.html"
    sensitive = work / ".env"
    sensitive.write_bytes(_PAGE.encode("utf-8"))
    # The check lives in the channel gate's single-file read the reader goes through.
    monkeypatch.setattr(
        outbound_files, "is_sensitive_path", lambda p: os.path.basename(p) == ".env"
    )
    missing = work / "missing.html"

    for path in (outside, link, sensitive, missing, "relative.html"):
        status, reply = await _save_with_provider(monkeypatch, provider, _body_with_file(path))
        assert (status, reply["error"]) == (400, dashboard_view_file.VIEW_FILE_UNREADABLE), path
    assert store.records == {}


def test_a_dot_or_dot_dot_part_is_refused_before_any_read(monkeypatch, tmp_path):
    # Collapsing `current/..` by text can name another file than the OS reaches
    # through a linked `current`, so the path is refused as written.
    work, provider = _work(tmp_path)
    (work / "current").mkdir()
    (work / "page.html").write_bytes(_PAGE.encode("utf-8"))
    monkeypatch.setattr(
        outbound_files, "safe_read_file_bytes_nolink", lambda *_a, **_k: pytest.fail("read")
    )
    roots = dashboard_view_file.session_roots(provider)

    for path in (
        os.path.join(str(work), "current", "..", "page.html"),
        os.path.join(str(work), ".", "page.html"),
    ):
        assert dashboard_view_file.read_view_file(path, roots) == (
            None,
            dashboard_view_file.VIEW_FILE_UNREADABLE,
        ), path


@pytest.mark.skipif(os.name == "nt", reason="a trailing slash is a POSIX directory spelling")
def test_a_trailing_slash_on_posix_is_refused_like_a_missing_file(monkeypatch, tmp_path):
    # `abspath` drops the slash, so without this the file `page.html` would be read
    # for a path that, on POSIX, can only name a directory.
    work, provider = _work(tmp_path)
    (work / "page.html").write_bytes(_PAGE.encode("utf-8"))
    monkeypatch.setattr(
        outbound_files, "safe_read_file_bytes_nolink", lambda *_a, **_k: pytest.fail("read")
    )

    assert dashboard_view_file.read_view_file(
        str(work / "page.html") + "/", dashboard_view_file.session_roots(provider)
    ) == (None, dashboard_view_file.VIEW_FILE_UNREADABLE)


def test_a_unc_view_file_is_refused_before_any_probe(monkeypatch):
    # A simulated Windows host, as in test_outbound_files: the share the policy refuses
    # is screened by text in `local_path`, before the root lookup or any disk call,
    # even when a root would contain it.
    monkeypatch.setattr(outbound_files, "os", type("OS", (), {"name": "nt"})(), raising=False)
    monkeypatch.setattr(
        outbound_files, "is_unc_shape", lambda raw: raw.startswith(("//", "\\\\")), raising=False
    )
    monkeypatch.setattr(outbound_files, "unc_probe_allowed", lambda raw: False, raising=False)
    monkeypatch.setattr(outbound_files, "Path", lambda raw: pytest.fail(f"path built: {raw}"))
    monkeypatch.setattr(
        outbound_files, "read_admitted_file", lambda *_a, **_k: pytest.fail("probed")
    )
    roots = (outbound_files.ApprovedRoot(lexical="//host/share", read_root="//host/share"),)

    assert dashboard_view_file.read_view_file("//host/share/page.html", roots) == (
        None,
        dashboard_view_file.VIEW_FILE_UNREADABLE,
    )


@pytest.mark.asyncio
async def test_a_page_in_the_browser_snapshot_dir_answers_as_missing(monkeypatch, store, tmp_path):
    # The channel gate also admits the browser tool's screenshot directory; a page save
    # does not, so a file there reads exactly like a missing one.
    snaps = tmp_path / "crew-home" / "browser-snapshots"
    snaps.mkdir(parents=True)
    monkeypatch.setattr(outbound_files, "snapshot_dir", lambda: snaps)
    page = snaps / "page.html"
    page.write_bytes(_PAGE.encode("utf-8"))
    _work_dir, provider = _work(tmp_path)

    assert snaps.resolve() not in {
        Path(r.read_root).resolve() for r in dashboard_view_file.session_roots(provider)
    }

    status, reply = await _save_with_provider(monkeypatch, provider, _body_with_file(page))

    assert (status, reply["error"]) == (400, dashboard_view_file.VIEW_FILE_UNREADABLE)
    assert store.records == {}


@pytest.mark.asyncio
async def test_no_live_provider_means_no_root(monkeypatch, store, tmp_path):
    work, _provider = _work(tmp_path)
    page = work / "page.html"
    page.write_bytes(_PAGE.encode("utf-8"))

    status, reply = await _save_with_provider(monkeypatch, None, _body_with_file(page))

    assert (status, reply["error"]) == (400, dashboard_view_file.VIEW_FILE_UNREADABLE)
    assert store.records == {}


@pytest.mark.asyncio
async def test_the_sessions_own_scratch_is_a_root(monkeypatch, store, tmp_path):
    managed = tmp_path / "scratch-root"
    mine = managed / "abc123"
    mine.mkdir(parents=True)
    monkeypatch.setattr(outbound_files, "managed_scratch_root", lambda: managed)
    work, _p = _work(tmp_path)
    page = mine / "page.html"
    page.write_bytes(_PAGE.encode("utf-8"))
    provider = SimpleNamespace(cwd=str(work), work_scratch_dir=str(mine))

    status, reply = await _save_with_provider(monkeypatch, provider, _body_with_file(page))

    assert status == 200, reply


@pytest.mark.asyncio
async def test_view_and_view_file_together_are_refused(monkeypatch, store, tmp_path):
    work, provider = _work(tmp_path)
    page = work / "page.html"
    page.write_bytes(_PAGE.encode("utf-8"))
    body = {**_package_body(), "view_file": str(page)}

    status, reply = await _save_with_provider(monkeypatch, provider, body)

    assert status == 400 and "not both" in reply["error"]
    assert store.records == {}


def test_the_tool_forwards_the_path_and_no_view(monkeypatch):
    sent: dict[str, Any] = {}
    monkeypatch.setattr(mcp_panel, "_strict_session_key", lambda: ("sk", ""))

    def _post(path: str, payload: dict[str, Any], **_kw: Any) -> dict[str, Any]:
        sent["payload"] = payload
        return {"saved": {"package": "p", "package_version": 1, "fields": 2}}

    monkeypatch.setattr(mcp_panel, "_post", _post)
    mcp_panel._call_tool_inner("dashboard_save", _body_with_file("/work/page.html"))

    assert set(sent["payload"]) == {"model", "view_file", "theme"}
    assert sent["payload"]["view_file"] == "/work/page.html"


def test_the_tool_refuses_view_and_view_file_together(monkeypatch):
    monkeypatch.setattr(mcp_panel, "_strict_session_key", lambda: ("sk", ""))
    monkeypatch.setattr(mcp_panel, "_post", lambda *_a, **_k: pytest.fail("posted"))
    body = {**_package_body(), "view_file": "/work/page.html"}

    out = mcp_panel._call_tool_inner("dashboard_save", body)

    assert out.startswith("Error:") and "not both" in out


# A template past the ceiling keeps its card


def _manifest(count: int) -> dict[str, Any]:
    return {
        "id": "demo",
        "version": 1,
        "title": "Demo",
        "description": "A demo",
        "source": "user",
        "fields": {
            f"f{i:03d}": {"type": "number", "source": {"agentic": True}} for i in range(count)
        },
    }


def _page(count: int) -> str:
    return "".join(f'<p data-dashboard-field="f{i:03d}"></p>' for i in range(count))


def test_the_template_ceiling_is_the_packages():
    assert MAX_FIELDS == MAX_MODEL_FIELDS


def test_a_39_field_template_loads_whole():
    manifest = parse_manifest(_manifest(39))
    check_parity(manifest, _page(39))
    assert len(manifest.fields) == 39 and manifest.left_out == ()


def test_a_template_past_the_ceiling_keeps_its_first_fields_and_names_the_rest():
    count = MAX_FIELDS + 6
    manifest = parse_manifest(_manifest(count))
    # The page binds every declared field, the left-out ones included.
    check_parity(manifest, _page(count))
    assert list(manifest.fields) == [f"f{i:03d}" for i in range(MAX_FIELDS)]
    assert manifest.left_out == tuple(f"f{i:03d}" for i in range(MAX_FIELDS, count))


def test_a_bad_name_past_the_ceiling_refuses_the_manifest():
    raw = _manifest(MAX_FIELDS)
    raw["fields"]["Bad\ud800"] = {"type": "number", "source": {"agentic": True}}

    with pytest.raises(ManifestError) as refused:
        parse_manifest(raw)

    assert refused.value.problems == [
        f"field {'Bad' + chr(0xD800)!r}: name must match ^[a-z][a-z0-9_]{{0,63}}\\Z"
    ]


def test_a_good_name_past_the_ceiling_is_kept_in_left_out():
    assert parse_manifest(_manifest(MAX_FIELDS + 1)).left_out == (f"f{MAX_FIELDS:03d}",)


def test_dashboard_fields_names_the_left_out_fields():
    text = mcp_panel._render_fields(
        {"template": {"id": "demo", "version": 1}, "fields": [], "left_out": ["f064", "f065"]}
    )
    assert "Left out (2 past the 64-field limit" in text and "`f064`, `f065`" in text


@pytest.mark.asyncio
async def test_the_fields_route_names_the_left_out_fields(monkeypatch):
    from kiro_crew import dashboard_agentic
    from kiro_crew.dashboard.handlers import agent_panel_dashboard as fields_route
    from kiro_crew.dashboard_templates import instance as instance_store

    # The store's own record, as `read_instance` reads it: a live copy whose manifest is
    # the raw mapping, parsed on the way through.
    record = SimpleNamespace(
        state=instance_store.STATE_LIVE,
        manifest=_manifest(MAX_FIELDS + 2),
        package_slug="",
        instance_version=1,
    )
    monkeypatch.setattr(instance_store, "read", lambda _slug: record)
    monkeypatch.setattr(dashboard_agentic, "package_on_screen", lambda _slug: "")
    monkeypatch.setattr(fields_route, "_mistake_book", lambda _slot: {})
    monkeypatch.setattr(fields_route, "_instance_history", lambda *_a: ((), ()))
    monkeypatch.setattr(fields_route, "_current_values", lambda *_a, **_k: ({}, {}))
    monkeypatch.setattr(
        dashboard_agentic, "fields_for_agent", lambda *_a, **_k: {"template": {"id": "demo"}}
    )
    async with _client(monkeypatch) as client:
        resp = await client.get("/api/agent-panel/dashboard/fields")
        payload = await resp.json()

    assert resp.status == 200, payload
    assert payload["left_out"] == ["f064", "f065"]


def test_the_catalog_logs_left_out_fields_once_per_manifest(monkeypatch, tmp_path, caplog):
    import json
    import logging

    from kiro_crew.dashboard_templates import catalog

    page = tmp_path / "demo"
    page.mkdir()
    (page / "manifest.json").write_text(json.dumps(_manifest(MAX_FIELDS + 2)), encoding="utf-8")
    (page / "template.html").write_text(_page(MAX_FIELDS + 2), encoding="utf-8")

    with caplog.at_level(logging.INFO, logger=catalog.logger.name):
        catalog._scan(tmp_path, "user")
        catalog._scan(tmp_path, "user")

    lines = [r.getMessage() for r in caplog.records if "left out" in r.getMessage()]
    assert lines == [
        "dashboard template demo: 2 fields past the 64-field limit are left out: f064, f065"
    ]


def test_the_catalog_names_twenty_left_out_fields_and_counts_the_rest(tmp_path, caplog):
    import json
    import logging

    from kiro_crew.dashboard_templates import catalog

    count = MAX_FIELDS + 23
    page = tmp_path / "demo"
    page.mkdir()
    (page / "manifest.json").write_text(json.dumps(_manifest(count)), encoding="utf-8")
    (page / "template.html").write_text(_page(count), encoding="utf-8")

    with caplog.at_level(logging.INFO, logger=catalog.logger.name):
        catalog._scan(tmp_path, "user")

    [line] = [r.getMessage() for r in caplog.records if "left out" in r.getMessage()]
    named = ", ".join(f"f{i:03d}" for i in range(MAX_FIELDS, MAX_FIELDS + 20))
    assert line.endswith(f"left out: {named} and 3 more"), line


def test_a_removed_template_directory_is_dropped_from_the_logged_set(tmp_path):
    import json
    import shutil

    from kiro_crew.dashboard_templates import catalog

    for name in ("demo", "other"):
        page = tmp_path / name
        page.mkdir()
        manifest = {**_manifest(MAX_FIELDS + 1), "id": name}
        (page / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
        (page / "template.html").write_text(_page(MAX_FIELDS + 1), encoding="utf-8")
    catalog._scan(tmp_path, "user")
    assert set(catalog._left_out_logged) == {str(tmp_path / "demo"), str(tmp_path / "other")}

    shutil.rmtree(tmp_path / "demo")
    catalog._scan(tmp_path, "user")

    assert set(catalog._left_out_logged) == {str(tmp_path / "other")}


def test_a_left_out_key_already_pruned_by_another_scan_does_not_raise(monkeypatch, tmp_path):
    from kiro_crew.dashboard_templates import catalog

    class _PrunedMeanwhile(dict):
        """Lists its keys, then loses them, as when an overlapping scan pruned first."""

        def __iter__(self):
            keys = list(dict.keys(self))
            dict.clear(self)
            return iter(keys)

    held = _PrunedMeanwhile({str(tmp_path / "gone"): "digest"})
    monkeypatch.setattr(catalog, "_left_out_logged", held)

    catalog._forget_left_out_under(tmp_path, set())

    assert dict(held) == {}


def test_an_adopted_template_keeps_the_same_fields_after_a_reread(monkeypatch, tmp_path):
    """The record is stored with sorted keys; a re-read still cuts in manifest order."""
    import json

    from kiro_crew.dashboard_templates import catalog
    from kiro_crew.dashboard_templates import instance as instance_store

    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home"))
    names = ["summary"] + [f"f{i:03d}" for i in range(MAX_FIELDS - 1)] + ["a_extra"]
    manifest = {
        **_manifest(0),
        "source": "builtin",
        "fields": {n: {"type": "number", "source": {"agentic": True}} for n in names},
    }
    page = tmp_path / "builtin" / "demo"
    page.mkdir(parents=True)
    (page / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    (page / "template.html").write_text(
        "".join(f'<p data-dashboard-field="{n}"></p>' for n in names), encoding="utf-8"
    )
    monkeypatch.setattr(catalog, "builtin_dir", lambda: page.parent)
    assert str(instance_store.instance_dir("demo-bot")).startswith(str(tmp_path))

    instance_store.adopt("demo-bot", "demo")
    staged = instance_store.stage_preview("demo-bot", template_id="demo")

    for raw in (instance_store.read("demo-bot").manifest, staged.manifest):
        parsed = parse_manifest(dict(raw))
        assert "summary" in parsed.fields and "a_extra" not in parsed.fields
        assert parsed.left_out == ("a_extra",)
    reread = instance_store.staged_preview("demo-bot")
    assert reread is not None
    assert parse_manifest(dict(reread.manifest)).left_out == ("a_extra",)


@pytest.mark.asyncio
async def test_a_decomposed_unicode_file_name_is_read_as_that_exact_file(
    monkeypatch, store, tmp_path
):
    work, provider = _work(tmp_path)
    page = work / "cafe\u0301.html"
    page.write_bytes(_PAGE.encode("utf-8"))
    if not page.exists() or (work / "caf\u00e9.html").exists():
        pytest.skip("this filesystem folds Unicode forms, so the two names are one file")

    status, reply = await _save_with_provider(monkeypatch, provider, _body_with_file(page))

    assert status == 200, reply
    [record] = store.records.values()
    assert parse_package(record.content)["view"] == {"html": _PAGE}
