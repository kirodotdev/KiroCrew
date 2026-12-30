"""Office parsing in a child process: what stops it, what it answers, and the pool it holds."""

from __future__ import annotations

import asyncio
import io
import json
import signal
import sys
import threading
import time
import zipfile
import zlib
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from dashboard_owner_helpers import as_owner
from defusedxml.ElementTree import ParseError

import kiro_crew.dashboard.handlers as handlers
import kiro_crew.dashboard.handlers.files as files
from kiro_crew import doc_parser, executors
from kiro_crew.doc_blocks import LaidText
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, async_wait_until

_CAPS = {"max_sheets": 5, "max_rows": 50, "max_cols": 50}

# One worker runs this file, so its parser children start one at a time.
pytestmark = pytest.mark.xdist_group(name="office_parse_child")


def _docx(text: str) -> bytes:
    ns = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("[Content_Types].xml", "<Types/>")
        zf.writestr(
            "word/document.xml",
            f'<w:document xmlns:w="{ns}"><w:body><w:p><w:r><w:t>{text}</w:t></w:r></w:p>'
            "</w:body></w:document>",
        )
    return buf.getvalue()


def _xlsx(*rows: list) -> bytes:
    from openpyxl import Workbook

    book = Workbook()
    for row in rows:
        book.active.append(row)
    buf = io.BytesIO()
    book.save(buf)
    return buf.getvalue()


@pytest.fixture
def office():
    from kiro_crew import office_extract

    return office_extract


@pytest.fixture
def child():
    from kiro_crew import office_extract_child

    return office_extract_child


@pytest.fixture(scope="module")
def parser():
    """One real parser child for every test that does not have to end it."""
    from kiro_crew.office_extract import OfficeExtractor

    with OfficeExtractor() as extractor:
        yield extractor


@pytest.fixture
def soon() -> float:
    """A deadline no healthy parse reaches."""
    return time.monotonic() + FALLBACK_TIMEOUT_SECS


@pytest.fixture
def child_code(monkeypatch, office):
    """Start *code* in place of the parser child."""

    def use(code: str) -> None:
        monkeypatch.setattr(
            office.platform_compat,
            "isolated_python_argv",
            lambda *_args: [sys.executable, "-c", code],
        )

    return use


class TestStops:
    def test_a_parse_past_the_deadline_is_ended(self, child_code, office):
        child_code("import time; time.sleep(600)")
        with office.OfficeExtractor() as extractor:
            proc = extractor._proc = office._spawn()
            with pytest.raises(office.OfficeParseStopped) as stopped:
                extractor.run(
                    "sheet", b"x", deadline=time.monotonic() + 0.5
                )  # flake-ok: expiry is the subject
        assert stopped.value.kind == "timeout"
        assert stopped.value.out_of_time
        assert proc.poll() is not None, "the child must not outlive its deadline"

    def test_a_document_the_child_never_reads_does_not_block_the_send(self, child_code, office):
        # More than a pipe holds, so the write itself is what the deadline ends.
        child_code("import time; time.sleep(600)")
        with (
            office.OfficeExtractor() as extractor,
            pytest.raises(office.OfficeParseStopped) as stopped,
        ):
            extractor.run(
                "sheet", b"x" * (4 << 20), deadline=time.monotonic() + 0.5
            )  # flake-ok: expiry is the subject
        assert stopped.value.kind == "timeout"

    def test_a_passed_deadline_starts_no_child(self, monkeypatch, office):
        monkeypatch.setattr(office, "_spawn", MagicMock(side_effect=AssertionError))
        with (
            office.OfficeExtractor() as extractor,
            pytest.raises(office.OfficeParseStopped) as stopped,
        ):
            extractor.run("sheet", b"x", deadline=0)
        assert stopped.value.kind == "timeout"

    def test_a_child_that_starts_past_the_deadline_is_ended(self, monkeypatch, office):
        now = [-1.0]
        late = MagicMock()

        def spawn():
            now[0] = 1.0
            return late

        monkeypatch.setattr(office, "time", SimpleNamespace(monotonic=lambda: now[0]))
        monkeypatch.setattr(office, "_spawn", spawn)
        monkeypatch.setattr(office, "_exchange", MagicMock(side_effect=AssertionError))
        with (
            office.OfficeExtractor() as extractor,
            pytest.raises(office.OfficeParseStopped) as stopped,
        ):
            extractor.run("sheet", b"x", deadline=0)
        assert stopped.value.kind == "timeout"
        late.wait.assert_called()

    def test_a_document_over_the_cap_starts_no_child(self, monkeypatch, office, soon):
        monkeypatch.setattr(office, "_spawn", MagicMock(side_effect=AssertionError))
        monkeypatch.setattr(office, "_MAX_DOCUMENT_BYTES", 3)
        with (
            office.OfficeExtractor() as extractor,
            pytest.raises(office.OfficeParseStopped) as stopped,
        ):
            extractor.run("sheet", b"four", deadline=soon)
        assert stopped.value.kind == "too_large"

    def test_a_child_that_ends_without_a_reply_is_a_stop(self, child_code, office, soon):
        child_code("pass")
        with (
            office.OfficeExtractor() as extractor,
            pytest.raises(office.OfficeParseStopped) as stopped,
        ):
            extractor.run("sheet", b"x", deadline=soon)
        assert stopped.value.kind == "protocol"
        assert not stopped.value.out_of_time

    def test_a_child_that_cannot_start_is_a_stop(self, monkeypatch, office, soon):
        monkeypatch.setattr(office, "popen_limited", MagicMock(side_effect=OSError("no")))
        with (
            office.OfficeExtractor() as extractor,
            pytest.raises(office.OfficeParseStopped) as stopped,
        ):
            extractor.run("sheet", b"x", deadline=soon)
        assert stopped.value.kind == "spawn"

    @pytest.mark.skipif(not hasattr(signal, "SIGXCPU"), reason="POSIX signals")
    def test_a_signal_says_which_ceiling(self, office):
        assert office._exit_kind(-signal.SIGXCPU) == "cpu"
        assert office._exit_kind(-signal.SIGKILL) == "killed"
        assert office._exit_kind(1) == "protocol"
        assert office.OfficeParseStopped("cpu").out_of_time


