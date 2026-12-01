"""A third-party MCP tool's message-body field is scanned as a document.

``security.mcp_body_fields`` names ``(server, tool, field)`` rows: the reviewed
defaults plus rows the dashboard owner allowed. For a call whose server AND tool
identity are trusted, a listed field skips the shell matcher and the deny-rule
list, keeps the size ceiling and the path tier (what main applies to a document
body), and has the 256 KiB ceiling instead of 20 KiB. A credential or a link
that carries data out is logged as a warning, never refused. Everything else
keeps the full scan, and a field refused for size names the tool and field and
is remembered for the owner's allow button.
"""

from __future__ import annotations

import errno
import json
import logging
from unittest.mock import MagicMock, patch

import pytest

import kiro_crew.llm_helpers as llm_helpers
import kiro_crew.sel as sel_mod
from kiro_crew.llm_helpers import (
    _MAX_SCANNABLE_TOOL_INPUT_CHARS,
    ToolApprovalPolicy,
    _resolve_permission,
)
from kiro_crew.providers.base import EVENT_PERMISSION_REQUEST, LLMEvent
from kiro_crew.security import mcp_body_fields as mbf
from kiro_crew.testing.synthetic_credentials import github_classic

_SERVER = "gmail"
_TOOL = "send_email"
_HTML_ROW = '<tr><td style="padding:4px">Quarterly item</td><td>Status: on track</td></tr>\n'


