"""``dashboard_save`` with ``view_file``, and a template past its field ceiling.

``view_file`` is read by the gateway through the outbound-file gate
(``dashboard/handlers/dashboard_view_file.py``): the roots come from the vetted
session's provider, a sensitive path, a leaf link and a path outside every root are
refused with the same sentence as a missing file. A template manifest past
``manifest.MAX_FIELDS`` loads its first fields and names the rest.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from test_dashboard_save_tool import _client, _package_body, _Store

from kiro_crew import mcp_panel, platform_compat
from kiro_crew.artifact_store.dashboard_package import MAX_MODEL_FIELDS, parse_package
from kiro_crew.dashboard.handlers import agent_panel as routes
from kiro_crew.dashboard.handlers import dashboard_view_file
from kiro_crew.dashboard_templates.manifest import (
    LEFT_OUT_SAMPLE,
    MAX_FIELDS,
    ManifestError,
    parse_checked,
    parse_manifest,
)
from kiro_crew.messaging import outbound_files
from kiro_crew.testing.links import make_dir_link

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


def _allow_all(_path: str) -> bool:
    return True


def _deny_under(monkeypatch, denied: Path) -> list[str]:
    """Make the governance read ceiling deny every path under *denied*; return the asks."""
    from kiro_crew.platform import governance_profiles

    asked: list[str] = []

    def _permits(scope: str, item: str, **_kw: Any) -> Any:
        asked.append(item)
        assert scope == "filesystem.read"
        inside = item == str(denied) or item.startswith(str(denied) + os.sep)
        return SimpleNamespace(permitted=not inside)

    monkeypatch.setattr(governance_profiles, "governance_permits", _permits)
    return asked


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
async def test_a_path_the_read_ceiling_denies_is_refused(monkeypatch, store, tmp_path):
    # The PreToolUse gate never judges `view_file`, so the save itself asks.
    work, provider = _work(tmp_path)
    (work / "secrets").mkdir()
    page = work / "secrets" / "page.html"
    page.write_bytes(_PAGE.encode("utf-8"))
    asked = _deny_under(monkeypatch, work / "secrets")

    status, reply = await _save_with_provider(monkeypatch, provider, _body_with_file(page))

    assert (status, reply["error"]) == (400, dashboard_view_file.VIEW_FILE_UNREADABLE)
    assert _PAGE not in json.dumps(reply) and str(page) in asked
    assert store.records == {}


@pytest.mark.asyncio
async def test_a_path_the_read_ceiling_allows_still_saves(monkeypatch, store, tmp_path):
    work, provider = _work(tmp_path)
    page = work / "page.html"
    page.write_bytes(_PAGE.encode("utf-8"))
    asked = _deny_under(monkeypatch, work / "secrets")

    status, reply = await _save_with_provider(monkeypatch, provider, _body_with_file(page))

    assert status == 200, reply
    assert str(page) in asked
    [record] = store.records.values()
    assert parse_package(record.content)["view"] == {"html": _PAGE}


@pytest.mark.asyncio
async def test_a_link_to_a_path_the_read_ceiling_denies_is_refused(monkeypatch, store, tmp_path):
    # A folder link inside the root stays inside it, so the channel gate admits it;
    # the ceiling matches text, so only the real path names the denied folder.
    work, provider = _work(tmp_path)
    (work / "secrets").mkdir()
    (work / "secrets" / "page.html").write_bytes(_PAGE.encode("utf-8"))
    make_dir_link(work / "ok", work / "secrets")
    _deny_under(monkeypatch, (work / "secrets").resolve())

    status, reply = await _save_with_provider(
        monkeypatch, provider, _body_with_file(work / "ok" / "page.html")
    )

    assert (status, reply["error"]) == (400, dashboard_view_file.VIEW_FILE_UNREADABLE)
    assert store.records == {}


@pytest.mark.asyncio
async def test_a_denied_view_file_read_is_audited_as_dashboard_save(monkeypatch, store, tmp_path):
    from kiro_crew import sel as sel_module

    work, provider = _work(tmp_path)
    (work / "secrets").mkdir()
    page = work / "secrets" / "page.html"
    page.write_bytes(_PAGE.encode("utf-8"))
    _deny_under(monkeypatch, work / "secrets")
    rows: list[dict[str, Any]] = []
    fake = SimpleNamespace(log_governance_decision=lambda **kw: rows.append(kw))
    monkeypatch.setattr(sel_module, "sel", lambda: fake)

    status, _reply = await _save_with_provider(monkeypatch, provider, _body_with_file(page))

    assert status == 400
    assert [(r["tool_name"], r["scope"], r["item"], r["outcome"]) for r in rows] == [
        ("dashboard_save", "filesystem.read", str(page), "denied")
    ]


@pytest.mark.asyncio
async def test_a_view_file_with_a_nul_is_refused_not_a_server_error(monkeypatch, store, tmp_path):
    work, provider = _work(tmp_path)
    (work / "page.html").write_bytes(_PAGE.encode("utf-8"))

    status, reply = await _save_with_provider(
        monkeypatch, provider, _body_with_file(str(work / "page.html") + "\x00")
    )

    assert (status, reply["error"]) == (400, dashboard_view_file.VIEW_FILE_UNREADABLE)
    assert store.records == {}


def test_a_link_swapped_after_the_check_reads_only_the_file_judged(tmp_path):
    # The ceiling is asked of the OPENED file, so a swap between the path check and
    # the read cannot hand over the bytes of a target the ceiling never judged.
    work, provider = _work(tmp_path)
    (work / "pub").mkdir()
    (work / "pub" / "page.html").write_bytes(b"PUBLIC")
    (work / "secrets").mkdir()
    (work / "secrets" / "page.html").write_bytes(b"SECRET")
    link = work / "cur"
    make_dir_link(link, work / "pub")
    denied = str((work / "secrets").resolve())
    calls: list[str] = []

    def _allowed(path: str) -> bool:
        calls.append(path)
        if len(calls) == 2:
            # The swap lands after the path in hand was judged.
            # A junction is a directory on Windows, so it goes with rmdir.
            os.rmdir(link) if platform_compat.IS_WINDOWS else link.unlink()
            make_dir_link(link, work / "secrets")
        return not path.startswith(denied)

    html, refusal = dashboard_view_file.read_view_file(
        str(link / "page.html"), dashboard_view_file.session_roots(provider), _allowed
    )

    assert (html, refusal) == ("PUBLIC", None)


def test_a_windows_link_is_screened_before_anything_resolves_it(monkeypatch, tmp_path):
    # A simulated Windows host: the linked-ancestor screen must run before any call
    # that follows the link, which on Windows can reach a share the policy refuses.
    work, provider = _work(tmp_path)
    (work / "page.html").write_bytes(_PAGE.encode("utf-8"))
    roots = dashboard_view_file.session_roots(provider)
    order: list[str] = []
    real_realpath = os.path.realpath

    class _NT:
        name = "nt"

        def __getattr__(self, attr: str) -> Any:
            return getattr(os, attr)

    def _realpath(path: Any, *a: Any, **k: Any) -> str:
        order.append("realpath")
        return real_realpath(path, *a, **k)

    def _screen(_path: Any) -> None:
        order.append("screen")
        return None

    monkeypatch.setattr(os.path, "realpath", _realpath)
    monkeypatch.setattr(outbound_files, "os", _NT(), raising=False)
    monkeypatch.setattr(outbound_files, "screen_windows_linked_ancestors", _screen)

    assert dashboard_view_file.read_view_file(str(work / "page.html"), roots, _allow_all) == (
        None,
        dashboard_view_file.VIEW_FILE_UNREADABLE,
    )
    assert order and order[0] == "screen", order


def _no_read(monkeypatch) -> None:
    """Fail the test if the save asks the read ceiling or opens the page file."""
    from kiro_crew.dashboard.handlers import governance_reads

    def _read(*_a: Any, **_k: Any) -> Any:
        pytest.fail("the page file was read")

    monkeypatch.setattr(governance_reads, "read_permitted", _read)
    monkeypatch.setattr(dashboard_view_file, "read_session_view_file", _read)


@pytest.mark.asyncio
@pytest.mark.parametrize("exists", [False, True], ids=["missing-file", "existing-file"])
async def test_widgets_with_the_preview_off_are_refused_before_the_file_is_read(
    monkeypatch, store, tmp_path, exists
):
    from kiro_crew import widgets_preview

    work, provider = _work(tmp_path)
    page = work / "page.html"
    if exists:
        page.write_bytes(_PAGE.encode("utf-8"))
    monkeypatch.setattr(widgets_preview, "widgets_enabled", lambda: False)
    _no_read(monkeypatch)

    status, reply = await _save_with_provider(
        monkeypatch, provider, {**_body_with_file(page), "widgets": []}
    )

    assert (status, reply["code"]) == (403, widgets_preview.PREVIEW_OFF_CODE)
    assert store.records == {}


@pytest.mark.asyncio
async def test_a_credential_shaped_name_is_refused_before_the_file_is_read(
    monkeypatch, store, tmp_path
):
    work, provider = _work(tmp_path)
    page = work / "page.html"
    page.write_bytes(_PAGE.encode("utf-8"))
    body = _body_with_file(page)
    body["model"]["types"]["npm_" + "a1b2c3d4e5f6a7b8c9d0e1f2a3b4c5d6e7f8"] = {
        "type": "number",
        "source": {"agentic": True},
    }
    _no_read(monkeypatch)

    status, reply = await _save_with_provider(monkeypatch, provider, body)

    assert (status, reply["code"]) == (400, "unsafe_declared_name")
    assert store.records == {}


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
        assert dashboard_view_file.read_view_file(path, roots, _allow_all) == (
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
        str(work / "page.html") + "/", dashboard_view_file.session_roots(provider), _allow_all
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

    assert dashboard_view_file.read_view_file("//host/share/page.html", roots, _allow_all) == (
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


@pytest.mark.parametrize(
    "body",
    [
        {**_package_body(), "view_file": None},
        {
            **{k: v for k, v in _package_body().items() if k != "view"},
            "view": None,
            "view_file": "/work/page.html",
        },
    ],
    ids=["view-with-null-view_file", "view_file-with-null-view"],
)
def test_the_tool_refuses_both_page_keys_when_one_is_null(monkeypatch, body):
    # The save route counts a present key as sent, null included, and answers 400.
    monkeypatch.setattr(mcp_panel, "_strict_session_key", lambda: ("sk", ""))
    monkeypatch.setattr(mcp_panel, "_post", lambda *_a, **_k: pytest.fail("posted"))

    out = mcp_panel._call_tool_inner("dashboard_save", body)

    assert out == "Error: send the page as `view` or as `view_file`, not both"


@pytest.mark.parametrize("enabled", [True, False], ids=["preview-on", "preview-off"])
def test_the_tool_saves_with_null_widgets_and_keeps_the_stored_ones(monkeypatch, enabled):
    # An MCP client fills an unset optional argument with null, so null is not sent.
    from kiro_crew import widgets_preview

    sent: dict[str, Any] = {}
    monkeypatch.setattr(widgets_preview, "widgets_enabled", lambda: enabled)
    monkeypatch.setattr(mcp_panel, "_strict_session_key", lambda: ("sk", ""))

    def _post(path: str, payload: dict[str, Any], **_kw: Any) -> dict[str, Any]:
        sent["payload"] = payload
        return {"saved": {"package": "p", "package_version": 1, "fields": 2}}

    monkeypatch.setattr(mcp_panel, "_post", _post)
    out = mcp_panel._call_tool_inner("dashboard_save", {**_package_body(), "widgets": None})

    assert not out.startswith("Error"), out
    assert "widgets" not in sent["payload"]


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
    manifest = parse_checked(_manifest(39), _page(39))
    assert len(manifest.fields) == 39 and manifest.left_out == ()


def test_a_template_past_the_ceiling_keeps_its_first_fields_and_names_the_rest():
    count = MAX_FIELDS + 6
    # The page binds every declared field, the left-out ones included.
    manifest = parse_checked(_manifest(count), _page(count))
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


def test_a_template_far_past_the_ceiling_keeps_a_count_and_a_bounded_sample():
    count = MAX_FIELDS + 1500
    # The page binds every declared name, so parity needs the whole set, not the sample.
    manifest = parse_checked(_manifest(count), _page(count))

    assert manifest.left_out_count == 1500
    assert manifest.left_out == tuple(
        f"f{i:03d}" for i in range(MAX_FIELDS, MAX_FIELDS + LEFT_OUT_SAMPLE)
    )
    payload = {
        "template": {"id": "demo", "version": 1},
        "fields": [{"field": "f000", "type": "number", "source": "agentic"}],
        "left_out": list(manifest.left_out),
        "left_out_count": manifest.left_out_count,
        "mistakes": [{"field": "f000", "code": "wrong_type", "count": 2, "reason": "a number"}],
    }
    unfiltered = mcp_panel._render_fields(payload)
    assert "Left out (1500 past the 64-field limit" in unfiltered
    assert f"`f{MAX_FIELDS + LEFT_OUT_SAMPLE - 1:03d}` and 1480 more" in unfiltered
    assert len(unfiltered) < 2000
    # A filtered read lists only the left-out names it asked for, and still reaches
    # the mistake book after them.
    asked = mcp_panel._render_fields(payload, ["f000", "f065", "f065"])
    assert "Left out (1500 past the 64-field limit" in asked
    assert asked.count("`f065`") == 1 and "`f064`" not in asked and "more" not in asked
    assert "Not a field on your page" not in asked
    assert "2 times: wrong_type on `f000`" in asked
    # A filtered read asking for none of them prints no left-out line at all.
    assert "Left out" not in mcp_panel._render_fields(payload, ["f000"])


def test_a_cut_fields_reply_still_names_every_field_and_the_left_out_ones():
    """Large values come after the roster, so the response limit cannot cut a name."""
    from kiro_crew.validation_parts.wire_envelopes import MAX_RESPONSE_LEN, build_tool_response

    big = "x" * 3000
    rows = [
        {"field": f"f{i:03d}", "type": "string", "source": "agentic"}
        | ({"written": True, "value": big} if i < 39 else {})
        for i in range(MAX_FIELDS)
    ]
    payload = {
        "template": {"id": "demo", "version": 1},
        "fields": rows,
        "left_out": ["f064"],
        "left_out_count": 1,
    }
    text = mcp_panel._render_fields(payload)
    assert len(text) > MAX_RESPONSE_LEN
    sent = build_tool_response(text)["content"][0]["text"]
    assert "Left out (1 past the 64-field limit" in sent and "`f064`" in sent
    assert f"f{MAX_FIELDS - 1:03d}" in sent


def test_a_page_binding_a_name_no_manifest_declares_is_still_refused_past_the_ceiling():
    count = MAX_FIELDS + 1500
    with pytest.raises(ManifestError, match="binds 'zz_stray'"):
        parse_checked(_manifest(count), _page(count) + '<p data-dashboard-field="zz_stray"></p>')


def test_many_bad_names_past_the_ceiling_make_one_problem_line():
    raw = _manifest(MAX_FIELDS)
    for i in range(500):
        raw["fields"][f"Bad{i}"] = {"type": "number", "source": {"agentic": True}}

    with pytest.raises(ManifestError) as refused:
        parse_manifest(raw)

    assert refused.value.problems == [
        "field 'Bad0' (and 499 more past the limit): name must match " "^[a-z][a-z0-9_]{0,63}\\Z"
    ]


def test_a_filtered_read_of_a_name_past_the_sample_says_it_may_be_left_out():
    payload = {
        "template": {"id": "demo", "version": 1},
        "fields": [{"field": "f000", "type": "number", "source": "agentic"}],
        "left_out": [f"f{i:03d}" for i in range(MAX_FIELDS, MAX_FIELDS + LEFT_OUT_SAMPLE)],
        "left_out_count": 1500,
    }
    text = mcp_panel._render_fields(payload, ["f500", "f500"])
    assert text.count("`f500`") == 1 and "Left out" not in text
    assert "also leaves out 1500 fields past the 64-field limit and names only 20" in text


def test_a_filtered_read_echoes_a_bounded_number_of_unknown_names():
    payload = {"template": {"id": "demo", "version": 1}, "fields": []}
    text = mcp_panel._render_fields(payload, [f"x{i}" for i in range(500)])
    assert "`x19` and 480 more" in text and "`x20`" not in text


def test_a_page_binding_many_undeclared_names_gets_a_bounded_refusal():
    with pytest.raises(ManifestError) as refused:
        parse_checked(
            _manifest(1),
            _page(1) + "".join(f'<p data-dashboard-field="g{i}"></p>' for i in range(2000)),
        )
    assert len(refused.value.problems) == 6
    assert refused.value.problems[-1] == (
        "template.html binds 1995 more fields, which the manifest does not declare"
    )


@pytest.mark.asyncio
async def test_the_fields_route_sends_a_count_and_a_sample_far_past_the_ceiling(monkeypatch):
    from kiro_crew import dashboard_agentic
    from kiro_crew.dashboard.handlers import agent_panel_dashboard as fields_route
    from kiro_crew.dashboard_templates import instance as instance_store

    record = SimpleNamespace(
        state=instance_store.STATE_LIVE,
        manifest=_manifest(MAX_FIELDS + 1500),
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
    assert payload["left_out_count"] == 1500
    assert payload["left_out"] == [
        f"f{i:03d}" for i in range(MAX_FIELDS, MAX_FIELDS + LEFT_OUT_SAMPLE)
    ]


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
    assert payload["left_out"] == ["f064", "f065"] and payload["left_out_count"] == 2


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


def test_the_instance_store_adopts_a_page_binding_names_past_the_sample(monkeypatch, tmp_path):
    """The store's write check and state read both see every left-out name."""
    import json

    from kiro_crew.dashboard_templates import catalog
    from kiro_crew.dashboard_templates import instance as instance_store

    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home"))
    count = MAX_FIELDS + 300
    page = tmp_path / "builtin" / "demo"
    page.mkdir(parents=True)
    (page / "manifest.json").write_text(
        json.dumps({**_manifest(count), "source": "builtin"}), encoding="utf-8"
    )
    (page / "template.html").write_text(_page(count), encoding="utf-8")
    monkeypatch.setattr(catalog, "builtin_dir", lambda: page.parent)

    instance_store.adopt("demo-bot", "demo")

    record = instance_store.read("demo-bot")
    assert record.state == instance_store.STATE_LIVE, record
    parsed = parse_manifest(dict(record.manifest))
    assert parsed.left_out_count == 300 and len(parsed.left_out) == LEFT_OUT_SAMPLE


def test_a_preview_past_the_ceiling_still_ends_with_the_apply_line():
    from kiro_crew.dashboard_templates.instance import Preview

    manifest = _manifest(400)
    manifest["fields"] = {
        f"f{i:03d}" + "x" * 60: spec for i, spec in enumerate(manifest["fields"].values())
    }
    wire = Preview("demo", "demo", 1, "<p></p>", manifest, 0).wire("demo")

    text = mcp_panel._render_preview(wire)

    assert len(wire["fields"]) == MAX_FIELDS and wire["left_out_count"] == 400 - MAX_FIELDS
    assert f"and {400 - MAX_FIELDS} more fields not loaded" in text
    assert text.endswith("re-read your [DASHBOARD] block before calling dashboard_apply.")
    assert len(text) < 8000