class TestAnswers:
    def test_one_child_serves_several_documents_past_a_bad_one(self, office, parser, soon):
        def text(data):
            return parser.run("text", data, deadline=soon, max_chars=None, layout=False)

        first = text(_docx("one"))
        pid = parser._proc.pid
        with pytest.raises(office.OfficeParseFailed):
            text(b"not a zip")
        second = text(_docx("two"))
        assert parser._proc.pid == pid
        assert (first, second) == ("one", "two")

    def test_a_sheet_sends_each_string_once(self, parser, soon):
        book = _xlsx(["same", "same", 1], ["=1+1", None, True])
        found = parser.run("sheet", book, deadline=soon, **_CAPS)
        strings = found["strings"]
        assert sorted(strings) == ["=1+1", "Sheet", "same"]
        same = strings.index("same")
        assert found["sheets"][0]["rows"] == [
            [[same], [same], 1],
            [[strings.index("=1+1"), 1], None, True],
        ]

    def test_search_rows_blocks_and_deck_text_come_back_from_a_child(self, office, parser, soon):
        caps = dict(max_chars=99, stride=1, max_members=99, max_expanded_bytes=1 << 20)
        found = office.workbook_rows(_xlsx(["a", "b"]), deadline=soon, office=parser, **caps)
        assert found["titles"] == ["Sheet"]
        assert [text for _label, text in found["rows"]] == ["a\tb"]
        blocks = parser.run("blocks", _docx("hello"), deadline=soon, layout=False)
        assert "hello" in json.dumps(blocks["blocks"])
        drawn = parser.run(
            "deck", _docx("hello"), deadline=soon, ext=".docx", slide_walk=False, max_chars=999
        )
        assert "hello" in drawn

    def test_a_late_child_still_stops_its_row_walk_early(self, monkeypatch, office, child, soon):
        sent = {}
        monkeypatch.setattr(
            office.OfficeExtractor, "run", lambda *_args, deadline, **args: sent.update(args)
        )
        caps = dict(max_chars=99, stride=1, max_members=99, max_expanded_bytes=1 << 20)
        office.workbook_rows(b"", deadline=soon, **caps)
        assert time.monotonic() < sent["stop_at"] < soon
        # The child reads its first row only once that moment has come.
        clock = SimpleNamespace(monotonic=lambda: sent["stop_at"])
        monkeypatch.setattr("kiro_crew.workbook_rows.time", clock)
        assert child.rows(_xlsx(["a"], ["b"]), **sent)["cut"]

    def test_text_equals_the_in_process_parser(self, tmp_path, office, parser):
        path = tmp_path / "a.docx"
        path.write_bytes(_docx("hello"))
        assert office.extract_text(str(path), office=parser) == "hello"
        assert doc_parser.extract_text(str(path)) == "hello"

    def test_an_unreadable_document_is_empty_and_a_stopped_one_is_not(
        self, tmp_path, child_code, office
    ):
        path = tmp_path / "a.docx"
        path.write_bytes(b"PK\x03\x04 broken")
        assert office.extract_text(str(path)) == ""
        assert office.extract_blocks(str(path)) == ([], False)
        path.write_bytes(_docx("hello"))
        child_code("pass")
        with pytest.raises(office.OfficeParseStopped):
            office.extract_text(str(path))

    def test_laid_text_survives_the_wire(self, office, child):
        laid = LaidText("a b", [(1, 2)], [(0, "x")])
        value = [{"text": laid, "plain": "p"}]
        sent = json.loads(json.dumps(child._pack(value)))
        got = office._unpack(sent)
        assert got == value
        assert got[0]["text"].breaks == laid.breaks
        assert got[0]["text"].removed == laid.removed
        assert type(got[0]["plain"]) is str

    def test_a_reply_past_the_ceiling_is_refused(self, monkeypatch, capsys, child):
        monkeypatch.setattr(child, "MAX_REPLY_BYTES", 40)
        child._send({"result": "x" * 100})
        assert json.loads(capsys.readouterr().out) == {"error": "too_large"}