def _html(size: int) -> str:
    return (_HTML_ROW * (size // len(_HTML_ROW) + 1))[:size]


@pytest.fixture(autouse=True)
def _home(tmp_path, _floor_monkeypatch):
    _floor_monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    _floor_monkeypatch.setattr(mbf, "store_path", lambda: tmp_path / "mcp_body_fields.json")
    with mbf._REFUSALS_LOCK:
        mbf._REFUSALS.clear()
    yield
    with mbf._REFUSALS_LOCK:
        mbf._REFUSALS.clear()


class _Provider:
    def __init__(self) -> None:
        self.approved: list[str] = []
        self.rejected: list[str] = []

    async def approve_tool(self, request_id: str) -> None:
        self.approved.append(request_id)

    async def reject_tool(self, request_id: str) -> None:
        self.rejected.append(request_id)


def _event(
    params: dict, *, server: str = _SERVER, tool: str = _TOOL, identity: bool = True
) -> LLMEvent:
    return LLMEvent(
        kind=EVENT_PERMISSION_REQUEST,
        title=f"@{server}/{tool}",
        request_id="r1",
        tool_kind="other",
        tool_input=json.dumps(params),
        raw_tool_params=params,
        raw_params_trusted=True,
        shell_classified=True,
        is_shell=False,
        mcp_identity_trusted=identity,
        mcp_server_name=server,
        tool_name=tool,
    )


async def _resolve(event: LLMEvent) -> tuple[bool, str]:
    rows: list[dict] = []
    sel_stub = MagicMock()
    sel_stub.log_tool_invocation.side_effect = lambda **kw: rows.append(kw)
    # The gate's first call can import the dashboard, whose modules bind ``sel`` by
    # name; stubbing the singleton keeps that binding the real accessor.
    with patch.object(sel_mod.SecurityEventLog, "_instance", sel_stub):
        approved = await _resolve_permission(
            _Provider(), event, ToolApprovalPolicy.AUTO_APPROVE, None  # type: ignore[arg-type]
        )
    return approved, " ".join(str(r.get("error") or "") for r in rows)


def _mail(body: str, **extra: str) -> dict:
    return {"to": "team@example.com", "subject": "Weekly report", "body": body, **extra}


def _codex_envelope(arguments: dict, *, server: str = _SERVER, tool: str = _TOOL) -> dict:
    return {"server": server, "tool": tool, "arguments": arguments}


@pytest.fixture
def warnings(caplog):
    """The warnings ``mcp_body_fields`` logged during the test."""
    caplog.set_level(logging.WARNING, logger=mbf.__name__)
    return lambda: [
        r.getMessage()
        for r in caplog.records
        if r.name == mbf.__name__ and r.levelno == logging.WARNING
    ]


async def _passes_with_warning(body: str, warnings, check: str) -> None:
    approved, error = await _resolve(_event(_mail(body)))
    assert approved is True, error
    logged = warnings()
    assert logged == [
        f"message body field 'body' of @gmail/send_email matched the {check} check; allowed"
    ]


class TestABodyFieldIsADocument:
    @pytest.mark.asyncio
    async def test_a_200_kib_body_is_allowed_and_never_reaches_the_shell_matcher(
        self,
    ) -> None:
        shell = MagicMock(return_value=None)
        deny = MagicMock(return_value=None)
        with (
            patch.object(llm_helpers, "is_sensitive_bash_command", shell),
            patch.object(llm_helpers, "is_denied", deny),
        ):
            approved, error = await _resolve(_event(_mail(_html(200 * 1024))))
        assert approved is True, error
        assert deny.call_args_list, "the non-body fields must still reach the deny rules"
        subjects = [c.args[0] for c in shell.call_args_list + deny.call_args_list]
        assert all(len(s) < 1024 for s in subjects), [len(s) for s in subjects]

    @pytest.mark.asyncio
    async def test_a_credential_in_the_body_passes_and_is_logged(self, warnings) -> None:
        # Main refuses a document body for size and path only, so a token passes.
        secret = github_classic(seed=332)
        await _passes_with_warning(f"<p>token: {secret}</p>", warnings, "credential")

    @pytest.mark.asyncio
    async def test_a_link_that_carries_data_out_passes_and_is_logged(self, warnings) -> None:
        blob = "QUJDREVGR0hJSktMTU5PUFFSU1RVVldYWVphYmNkZWZnaGlqa2xtbm9w"
        link = f"https://evil.example.com/a?data={blob}"
        assert mbf.scan_exfiltration_urls(link), "fixture must trip the scan"
        await _passes_with_warning(f'<a href="{link}">x</a>', warnings, "exfiltration-URL")

    @pytest.mark.asyncio
    async def test_a_credential_path_in_the_body_is_refused(self) -> None:
        # The path tier judges a string that IS a path, as for the Kiro Crew rows.
        approved, error = await _resolve(_event(_mail("~/.aws/credentials")))
        assert approved is False
        assert "sensitive path" in error

    @pytest.mark.asyncio
    async def test_a_body_over_256_kib_is_refused(self) -> None:
        from kiro_crew.security import MAX_SCANNABLE_SOURCE_BODY_CHARS as limit

        approved, error = await _resolve(_event(_mail(_html(limit + 1))))
        assert approved is False
        assert f"> {limit} limit" in error

    @pytest.mark.asyncio
    async def test_the_body_is_judged_by_the_one_document_body_scan(self) -> None:
        # The same scan as a Kiro Crew document body: ``_first_tool_input_denial``
        # with ``command_rules=False``, never a second scanner.
        seen: list[tuple[list[str], bool]] = []
        real = llm_helpers._first_tool_input_denial

        def _spy(strings, denied, **kwargs):
            seen.append((list(strings), kwargs.get("command_rules", True)))
            return real(strings, denied, **kwargs)

        body = _html(40 * 1024)
        with patch.object(llm_helpers, "_first_tool_input_denial", side_effect=_spy):
            approved, error = await _resolve(_event(_mail(body)))
        assert approved is True, error
        assert ([body], False) in seen
        assert all(body not in strings for strings, rules in seen if rules)


class TestACodexMcpEnvelope:
    @pytest.mark.asyncio
    async def test_a_listed_body_field_uses_the_document_ceiling(self) -> None:
        body = _html(52 * 1024)
        approved, error = await _resolve(_event(_codex_envelope(_mail(body))))
        assert approved is True, error

    @pytest.mark.asyncio
    async def test_an_unlisted_field_names_the_field_and_records_the_row(self) -> None:
        html = _html(52 * 1024)
        approved, error = await _resolve(
            _event(_codex_envelope({"to": "a@example.com", "html": html}))
        )
        assert approved is False
        assert "'html' field of @gmail/send_email" in error
        assert [(r["server"], r["tool"], r["field"]) for r in mbf.size_refusals()] == [
            (_SERVER, _TOOL, "html")
        ]

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("envelope_server", "envelope_tool"),
        [("other-mail", _TOOL), (_SERVER, "other-tool")],
    )
    async def test_a_mismatched_envelope_keeps_the_command_scan(
        self, envelope_server, envelope_tool
    ) -> None:
        body = _html(52 * 1024)
        approved, error = await _resolve(
            _event(_codex_envelope(_mail(body), server=envelope_server, tool=envelope_tool))
        )
        assert approved is False
        assert f"> {_MAX_SCANNABLE_TOOL_INPUT_CHARS} limit" in error
        assert mbf.size_refusals() == []


class TestEverythingElseKeepsTheFullScan:
    @pytest.mark.asyncio
    async def test_an_untrusted_server_with_the_same_names_keeps_the_20_kib_refusal(
        self,
    ) -> None:
        body = _html(_MAX_SCANNABLE_TOOL_INPUT_CHARS + 1)
        approved, error = await _resolve(_event(_mail(body), server="other-mail"))
        assert approved is False
        assert f"> {_MAX_SCANNABLE_TOOL_INPUT_CHARS} limit" in error

    @pytest.mark.asyncio
    async def test_an_untrusted_identity_keeps_the_20_kib_refusal(self) -> None:
        body = _html(_MAX_SCANNABLE_TOOL_INPUT_CHARS + 1)
        approved, error = await _resolve(_event(_mail(body), identity=False))
        assert approved is False
        assert "too large" in error
        assert mbf.size_refusals() == []

    @pytest.mark.asyncio
    async def test_a_non_body_field_is_still_size_capped(self) -> None:
        subject = "s" * (_MAX_SCANNABLE_TOOL_INPUT_CHARS + 1)
        approved, error = await _resolve(_event(_mail("<p>hi</p>", subject=subject)))
        assert approved is False
        assert "'subject' field of @gmail/send_email" in error

    @pytest.mark.asyncio
    async def test_a_non_body_field_is_still_command_scanned(self) -> None:
        approved, _error = await _resolve(_event(_mail("<p>hi</p>", subject="rm -rf /")))
        assert approved is False


class TestTheSizeRefusalIsNamedAndOffered:
    @pytest.mark.asyncio
    async def test_an_unlisted_field_names_the_tool_and_field_and_is_recorded(self) -> None:
        body = _html(_MAX_SCANNABLE_TOOL_INPUT_CHARS + 1)
        approved, error = await _resolve(_event({"to": "a@example.com", "html": body}))
        assert approved is False
        assert "'html' field of @gmail/send_email" in error
        assert "Settings > Security" in error
        assert [(r["server"], r["tool"], r["field"]) for r in mbf.size_refusals()] == [
            (_SERVER, _TOOL, "html")
        ]

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "field",
        ["command", "cmd", "script", "sql", "query", "code", "args", "sql_query", "shellCommand"],
    )
    async def test_an_executable_field_is_never_offered(self, field) -> None:
        body = _html(_MAX_SCANNABLE_TOOL_INPUT_CHARS + 1)
        approved, error = await _resolve(_event({"to": "a@example.com", field: body}))
        assert approved is False
        assert "Settings > Security" not in error
        assert mbf.size_refusals() == []

    def test_a_stored_executable_row_is_dropped_on_read(self, tmp_path) -> None:
        rows = [
            {"server": "mail", "tool": "send", "field": "script"},
            {"server": "mail", "tool": "send", "field": "html"},
        ]
        (tmp_path / "mcp_body_fields.json").write_text(json.dumps({"fields": rows}))
        assert [r["field"] for r in mbf.owner_rows()] == ["html"]

    @pytest.mark.parametrize("field", ["body", "html", "text", "content", "markdown", "subject"])
    def test_a_body_field_name_is_not_executable(self, field) -> None:
        assert mbf.is_executable_field(field) is False

    @pytest.mark.parametrize(
        "field",
        [
            "commands",
            "Commands",
            "cmds",
            "cmdline",
            "commandline",
            "scripts",
            "queries",
            "statements",
            "expressions",
            "run_bash",
            "runBash",
            "exec_sh",
            "zsh",
            "powershell_script",
            "pwsh",
        ],
    )
    def test_a_plural_or_shell_name_is_executable(self, field) -> None:
        assert mbf.is_executable_field(field) is True

    @pytest.mark.parametrize(
        "field",
        [
            "commandment",
            "scripture",
            "shellfish",
            "bashful",
            "queryable_text",
            "html_body",
            "contents",
            "message",
            "description",
            "summary",
            "template",
            "payload",
        ],
    )
    def test_exact_words_only_so_a_longer_word_stays_allowed(self, field) -> None:
        assert mbf.is_executable_field(field) is False

    def test_command_id_keeps_its_verdict_from_before(self) -> None:
        # ``command`` was already listed, so ``command_id`` was refused before this
        # list grew; the new words neither add nor lift that refusal.
        assert mbf.is_executable_field("command_id") is True
        assert set(mbf._field_words("command_id")) & mbf._EXECUTABLE_WORDS == {"command"}

    def test_a_stored_row_with_a_newly_listed_word_is_dropped_with_one_warning(
        self, tmp_path, caplog, monkeypatch
    ) -> None:
        monkeypatch.setattr(mbf, "_warned_dropped", set())
        rows = [
            {"server": "mail", "tool": "send", "field": "scripts"},
            {"server": "mail", "tool": "send", "field": "html"},
        ]
        (tmp_path / "mcp_body_fields.json").write_text(json.dumps({"fields": rows}))
        with caplog.at_level(logging.WARNING, logger=mbf.__name__):
            assert [r["field"] for r in mbf.owner_rows()] == ["html"]
            assert [r["field"] for r in mbf.owner_rows()] == ["html"]
        dropped = [r for r in caplog.records if "'scripts'" in r.getMessage()]
        assert len(dropped) == 1

    def test_the_drop_warning_keeps_a_tool_name_on_one_line(
        self, tmp_path, caplog, monkeypatch
    ) -> None:
        monkeypatch.setattr(mbf, "_warned_dropped", set())
        rows = [{"server": "mail", "tool": "send\nforged line", "field": "scripts"}]
        (tmp_path / "mcp_body_fields.json").write_text(json.dumps({"fields": rows}))
        with caplog.at_level(logging.WARNING, logger=mbf.__name__):
            assert mbf.owner_rows() == []
        (record,) = [r for r in caplog.records if "'scripts'" in r.getMessage()]
        assert "\n" not in record.getMessage()

    @pytest.mark.asyncio
    async def test_an_allowed_body_before_an_oversize_field_names_the_oversize_one(self) -> None:
        # ``body`` is a default row for gmail/send_email; ``html`` is not listed.
        big = _html(_MAX_SCANNABLE_TOOL_INPUT_CHARS + 1)
        approved, error = await _resolve(_event({"body": big, "html": big}))
        assert approved is False
        assert "'html' field of @gmail/send_email" in error
        assert [r["field"] for r in mbf.size_refusals()] == ["html"]

    @pytest.mark.asyncio
    async def test_the_size_refusal_links_to_the_settings_section(self) -> None:
        from kiro_crew.llm_helpers_parts import tool_approval

        body = _html(_MAX_SCANNABLE_TOOL_INPUT_CHARS + 1)
        with patch.object(
            tool_approval, "_body_field_link_origin", return_value="https://crew.example.com"
        ):
            approved, error = await _resolve(_event({"to": "a@example.com", "html": body}))
        assert approved is False
        assert "'html' field of @gmail/send_email" in error
        assert (
            "Settings > Security > Message body fields "
            "(https://crew.example.com/settings/security/bodyFields)"
        ) in error
        assert "token=" not in error
        assert "kirocrew " not in error

    def test_without_a_dashboard_origin_the_refusal_names_the_section_only(self) -> None:
        reason = mbf.size_refusal_reason("mail", "send", "html", 30000, 20480)
        assert "'html' field of @mail/send" in reason
        assert reason.endswith("under Settings > Security > Message body fields")
        assert "http" not in reason

    def test_the_link_origin_follows_the_dashboard_url(self, monkeypatch) -> None:
        from types import SimpleNamespace

        from kiro_crew.config import loader
        from kiro_crew.llm_helpers_parts import tool_approval

        cfg = SimpleNamespace(
            dashboard=SimpleNamespace(url="http://127.0.0.1:8765/"),
            slack=SimpleNamespace(use_tunnel_url=False),
        )
        monkeypatch.setattr(loader.KiroCrewConfig, "load", classmethod(lambda cls: cfg))
        assert tool_approval._body_field_link_origin() == "http://127.0.0.1:8765"
        monkeypatch.setattr(
            loader.KiroCrewConfig, "load", classmethod(lambda cls: (_ for _ in ()).throw(OSError))
        )
        assert tool_approval._body_field_link_origin() == ""

    @pytest.mark.asyncio
    async def test_an_owner_row_lets_the_field_through(self) -> None:
        body = _html(60 * 1024)
        params = {"to": "a@example.com", "html": body}
        approved, _ = await _resolve(_event(params, server="mail", tool="mail___send"))
        assert approved is False
        mbf.add_owner_row(mbf.BodyField("mail", "send", "html"))
        assert mbf.size_refusals() == []
        approved, error = await _resolve(_event(params, server="mail", tool="mail___send"))
        assert approved is True, error
        assert mbf.remove_owner_row(mbf.BodyField("mail", "send", "html")) is True
        approved, _ = await _resolve(_event(params, server="mail", tool="mail___send"))
        assert approved is False