def _expat_error(text: str, code: int) -> ParseError:
    error = ParseError(f"{text}: line 1, column 0")
    error.code, error.position = code, (1, 0)
    return error


_NO_MEMORY = pytest.mark.parametrize(
    "failure",
    [
        MemoryError(),
        _expat_error("out of memory", 1),
        RuntimeError("XML_ParserCreate failed"),
        zlib.error("Error -4 while decompressing data"),
    ],
    ids=["python", "expat", "expat-create", "zlib"],
)


class TestOutOfMemory:
    """A part there was no memory to read is never answered as a part with no text."""

    DECK = {"op": "deck", "ext": ".docx", "slide_walk": False, "max_chars": 999}
    TEXT = {"op": "text", "max_chars": None, "layout": False}
    BLOCKS = {"op": "blocks", "layout": False}

    @staticmethod
    def _docx_with(name: str, body: bytes) -> bytes:
        buf = io.BytesIO(_docx("drawn"))
        with zipfile.ZipFile(buf, "a") as zf:
            zf.writestr(name, body)
        return buf.getvalue()

    @staticmethod
    def _fail_on(monkeypatch, parser: str, marker: bytes, failure: Exception) -> None:
        from defusedxml.ElementTree import fromstring

        def parse(data):
            if marker in data:
                raise failure
            return fromstring(data)

        monkeypatch.setattr(parser, parse)

    @_NO_MEMORY
    def test_a_deck_member_fails_the_screen(self, monkeypatch, child, failure):
        data = self._docx_with("word/header1.xml", b"<h>unscreened</h>")
        self._fail_on(monkeypatch, "defusedxml.ElementTree.fromstring", b"unscreened", failure)
        assert child.answer(self.DECK, data).get("error") == "memory"

    @_NO_MEMORY
    @pytest.mark.parametrize("part", ["word/numbering.xml", "word/styles.xml"])
    def test_a_word_side_part_fails_the_document(self, monkeypatch, child, part, failure):
        data = self._docx_with(part, b"<side/>")
        self._fail_on(monkeypatch, "kiro_crew.doc_blocks._xml_fromstring", b"<side/>", failure)
        for request in (self.TEXT, self.BLOCKS):
            assert child.answer(request, data).get("error") == "memory"

    @_NO_MEMORY
    def test_a_word_body_is_not_an_empty_document(self, monkeypatch, child, failure):
        self._fail_on(monkeypatch, "kiro_crew.doc_blocks._xml_fromstring", b"drawn", failure)
        for request in (self.TEXT, self.BLOCKS):
            assert child.answer(request, _docx("drawn")).get("error") == "memory"

    @_NO_MEMORY
    def test_a_workbook_read_part_way_is_not_a_short_one(self, monkeypatch, child, failure):
        monkeypatch.setattr("kiro_crew.workbook_rows._walk", MagicMock(side_effect=failure))
        request = dict(op="rows", stop_at=time.monotonic() + FALLBACK_TIMEOUT_SECS, stride=1)
        request |= dict(max_chars=99, max_members=99, max_expanded_bytes=1 << 20)
        assert child.answer(request, _xlsx(["a"])).get("error") == "memory"

    @pytest.mark.parametrize("body", [b"<x:h>unscreened</x:h>", b"<h x:k='unscreened'/>"])
    def test_a_deck_part_with_an_unbound_prefix_fails_the_screen(self, child, body):
        """expat says this too when it had no memory to note a prefix the part declares."""
        reply = child.answer(self.DECK, self._docx_with("word/header1.xml", body))
        assert reply.get("error") == "parse"
        assert "unbound prefix" in reply["detail"]

    @pytest.mark.parametrize(
        "body", [b"<side><broken", b"<side></other>", b"\x00\x01 a font, not XML"]
    )
    def test_a_part_that_is_not_xml_is_still_passed_over(self, child, body):
        data = self._docx_with("word/styles.xml", body)
        assert "drawn" in child.answer(self.DECK, data)["result"]
        assert child.answer(self.TEXT, data) == {"result": "drawn"}
        assert "drawn" in json.dumps(child.answer(self.BLOCKS, data)["result"])

    def test_another_library_s_error_1_is_not_a_memory_failure(self, child):
        assert not child._is_memory_failure(_expat_error("internal error", 1))


@pytest.fixture
def unscreened():
    with (
        patch("kiro_crew.sel.sel"),
        patch("kiro_crew.dashboard.handlers.files.is_sensitive_path", return_value=False),
    ):
        yield


async def _get(handler, path) -> tuple[int, dict]:
    app = web.Application()
    app.router.add_get("/doc", handler)
    with patch("kiro_crew.dashboard.handlers._validate_dashboard_path", return_value=str(path)):
        async with TestClient(TestServer(as_owner(app))) as client:
            resp = await client.get("/doc", params={"path": str(path)})
            return resp.status, await resp.json()


class TestRoutes:
    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("handler", "name", "seam"),
        [
            ("api_file_sheet", "a.xlsx", "files.sheet_cells"),
            ("api_file_office_preview", "a.docx", "files.extract_text"),
        ],
    )
    async def test_a_parse_out_of_time_answers_parse_timeout(
        self, tmp_path, unscreened, handler, name, seam, office
    ):
        path = tmp_path / name
        path.write_bytes(_xlsx(["x"]) if name.endswith("xlsx") else _docx("x"))
        stop = office.OfficeParseStopped("timeout")
        with patch(f"kiro_crew.dashboard.handlers.{seam}", side_effect=stop):
            status, body = await _get(getattr(handlers, handler), path)
        assert (status, body["code"]) == (422, "parse_timeout")

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("kind", "status", "code"),
        [
            ("timeout", 422, "unreadable_deck"),
            ("memory", 422, "unreadable_deck"),
            ("spawn", 500, "read_failed"),
            ("protocol", 500, "read_failed"),
        ],
    )
    async def test_a_deck_is_unreadable_unless_the_parser_broke(
        self, tmp_path, unscreened, kind, status, code, office
    ):
        path = tmp_path / "a.docx"
        path.write_bytes(_docx("x"))
        stop = office.OfficeParseStopped(kind)
        with patch("kiro_crew.dashboard.handlers.office_deck.deck_text", side_effect=stop):
            got, body = await _get(handlers.api_file_office_deck, path)
        assert (got, body["code"]) == (status, code)

    @pytest.mark.asyncio
    async def test_a_deck_with_a_part_the_screen_refuses_is_not_served(self, tmp_path, unscreened):
        path = tmp_path / "a.docx"
        path.write_bytes(TestOutOfMemory._docx_with("word/header1.xml", b"<x:h>unscreened</x:h>"))
        status, body = await _get(handlers.api_file_office_deck, path)
        assert (status, body["code"]) == (422, "unreadable_deck")

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("kind", "status", "code"),
        [
            ("memory", 413, "document_expands_too_large"),
            ("killed", 413, "document_expands_too_large"),
            ("too_large", 413, "document_expands_too_large"),
            ("spawn", 500, "preview_extraction_failed"),
            ("protocol", 500, "preview_extraction_failed"),
        ],
    )
    async def test_a_document_past_another_ceiling_is_not_a_server_error(
        self, tmp_path, unscreened, kind, status, code, office
    ):
        path = tmp_path / "a.docx"
        path.write_bytes(_docx("x"))
        stop = office.OfficeParseStopped(kind)
        with patch("kiro_crew.dashboard.handlers.files.extract_text", side_effect=stop):
            got, body = await _get(handlers.api_file_office_preview, path)
        assert (got, body["code"]) == (status, code)

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("kind", "status", "code"),
        [
            ("memory", 413, "workbook_expands_too_large"),
            ("killed", 413, "workbook_expands_too_large"),
            ("too_large", 413, "workbook_text_too_large"),
            ("spawn", 500, "read_failed"),
            ("unbounded", 500, "read_failed"),
            ("protocol", 500, "read_failed"),
        ],
    )
    async def test_a_workbook_past_another_ceiling_says_which(
        self, tmp_path, unscreened, kind, status, code, office
    ):
        path = tmp_path / "a.xlsx"
        path.write_bytes(_xlsx(["x"]))
        stop = office.OfficeParseStopped(kind)
        with patch("kiro_crew.dashboard.handlers.files.sheet_cells", side_effect=stop):
            got, body = await _get(handlers.api_file_sheet, path)
        assert (got, body["code"]) == (status, code)

    def test_redaction_is_inside_the_deadline(self, monkeypatch):
        cells = {
            "strings": ["Sheet"],
            "sheets": [{"name": 0, "rows": [], "more_rows": False, "more_cols": False}],
            "total": 1,
        }
        monkeypatch.setattr(files, "sheet_cells", lambda *_a, **_k: cells)
        with pytest.raises(files._SheetRefusal) as refused:
            files._parse_workbook_grid(b"", time.monotonic() - 1)
        assert (refused.value.status, refused.value.code) == (422, "parse_timeout")