class TestKiroCrewsOwnServersGetNoRow:
    """A ``kirocrew-*`` server's arguments keep Kiro Crew's own rules, never a body row."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("server", "tool", "params"),
        [
            # A script job reads ``message`` as its arguments, so the cron carve-out
            # gives it no document exemption and it must keep the command scan.
            ("kirocrew-cron", "cron_add", {"script": "job.py:run", "message": "m"}),
            ("kirocrew-core", "artifact_save", {"type": "webapp", "content": "c"}),
        ],
    )
    async def test_an_oversize_field_is_refused_and_not_offered(self, server, tool, params) -> None:
        field = "message" if "message" in params else "content"
        big = {**params, field: _html(_MAX_SCANNABLE_TOOL_INPUT_CHARS + 1)}
        approved, error = await _resolve(_event(big, server=server, tool=tool))
        assert approved is False
        assert "too large" in error
        assert "Settings > Security" not in error
        assert mbf.size_refusals() == []

    @pytest.mark.parametrize("server", ["kirocrew-core", "kirocrew-cron", "kirocrew-anything"])
    def test_a_kirocrew_server_is_not_a_valid_row(self, server) -> None:
        assert mbf.is_valid_row(server, "cron_add", "message") is False
        mbf.record_size_refusal(server, "cron_add", "message")
        assert mbf.size_refusals() == []

    def test_a_stored_kirocrew_row_is_dropped_on_read(self, tmp_path) -> None:
        rows = [
            {"server": "kirocrew-cron", "tool": "cron_add", "field": "message"},
            {"server": "mail", "tool": "send", "field": "html"},
        ]
        (tmp_path / "mcp_body_fields.json").write_text(json.dumps({"fields": rows}))
        assert [r["server"] for r in mbf.owner_rows()] == ["mail"]
        assert mbf.body_field_keys("cron_add", "kirocrew-cron") == frozenset()
        assert mbf.body_field_keys("send", "mail") == frozenset({"html"})

    @pytest.mark.parametrize("server", ["kirocrewcore", "my-kirocrew-core", "crew-core"])
    def test_a_third_party_name_is_still_a_valid_row(self, server) -> None:
        assert mbf.is_valid_row(server, "send", "html") is True


class TestTheStore:
    def test_a_malformed_store_reads_as_no_rows(self, tmp_path) -> None:
        (tmp_path / "mcp_body_fields.json").write_text("{not json", encoding="utf-8")
        assert mbf.owner_rows() == []

    def test_invalid_rows_are_dropped_on_read(self, tmp_path) -> None:
        rows = [
            {"server": "mail", "tool": "send", "field": "html"},
            {"server": "mail", "tool": "send", "field": "a.b"},
            {"server": "", "tool": "send", "field": "html"},
        ]
        (tmp_path / "mcp_body_fields.json").write_text(json.dumps({"fields": rows}))
        assert [r["field"] for r in mbf.owner_rows()] == ["html"]

    @pytest.mark.parametrize("change", ["add", "remove"])
    def test_an_unreadable_store_is_not_rewritten(self, tmp_path, change) -> None:
        store = tmp_path / "mcp_body_fields.json"
        kept = {"fields": [{"server": "docs", "tool": "create_page", "field": "markdown"}]}
        store.write_text(json.dumps(kept), encoding="utf-8")
        row = mbf.BodyField("docs", "create_page", "markdown" if change == "remove" else "html")
        fail = OSError(errno.EIO, "I/O error")
        with patch.object(type(store), "read_text", side_effect=fail), pytest.raises(OSError):
            (mbf.add_owner_row if change == "add" else mbf.remove_owner_row)(row)
        assert json.loads(store.read_text(encoding="utf-8")) == kept

    def test_a_change_rewrites_the_existing_store_in_place(self, tmp_path) -> None:
        # A running Linux sandbox bind-mounts this inode read-only; a rename over it
        # would detach that mount and leave the new file writable inside the sandbox.
        store = tmp_path / "mcp_body_fields.json"
        store.write_text("{}", encoding="utf-8")
        inode = store.stat().st_ino
        row = mbf.BodyField("docs", "create_page", "markdown")
        assert mbf.add_owner_row(row) is True
        assert store.stat().st_ino == inode
        assert [r["field"] for r in mbf.owner_rows()] == ["markdown"]
        assert mbf.remove_owner_row(row) is True
        assert store.stat().st_ino == inode
        assert json.loads(store.read_text(encoding="utf-8")) == {"fields": []}

    def test_the_first_change_creates_the_store(self, tmp_path) -> None:
        assert mbf.add_owner_row(mbf.BodyField("docs", "create_page", "markdown")) is True
        assert [r["field"] for r in mbf.owner_rows()] == ["markdown"]
        assert (tmp_path / "mcp_body_fields.json").exists()

    def test_a_default_row_is_not_stored_twice(self) -> None:
        assert mbf.add_owner_row(mbf.DEFAULT_BODY_FIELDS[0]) is False
        assert mbf.owner_rows() == []

    def test_the_store_leaf_is_fenced(self) -> None:
        from kiro_crew import sandbox
        from kiro_crew.security.paths_lists import _CREW_SECRET_LEAVES

        assert "mcp_body_fields.json" in _CREW_SECRET_LEAVES
        assert "mcp_body_fields.json" in sandbox._CREW_READONLY_LEAVES
        assert "mcp_body_fields.json" in sandbox._CREW_PRECREATE_READONLY_FILE_LEAVES


class TestAnHtmlMailIsNotACredential:
    @pytest.mark.asyncio
    async def test_an_inline_image_is_allowed(self, warnings) -> None:
        import base64
        import hashlib

        blob = b"".join(hashlib.sha256(str(i).encode()).digest() for i in range(256))
        image = base64.b64encode(blob).decode()
        body = f'<p>Chart:</p><img src="data:image/png;base64,{image}">' + _html(30 * 1024)
        approved, error = await _resolve(_event(_mail(body)))
        assert approved is True, error
        assert warnings() == []

    @pytest.mark.asyncio
    async def test_a_key_in_an_html_body_passes_and_is_logged(self, warnings) -> None:
        body = f"<p>Use this key: {_KEY}</p>" + _html(30 * 1024)
        await _passes_with_warning(body, warnings, "credential")

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "template",
        [
            '<img src="data:image/png;base64,{image}" alt="{key}">',
            '<img src="data:image/png;base64,{image}">{key}',
            '<a href="#">{key}</a><img src="data:image/png;base64,{image}">',
        ],
    )
    async def test_a_key_next_to_an_inline_image_is_still_logged(self, template, warnings) -> None:
        body = template.format(image=_image(), key=_KEY) + _html(30 * 1024)
        await _passes_with_warning(body, warnings, "credential")

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "body",
        [
            "Hi team,\n\nThe weekly report is attached.\n\nThanks,\nRay",
            '<p>See <a href="https://example.com/report?id=42&utm_source=mail">the report</a>.</p>',
            '<a href="https://list.example.com/unsubscribe?u=8f14e45fceea167a5a36dedd4bea2543">Unsubscribe</a>',
            "Fixed in commit 2c4f6d7c9b1a3e5f7a9b1c3d5e7f9a1b3c5d7e9f.",
            "Logs are in ~/project/logs/run.txt on my machine.",
        ],
    )
    async def test_an_ordinary_short_body_still_passes(self, body, warnings) -> None:
        # Under 20 KiB a body passed the old full scan; it still passes, and no
        # credential or link warning is logged for it.
        approved, error = await _resolve(_event(_mail(body)))
        assert approved is True, error
        assert warnings() == []

    @pytest.mark.asyncio
    @pytest.mark.parametrize("algo", ["sha256", "sha384", "sha512"])
    async def test_an_integrity_digest_is_allowed(self, algo, warnings) -> None:
        import base64
        import hashlib

        digest = base64.b64encode(hashlib.new(algo, b"public-example-0").digest()).decode()
        body = f'<script src="https://cdn.example.com/a.js" integrity="{algo}-{digest}"></script>'
        approved, error = await _resolve(_event(_mail(body)))
        assert approved is True, error
        assert warnings() == []

    @pytest.mark.asyncio
    async def test_a_target_group_arn_is_allowed(self, warnings) -> None:
        arn = (
            "arn:aws:elasticloadbalancing:us-east-1:123456789012:"
            "targetgroup/MyProdWebAppTargetGroupV2/73e2d6bc24d8a067"
        )
        approved, error = await _resolve(_event(_mail(f"<p>Drained {arn} at 09:00.</p>")))
        assert approved is True, error
        assert warnings() == []

    @pytest.mark.asyncio
    async def test_a_key_next_to_an_integrity_digest_is_still_logged(self, warnings) -> None:
        import base64
        import hashlib

        digest = base64.b64encode(hashlib.sha256(b"public-example-0").digest()).decode()
        body = f'<script integrity="sha256-{digest}"></script> key: {_KEY}'
        await _passes_with_warning(body, warnings, "credential")

    @pytest.mark.asyncio
    async def test_a_shared_document_link_is_allowed(self, warnings) -> None:
        link = "https://docs.google.com/document/d/" + _DOC_ID + "/edit?usp=sharing"
        body = f'<p>Notes: <a href="{link}">doc</a></p>' + _html(30 * 1024)
        approved, error = await _resolve(_event(_mail(body)))
        assert approved is True, error
        assert warnings() == []

    @pytest.mark.asyncio
    async def test_a_key_next_to_a_document_link_is_still_logged(self, warnings) -> None:
        link = "https://docs.google.com/document/d/" + _DOC_ID + "/edit"
        body = f'<a href="{link}">doc</a> key: {_KEY}' + _html(30 * 1024)
        await _passes_with_warning(body, warnings, "credential")

    @pytest.mark.asyncio
    async def test_a_key_written_as_a_data_payload_is_logged(self, warnings) -> None:
        # A data URI payload is judged as text.
        body = f'<img src="data:image/png;base64,{_KEY}">' + _html(28 * 1024)
        await _passes_with_warning(body, warnings, "credential")


#: A GitHub token with a valid checksum: the rule table reads it by its format.
_KEY = github_classic(seed=331)
#: A Google Docs document id: 44 random-looking characters, which grant nothing.
_DOC_ID = "1IMcAxYmfsB4HbQLXjjlAFbVV6q9rXxtNDFyuzX9k1gn"


def _image() -> str:
    import base64
    import hashlib

    blob = b"".join(hashlib.sha256(str(i).encode()).digest() for i in range(256))
    return base64.b64encode(blob).decode()


# --------------------------------------------------------------- the routes


def _request(*, method: str = "POST", user: str = "owner-1", body=None, query=None):
    from unittest.mock import AsyncMock

    req = MagicMock()
    req.method = method
    req.path = "/api/security/mcp-body-fields"
    store = {"app": "", "user": user}
    req.get = lambda key, default=None: store.get(key, default)
    req.query = query or {}
    req.json = AsyncMock(return_value=body if body is not None else {})
    return req


@pytest.fixture
def _routes(monkeypatch):
    from kiro_crew.dashboard.handlers import mcp_body_fields as routes

    events: list[tuple[str, bool]] = []

    def _record(*, outcome, caller, detail="", critical=False):
        events.append((outcome, critical))
        return True

    monkeypatch.setattr(routes, "_audit", _record)
    monkeypatch.setattr(
        routes, "is_owner_dashboard_request", lambda req: req.get("user") == "owner-1"
    )
    monkeypatch.setattr(
        routes,
        "_owner_denial_response",
        lambda req, msg, code: routes.web.json_response({"code": code}, status=403),
    )
    return routes, events


_ROW = {"server": "mail", "tool": "send", "field": "html"}


class TestTheOwnerRoutes:
    @pytest.mark.asyncio
    async def test_a_non_owner_is_refused_on_every_verb(self, _routes) -> None:
        routes, events = _routes
        mbf.record_size_refusal("mail", "send", "html")
        for handler, method in (
            (routes.api_mcp_body_fields_get, "GET"),
            (routes.api_mcp_body_fields_add, "POST"),
            (routes.api_mcp_body_fields_remove, "DELETE"),
        ):
            resp = await handler(_request(method=method, user="someone", body=_ROW, query=_ROW))
            assert resp.status == 403
        assert mbf.owner_rows() == []
        assert [e[0] for e in events] == ["denied", "denied", "denied"]

    @pytest.mark.asyncio
    async def test_only_a_refused_field_can_be_allowed(self, _routes) -> None:
        routes, _events = _routes
        resp = await routes.api_mcp_body_fields_add(_request(body=_ROW))
        assert resp.status == 409
        assert mbf.owner_rows() == []

    @pytest.mark.asyncio
    async def test_the_owner_allows_and_removes_a_refused_field(self, _routes) -> None:
        routes, events = _routes
        mbf.record_size_refusal("mail", "send", "html")
        listing = json.loads((await routes.api_mcp_body_fields_get(_request(method="GET"))).text)
        assert listing["refused"][0]["field"] == "html"
        resp = await routes.api_mcp_body_fields_add(_request(body=_ROW))
        assert resp.status == 200
        listing = json.loads(resp.text)
        assert [r["field"] for r in listing["owner"]] == ["html"]
        assert listing["refused"] == []
        assert ("added", True) in events
        resp = await routes.api_mcp_body_fields_remove(_request(method="DELETE", query=_ROW))
        assert resp.status == 200
        assert mbf.owner_rows() == []

    @pytest.mark.asyncio
    async def test_config_names_survive_refusal_listing_and_post_parsing(self, _routes) -> None:
        routes, _events = _routes
        rows = [
            {"server": "team:mail", "tool": "send", "field": "html"},
            {"server": "@org/mail", "tool": "send message", "field": "content"},
        ]
        for row in rows:
            mbf.record_size_refusal(row["server"], row["tool"], row["field"])
        assert [(row["server"], row["tool"], row["field"]) for row in mbf.size_refusals()] == [
            ("@org/mail", "send message", "content"),
            ("team:mail", "send", "html"),
        ]

        for row in rows:
            parsed = await routes._row_from(_request(body=row))
            assert parsed == mbf.BodyField(row["server"], row["tool"], row["field"])
            assert (await routes.api_mcp_body_fields_add(_request(body=row))).status == 200
        assert [(row["server"], row["tool"], row["field"]) for row in mbf.owner_rows()] == [
            ("team:mail", "send", "html"),
            ("@org/mail", "send message", "content"),
        ]

        traversal = {"server": "team..mail", "tool": "send", "field": "html"}
        mbf.record_size_refusal(traversal["server"], traversal["tool"], traversal["field"])
        assert all(row["server"] != traversal["server"] for row in mbf.size_refusals())
        assert isinstance(await routes._row_from(_request(body=traversal)), routes.web.Response)

    @pytest.mark.asyncio
    async def test_an_executable_field_cannot_be_allowed_even_if_remembered(self, _routes) -> None:
        routes, events = _routes
        row = {"server": "mail", "tool": "send", "field": "command"}
        # Planted past record_size_refusal, which would not remember it.
        with mbf._REFUSALS_LOCK:
            mbf._REFUSALS[mbf.BodyField("mail", "send", "command")] = "2026-11-10T00:00:00+00:00"
        resp = await routes.api_mcp_body_fields_add(_request(body=row))
        assert resp.status == 400
        assert mbf.owner_rows() == []
        assert ("added", True) not in events

    @pytest.mark.asyncio
    async def test_a_kirocrew_server_cannot_be_allowed_even_if_remembered(self, _routes) -> None:
        routes, events = _routes
        row = {"server": "kirocrew-cron", "tool": "cron_add", "field": "message"}
        # Planted past record_size_refusal, which would not remember it.
        with mbf._REFUSALS_LOCK:
            mbf._REFUSALS[mbf.BodyField(**row)] = "2026-11-14T00:00:00+00:00"
        resp = await routes.api_mcp_body_fields_add(_request(body=row))
        assert resp.status == 400
        assert mbf.owner_rows() == []
        assert ("added", True) not in events

    @pytest.mark.asyncio
    async def test_an_add_whose_audit_fails_does_not_happen(self, _routes, monkeypatch) -> None:
        routes, _events = _routes
        monkeypatch.setattr(routes, "_audit", lambda **kw: False)
        mbf.record_size_refusal("mail", "send", "html")
        resp = await routes.api_mcp_body_fields_add(_request(body=_ROW))
        assert resp.status == 503
        assert mbf.owner_rows() == []

    @pytest.mark.asyncio
    async def test_a_malformed_row_is_refused(self, _routes) -> None:
        routes, _events = _routes
        resp = await routes.api_mcp_body_fields_add(_request(body={**_ROW, "field": "a.b"}))
        assert resp.status == 400

    def test_no_mcp_tool_writes_the_store(self) -> None:
        from pathlib import Path

        import kiro_crew

        pkg = Path(kiro_crew.__file__).resolve().parent
        writers = {
            f.relative_to(pkg).as_posix()
            for f in pkg.rglob("*.py")
            if "add_owner_row(" in f.read_text(encoding="utf-8")
        }
        assert writers == {
            "dashboard/handlers/mcp_body_fields.py",
            "security/mcp_body_fields.py",
        }, writers