def _worker() -> str:
    return threading.current_thread().name


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("handler", "name"),
    [("api_file_sheet", "a.xlsx"), ("api_file_office_preview", "a.docx")],
)
async def test_an_office_parse_holds_no_transfer_worker(
    tmp_path, unscreened, monkeypatch, handler, name
):
    ran_on: list[str] = []

    def answer(value):
        def parse(*_args, **_kwargs):
            ran_on.append(_worker())
            return value

        return parse

    monkeypatch.setattr(files, "_parse_workbook_grid", answer({"sheets": []}))
    monkeypatch.setattr(files, "extract_text", answer("text"))
    path = tmp_path / name
    path.write_bytes(_xlsx(["x"]) if name.endswith("xlsx") else _docx("x"))
    status, _body = await _get(getattr(handlers, handler), path)
    assert status == 200
    assert ran_on and not any(worker.startswith("mc-pathxfer") for worker in ran_on)


@pytest.mark.asyncio
async def test_slow_parses_leave_the_transfer_workers_free(monkeypatch):
    monkeypatch.setattr(files, "_PATH_PROBE_ADMIT_TIMEOUT_SECS", FALLBACK_TIMEOUT_SECS)
    workers = executors._MAX_OFFICE_PARSE_WORKERS
    parsing: list[str] = []
    release = threading.Event()

    def parse() -> None:
        parsing.append(_worker())
        assert release.wait(FALLBACK_TIMEOUT_SECS)

    parses = [
        asyncio.create_task(files._run_path_probe(parse, office=True)) for _ in range(workers)
    ]
    try:
        await async_wait_until(lambda: len(parsing) == workers)
        assert (await files._run_path_probe(_worker, transfer=True)).startswith("mc-pathxfer")
        monkeypatch.setattr(files, "_PATH_PROBE_ADMIT_TIMEOUT_SECS", 0)
        with pytest.raises(files._PathProbeBusy):
            await files._run_path_probe(_worker, office=True)
    finally:
        release.set()
        await asyncio.gather(*parses)
    assert all(worker.startswith("mc-officeparse") for worker in parsing)
