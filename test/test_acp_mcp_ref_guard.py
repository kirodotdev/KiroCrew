"""The unresolved-``@server``-ref guard (:mod:`kiro_crew.acp.mcp_ref_guard`).

The defect this guards against has shipped on three harnesses: a session comes up
holding ``tools: ["@kirocrew-core", ...]`` while nothing in its effective
``mcpServers`` defines ``kirocrew-core``, so every Crew tool is silently absent
with the harness otherwise working. These tests pin the two backend semantics
(kiro-cli reads the spec itself, everyone else gets only the wire array), the ref
spellings that are NOT server refs, and that the composition path in
``acp/client.py`` actually reaches the detector on both ``session/new`` and
``session/load``.

The resolver itself is provider-neutral and lives in
:mod:`kiro_crew.agent_sdk.mcp_refs`, which is what lets ``kirocrew doctor`` ask the
same question without taking an ACP edge; ``acp/mcp_ref_guard`` is only the log
line. Both are exercised from here, because they are one behaviour.
"""

from __future__ import annotations

import inspect
import json
import logging
import sys
from typing import Any

import pytest
from acp_runtime_helpers import _answering_send_for_answer
from redaction_structured_cases import github_classic

from kiro_crew import agent as agent_mod
from kiro_crew.acp import client as client_mod
from kiro_crew.acp import mcp_ref_guard, session_mcp
from kiro_crew.acp.client import AcpClient
from kiro_crew.acp.harness.codex import CodexHarness
from kiro_crew.acp.mcp_ref_guard import warn_unresolved_server_refs
from kiro_crew.acp.mcp_session_report import (
    NAME_CAP,
    McpSessionReport,
    roster_names,
    sanitize_sink_text,
)
from kiro_crew.acp.types import (
    ACP_BACKEND_CLAUDE,
    ACP_BACKEND_CODEX,
    ACP_BACKEND_KAS,
    ACP_BACKEND_KIRO,
    ACP_BACKENDS_KNOWN,
    ACP_BACKENDS_SPEC_SERVERS_OFF_WIRE,
)
from kiro_crew.agent_sdk import mcp_refs as mcp_refs_mod
from kiro_crew.agent_sdk.mcp_refs import (
    parse_tools_refs,
    unresolved_server_refs,
    wire_server_names,
)
from kiro_crew.providers.mirrors.codex import codex_projection

_CORE = {"command": "/opt/kirocrew", "args": ["mcp-core"]}
_CRON = {"command": "/opt/kirocrew", "args": ["mcp-cron"]}


def _wire(*names: str) -> list[dict[str, Any]]:
    """A ``session/new`` ``mcpServers`` array carrying exactly *names*."""
    return [{"name": n, "command": "/bin/x", "args": [], "env": [], "type": "stdio"} for n in names]


class _PyEqName(str):
    """A ``str`` whose equality runs in Python, so an interpreter-work count sees
    every comparison a membership test makes. Slicing and ``partition`` keep the
    type, so the server name a ref parses to compares the same way."""

    __hash__ = str.__hash__

    def __eq__(self, other: object) -> bool:
        return str.__eq__(self, other)

    def __getitem__(self, key: Any) -> "_PyEqName":
        return _PyEqName(str.__getitem__(self, key))

    def partition(self, sep: str) -> tuple[str, str, str]:
        head, mid, tail = str.partition(self, sep)
        return _PyEqName(head), mid, tail


class TestRefParsing:
    """The one reader of the ``tools`` ref vocabulary, shared with session_mcp."""

    def test_both_ref_forms_name_the_same_server(self):
        # A whole-server ref and a per-tool ref both require the server to exist.
        assert parse_tools_refs(["@srv", "@other/tool"]) == (False, ["srv", "other"])

    def test_a_bare_tool_name_is_not_a_server_ref(self):
        assert parse_tools_refs(["fs_read", "execute_bash", "tool_search"]) == (False, [])

    def test_the_bare_star_is_grant_all_and_names_no_server(self):
        assert parse_tools_refs(["*"]) == (True, [])

    def test_at_star_is_a_server_literally_named_star(self):
        # Matching connections.tool_aliases and kas_permissions: reading `@*` as
        # grant-all here would mount every declared server on a backend where
        # kiro-cli mounted none.
        assert parse_tools_refs(["@*"]) == (False, ["*"])

    @pytest.mark.parametrize("ref", ["@", "@/tool", ""])
    def test_a_ref_naming_no_server_is_skipped(self, ref):
        assert parse_tools_refs([ref]) == (False, [])

    def test_duplicates_collapse_in_first_seen_order(self):
        assert parse_tools_refs(["@b", "@a/x", "@b/y", "@a"]) == (False, ["b", "a"])

    @pytest.mark.parametrize("tools", [None, "@srv", 7, {"@srv": True}])
    def test_a_non_list_tools_does_not_raise(self, tools):
        # The spec is hand-editable JSON, so this is ordinary input, not an error.
        assert parse_tools_refs(tools) == (False, [])

    def test_non_string_entries_are_ignored(self):
        assert parse_tools_refs([None, 3, ["@srv"], "@real"]) == (False, ["real"])

    def test_the_two_array_readers_agree(self):
        """``wire_server_names`` and the report's ``roster_names`` read one array.

        The SDK resolver may not import the ACP layer, so it has its own reader; a
        detector that disagrees with the dashboard panel is worse than none.
        """
        for array in (
            _wire("a", "b"),
            _wire("a", "a"),
            [],
            [{"name": ""}, {"name": "ok"}],
            [None, 3, {}, {"name": "late"}],
            "not an array",
        ):
            assert wire_server_names(array) == list(roster_names(array)), array

    def test_a_large_spec_is_parsed_in_linear_time(self):
        """Both readers must not be quadratic: a session waits on them.

        The spec is size-capped (``hooks.MAX_FILE_BYTES``) but not entry-capped, so a
        linear ``in`` over the result list would cost O(N**2) on session start. The
        names compare through a Python ``__eq__``, so every membership comparison is
        interpreter work the counter sees, and the work must grow linearly in N.
        """
        from denied_commands_security_helpers import _interpreter_work, _linear_work

        def parse(n: int) -> None:
            tools = [_PyEqName(f"@srv{i}") for i in range(n)]
            wire = [{"name": _PyEqName(f"srv{i}")} for i in range(n)]
            grant_all, refs = parse_tools_refs(tools)
            names = wire_server_names(wire)
            assert grant_all is False
            assert len(refs) == n
            assert len(names) == n
            # Plain ``str`` names compare in C, where the count sees nothing, so a
            # parser that drops the type would make this check measure nothing.
            assert all(type(name) is _PyEqName for name in refs), "refs lost _PyEqName"
            assert all(type(name) is _PyEqName for name in names), "names lost _PyEqName"

        work = [_interpreter_work(lambda n=n: parse(n)) for n in (1_000, 2_000, 3_000)]
        assert _linear_work(work), f"parse work at 1k/2k/3k refs: {work} -- not linear"

    def test_dedup_is_set_backed_while_output_stays_ordered(self):
        """The property the timing test measures, stated directly.

        Order is contractual (a stable warning across two sessions on one spec) and
        so is the dedup, so the two structures have to coexist -- and nothing may
        add to one without the other.
        """
        assert parse_tools_refs(["@b", "@a", "@b", "@a", "@c"]) == (False, ["b", "a", "c"])
        assert wire_server_names([{"name": "b"}, {"name": "a"}, {"name": "b"}]) == ["b", "a"]
        source = inspect.getsource(mcp_refs_mod.parse_tools_refs)
        assert "seen: set[str] = set()" in source
        assert "server not in seen" in source

    def test_session_mcp_mounts_through_this_parser(self):
        """The mounting decision and the guard read one vocabulary.

        A guard that read ``@srv`` where the projection read nothing would report a
        ref as unresolved while the server mounted; the reverse would mount a
        server the guard called absent. Both directions are the same defect, so the
        two must not have separate parsers.
        """
        allow = lambda tools: session_mcp._tools_allowlist({"tools": tools})  # noqa: E731
        assert allow(["@srv/tool"]).grants("srv") is True
        assert allow(["*"]).grants("anything") is True
        assert allow(["@*"]).grants("srv") is False
        assert allow(["fs_read"]).grants("srv") is False
        # No spec at all: nothing to apply, everything stands. A spec with no list:
        # an EMPTY allowlist, not "no filter".
        assert session_mcp._tools_allowlist(None).grants("anything") is True
        assert session_mcp._tools_allowlist({}).grants("srv") is False
        assert session_mcp._tools_allowlist({"tools": "@srv"}).grants("srv") is False


class TestResolution:
    def test_a_wire_served_ref_resolves(self):
        spec = {"tools": ["@kirocrew-core"], "mcpServers": {"kirocrew-core": _CORE}}
        assert (
            unresolved_server_refs(spec, _wire("kirocrew-core"), backend=ACP_BACKEND_CLAUDE) == []
        )

    def test_an_empty_array_on_a_mirrored_backend_reports_every_ref(self):
        """The shape that made the guard necessary, held as a pure-function case.

        A backend in ``ACP_BACKENDS_SESSION_MCP_ARRAY`` with an empty array receives
        none of the servers its spec references, with nothing else saying so.
        """
        spec = {
            "tools": ["@kirocrew-core", "@kirocrew-cron", "fs_read"],
            "mcpServers": {"kirocrew-core": _CORE, "kirocrew-cron": _CRON},
        }
        assert unresolved_server_refs(spec, [], backend=ACP_BACKEND_CODEX) == [
            "@kirocrew-core",
            "@kirocrew-cron",
        ]

    def test_kiro_resolves_its_refs_against_the_spec_not_the_wire(self):
        """kiro-cli is handed ``--agent`` and loads the spec itself.

        Crew passes it an EMPTY array by design, so judging its refs against the
        wire would report every ref on the healthiest install there is -- the
        guard's own false-positive failure mode, and the one that would get it
        deleted rather than fixed.
        """
        spec = {"tools": ["@kirocrew-core"], "mcpServers": {"kirocrew-core": _CORE}}
        assert unresolved_server_refs(spec, [], backend=ACP_BACKEND_KIRO) == []
        # ...and the same spec on a backend that reads no agent file does report it.
        assert unresolved_server_refs(spec, [], backend=ACP_BACKEND_CLAUDE) == ["@kirocrew-core"]

    def test_kiro_still_reports_a_ref_the_spec_never_defines(self):
        # The spec being the satisfier does not make every ref satisfied: a typo'd
        # or removed server name names nothing on kiro-cli either.
        spec = {"tools": ["@typo-core"], "mcpServers": {"kirocrew-core": _CORE}}
        assert unresolved_server_refs(spec, [], backend=ACP_BACKEND_KIRO) == ["@typo-core"]

    def test_kas_resolves_its_refs_against_the_spec_not_the_wire(self):
        """KAS mounts the spec's servers as a projected agent definition, off the wire.

        KAS's ``mcpServers`` travel in ``_meta.kiro.customAgents``, so judging by the
        wire alone would report every ref unresolved on a default install.
        """
        spec = {"tools": ["@kirocrew-core"], "mcpServers": {"kirocrew-core": _CORE}}
        assert unresolved_server_refs(spec, [], backend=ACP_BACKEND_KAS) == []
        # A ref the spec never declares is still nothing on KAS.
        typo = {"tools": ["@typo-core"], "mcpServers": {"kirocrew-core": _CORE}}
        assert unresolved_server_refs(typo, [], backend=ACP_BACKEND_KAS) == ["@typo-core"]

    def test_the_off_wire_exemption_is_read_from_membership_not_identity(self):
        """codex mounts exactly the array it is sent, so it is judged by the array.

        The exemption is a membership question and codex is not a member: the same
        spec that resolves on kiro and KAS is reported on codex with an empty wire
        and satisfied once the server is on it. A host that mounts its spec by its
        own channel joins the set; nothing here spells a backend id.
        """
        assert ACP_BACKEND_CODEX not in ACP_BACKENDS_SPEC_SERVERS_OFF_WIRE
        spec = {"tools": ["@kirocrew-core"], "mcpServers": {"kirocrew-core": _CORE}}
        assert unresolved_server_refs(spec, [], backend=ACP_BACKEND_CODEX) == ["@kirocrew-core"]
        assert unresolved_server_refs(spec, _wire("kirocrew-core"), backend=ACP_BACKEND_CODEX) == []
        for member in ACP_BACKENDS_SPEC_SERVERS_OFF_WIRE:
            assert unresolved_server_refs(spec, [], backend=member) == []

    def test_a_broker_stub_satisfies_a_ref(self):
        """A pooled server arrives on the wire under the name it wraps.

        The projection yields the raw entry to its stub (two elements with one name
        would either shadow the broker or start it twice), so the stub is the ONLY
        thing carrying that name -- and it must count.
        """
        spec = {"tools": ["@pooled"], "mcpServers": {"pooled": {"command": "/bin/raw"}}}
        assert unresolved_server_refs(spec, _wire("pooled"), backend=ACP_BACKEND_CLAUDE) == []

    def test_a_spec_server_the_projection_dropped_is_reported(self):
        """Declared, referenced, and still missing from Crew's projection.

        A registry-marked entry, or one with neither ``command`` nor ``url``, is
        dropped by the translation -- so the spec's own ``mcpServers`` proves
        nothing about what Crew's projection delivers on a backend that reads no
        spec.
        """
        spec = {
            "tools": ["@marked", "@ok"],
            "mcpServers": {
                "marked": {"type": "registry", "command": "/bin/placeholder"},
                "ok": {"command": "/bin/ok"},
            },
        }
        assert unresolved_server_refs(spec, _wire("ok"), backend=ACP_BACKEND_CLAUDE) == ["@marked"]

    def test_builtin_namespace_is_never_reported(self):
        """``@builtin`` addresses kiro's built-in tools, not a server.

        kiro's own configuration reference documents it beside ``@server``, so a
        spec written to that reference is correct -- reporting it would put a
        permanent false warning on every such spec.
        """
        spec = {"tools": ["@builtin", "fs_read"], "mcpServers": {}}
        assert unresolved_server_refs(spec, [], backend=ACP_BACKEND_CLAUDE) == []

    def test_a_server_actually_called_builtin_is_still_mountable(self):
        # The exclusion belongs to the guard, not to the parser: session_mcp must
        # still mount a server whose real name is `builtin`.
        assert session_mcp._tools_allowlist({"tools": ["@builtin"]}).grants("builtin") is True

    def test_grant_all_does_not_satisfy_a_ref_naming_nothing(self):
        # `*` grants every DEFINED server; it defines none, so a ref beside it to
        # something undefined still names nothing.
        spec = {"tools": ["*", "@ghost"], "mcpServers": {}}
        assert unresolved_server_refs(spec, [], backend=ACP_BACKEND_CLAUDE) == ["@ghost"]

    def test_a_spec_with_no_refs_is_silent(self):
        assert unresolved_server_refs({"tools": ["fs_read"]}, [], backend=ACP_BACKEND_CODEX) == []

    def test_disabled_tools_never_make_a_ref_unresolved(self):
        # It narrows what a MOUNTED server delivers; the server is still there.
        spec = {
            "tools": ["@srv"],
            "mcpServers": {"srv": {"command": "/bin/srv", "disabledTools": ["dangerous"]}},
        }
        assert unresolved_server_refs(spec, _wire("srv"), backend=ACP_BACKEND_CLAUDE) == []

    @pytest.mark.parametrize("spec", [None, "not a spec", 7, []])
    def test_a_malformed_spec_yields_no_finding(self, spec):
        # This runs on a session-establishment path; raising there would cost the
        # session over a diagnostic.
        assert unresolved_server_refs(spec, [], backend=ACP_BACKEND_CLAUDE) == []

    @pytest.mark.parametrize("wire", [None, "servers", {"name": "x"}, [None, 3, {}]])
    def test_a_malformed_wire_array_yields_a_finding_not_an_exception(self, wire):
        spec = {"tools": ["@srv"], "mcpServers": {"srv": {"command": "/bin/srv"}}}
        assert unresolved_server_refs(spec, wire, backend=ACP_BACKEND_CLAUDE) == ["@srv"]

    def test_the_answer_is_sorted(self):
        spec = {"tools": ["@zeta", "@alpha", "@mid"], "mcpServers": {}}
        assert unresolved_server_refs(spec, [], backend=ACP_BACKEND_CLAUDE) == [
            "@alpha",
            "@mid",
            "@zeta",
        ]


class TestTheWarning:
    def test_one_line_naming_backend_agent_refs_and_gateway(self, caplog):
        spec = {"tools": ["@kirocrew-core"], "mcpServers": {"kirocrew-core": _CORE}}
        with caplog.at_level(logging.WARNING, logger=mcp_ref_guard.__name__):
            found = warn_unresolved_server_refs(
                spec,
                [],
                backend=ACP_BACKEND_CODEX,
                agent="kirocrew",
                gateway_enabled=False,
            )
        assert found == ["@kirocrew-core"]
        records = [
            r
            for r in caplog.records
            if r.name == mcp_ref_guard.__name__ and r.levelno == logging.WARNING
        ]
        assert len(records) == 1
        text = records[0].getMessage()
        assert "codex" in text
        assert "kirocrew" in text
        assert "@kirocrew-core" in text
        assert "mcp_gateway=off" in text

    def test_the_gateway_state_rides_along_because_it_decides_the_remedy(self, caplog):
        spec = {"tools": ["@kirocrew-core"], "mcpServers": {"kirocrew-core": _CORE}}
        with caplog.at_level(logging.WARNING, logger=mcp_ref_guard.__name__):
            warn_unresolved_server_refs(
                spec, [], backend=ACP_BACKEND_CODEX, agent="a", gateway_enabled=True
            )
        assert "mcp_gateway=on" in caplog.records[-1].getMessage()

    @pytest.mark.parametrize("backend", sorted(ACP_BACKENDS_KNOWN), ids=lambda b: b or "kiro")
    def test_the_verdict_claims_only_what_the_wire_proves_on_every_backend(self, backend, caplog):
        """No backend's array is provably the session's whole MCP surface.

        Claude Code, codex-acp and kiro-cli each mount servers of their own beside
        Crew's array, so the line says the harness may serve the ref and never claims
        the tools absent. Pinned as the full line on every backend.
        """
        spec = {"tools": ["@glean", "@kirocrew-core"], "mcpServers": {"other": _CORE}}
        with caplog.at_level(logging.WARNING, logger=mcp_ref_guard.__name__):
            found = warn_unresolved_server_refs(
                spec, [], backend=backend, agent="kirocrew", gateway_enabled=False
            )
        assert found == ["@glean", "@kirocrew-core"]
        text = caplog.records[-1].getMessage()
        assert text == (
            "agent-spec tool refs name no MCP server in Crew's projection for this "
            f"session: backend={backend!r} agent='kirocrew' unresolved=@glean, "
            "@kirocrew-core mcp_gateway=off. Crew's projection delivers none of those "
            "servers; the harness may mount a same-named server from its own "
            "configuration, so a listed ref may still be served and this line cannot "
            "tell which. The harness still works. A backend that reads no agent file "
            "needs a mirror (src/kiro_crew/providers/mirrors/) to project the spec "
            "onto its session/new mcpServers array."
        )
        assert "absent from the session" not in text
        assert "nothing else to say so" not in text
        assert "this session receives" not in text

    def test_a_healthy_spec_logs_nothing(self, caplog):
        spec = {"tools": ["@srv"], "mcpServers": {"srv": {"command": "/bin/srv"}}}
        with caplog.at_level(logging.WARNING, logger=mcp_ref_guard.__name__):
            assert (
                warn_unresolved_server_refs(
                    spec,
                    _wire("srv"),
                    backend=ACP_BACKEND_CLAUDE,
                    agent="a",
                    gateway_enabled=False,
                )
                == []
            )
        assert [
            r
            for r in caplog.records
            if r.name == mcp_ref_guard.__name__ and r.levelno == logging.WARNING
        ] == []

    def test_a_credential_shaped_ref_is_redacted_before_it_is_logged(self, caplog):
        """A ref is untrusted text, and this warning fires in normal operation.

        The ref is whatever follows ``@`` in a ``tools`` entry, authored by an
        operator, a cloned repository's project spec, or an installed app. The log
        ring fans out to the dashboard, so a credential-shaped ref would appear
        there verbatim. Redaction is not optional on a sink like that.
        """
        secret = github_classic(seed=24)
        spec = {"tools": [f"@{secret}"], "mcpServers": {}}
        with caplog.at_level(logging.WARNING, logger=mcp_ref_guard.__name__):
            found = warn_unresolved_server_refs(
                spec, [], backend=ACP_BACKEND_CODEX, agent="kirocrew", gateway_enabled=False
            )
        assert secret not in caplog.text
        # The RETURN value is sanitized too, so the next consumer to log or render
        # it inherits the redaction instead of re-opening the hole.
        assert all(secret not in ref for ref in found)

    def test_a_ref_cannot_forge_a_second_log_line(self, caplog):
        spec = {"tools": ["@srv\nWARNING  everything is fine"], "mcpServers": {}}
        with caplog.at_level(logging.WARNING, logger=mcp_ref_guard.__name__):
            found = warn_unresolved_server_refs(
                spec, [], backend=ACP_BACKEND_CODEX, agent="a", gateway_enabled=False
            )
        assert "\n" not in found[0]
        assert len([r for r in caplog.records if r.name == mcp_ref_guard.__name__]) == 1

    def test_the_agent_name_is_redacted_on_the_same_line(self, caplog):
        """The agent name reaches the same sink and is config-derived too.

        Asserted as REDACTION rather than as control-character stripping, because
        the format spells it ``%r`` -- which already escapes a newline, so a forged
        second line was never the exposure there. Redaction is the half ``%r``
        cannot do: it would print a secret-shaped name in full, just quoted.
        """
        secret = github_classic(seed=24)
        spec = {"tools": ["@ghost"], "mcpServers": {}}
        with caplog.at_level(logging.WARNING, logger=mcp_ref_guard.__name__):
            warn_unresolved_server_refs(
                spec, [], backend=ACP_BACKEND_CODEX, agent=secret, gateway_enabled=False
            )
        records = [r for r in caplog.records if r.name == mcp_ref_guard.__name__]
        assert len(records) == 1
        assert secret not in records[0].getMessage()

    def test_a_ref_is_length_bounded_in_the_line(self, caplog):
        spec = {"tools": ["@" + "x" * 5000], "mcpServers": {}}
        with caplog.at_level(logging.WARNING, logger=mcp_ref_guard.__name__):
            found = warn_unresolved_server_refs(
                spec, [], backend=ACP_BACKEND_CODEX, agent="a", gateway_enabled=False
            )
        assert len(found[0]) <= NAME_CAP

    def test_the_logged_text_is_rebuilt_from_the_modules_own_alphabet(self):
        """The log line must not carry a string DERIVED from the spec.

        ``py/clear-text-logging-sensitive-data`` does not treat the sanitizer as a
        barrier, so ``_log_safe`` returns characters the module owns.
        """
        out = mcp_ref_guard._log_safe("@srv-1.x_Y")
        assert out == "@srv-1.x_Y"
        assert all(ch in mcp_ref_guard._LOG_ALPHABET for ch in out)

    def test_url_punctuation_never_reaches_the_log_line(self, caplog):
        """``:`` is outside the alphabet, so an endpoint cannot ride along.

        Two cuts: ``parse_tools_refs`` keeps only the text before the first ``/``, and
        the alphabet drops the ``:`` a host:port needs.
        """
        spec = {
            "tools": ["@host.example:8080", "@sneaky/../../etc/passwd"],
            "mcpServers": {},
        }
        with caplog.at_level(logging.WARNING, logger=mcp_ref_guard.__name__):
            found = warn_unresolved_server_refs(
                spec, [], backend=ACP_BACKEND_CODEX, agent="a", gateway_enabled=False
            )
        # The parser already cut at the first slash, so no path segment is a ref.
        assert found == ["@host.example:8080", "@sneaky"]
        (record,) = [r for r in caplog.records if r.name == mcp_ref_guard.__name__]
        line = record.getMessage()
        assert "host.example8080" in line  # still identifiable
        assert ":8080" not in line
        assert "passwd" not in line

    def test_the_rebuild_runs_after_the_redactors_not_instead_of_them(self, caplog):
        """Order is the load-bearing part: the alphabet alone would leak a key.

        A GitHub token is letters, digits and ``_``, all inside the alphabet, so a
        rebuild would pass it through verbatim. Redaction is what removes the secret; the rebuild removes
        the punctuation and the dataflow.
        """
        secret = github_classic(seed=24)
        assert mcp_ref_guard._log_safe(secret) == secret  # the alphabet alone: no help
        spec = {"tools": [f"@{secret}"], "mcpServers": {}}
        with caplog.at_level(logging.WARNING, logger=mcp_ref_guard.__name__):
            warn_unresolved_server_refs(
                spec, [], backend=ACP_BACKEND_CODEX, agent="a", gateway_enabled=False
            )
        assert secret not in caplog.records[0].getMessage()

    def test_the_agent_name_is_rebuilt_too_not_only_redacted(self, caplog):
        # It reaches the same sink through the same dataflow, so it needs both
        # halves; redaction alone would leave the punctuation and the taint edge.
        spec = {"tools": ["@ghost"], "mcpServers": {}}
        with caplog.at_level(logging.WARNING, logger=mcp_ref_guard.__name__):
            warn_unresolved_server_refs(
                spec,
                [],
                backend=ACP_BACKEND_CODEX,
                agent="crew:9100/x",
                gateway_enabled=False,
            )
        (record,) = [r for r in caplog.records if r.name == mcp_ref_guard.__name__]
        line = record.getMessage()
        assert "crew9100" in line
        assert ":9100" not in line and "/x" not in line

    def test_the_rebuild_returns_the_alphabets_own_characters(self):
        """The taint-severance property, which no output assertion can reach.

        ``_LOG_ALPHABET[idx]`` and ``ch`` are equal strings, so only the source shape,
        which the taint analyser reads, can tell them apart.
        """
        body = inspect.getsource(mcp_ref_guard._log_safe)
        assert "out.append(_LOG_ALPHABET[idx])" in body
        assert "out.append(ch)" not in body

    def test_an_all_dropped_name_still_prints_something(self):
        # A row reading nothing would look like a bug in the report rather than a
        # name made entirely of characters the log will not carry.
        assert mcp_ref_guard._log_safe("::://") == "?"

    def test_a_logged_token_is_length_bounded(self):
        assert len(mcp_ref_guard._log_safe("x" * 10_000)) == mcp_ref_guard._LOG_TOKEN_MAX

    def test_one_sanitizer_serves_the_log_line_and_the_report(self):
        """The guard shares the report's cleaner rather than repeating its order.

        Two sanitizers with the same job are two that can drift, and the one that
        drifts is the one that stops redacting -- which is the same
        two-readers-of-one-thing failure this whole PR is about, in miniature.
        """
        assert mcp_ref_guard.sanitize_sink_text is sanitize_sink_text
        source = inspect.getsource(mcp_ref_guard)
        assert "redact_credentials" not in source
        assert "isprintable" not in source

    def test_the_line_is_bounded_but_the_count_is_not_lost(self, caplog):
        many = [f"@srv{i:03d}" for i in range(mcp_ref_guard._REPORT_CAP + 5)]
        spec = {"tools": many, "mcpServers": {}}
        with caplog.at_level(logging.WARNING, logger=mcp_ref_guard.__name__):
            found = warn_unresolved_server_refs(
                spec, [], backend=ACP_BACKEND_CODEX, agent="a", gateway_enabled=False
            )
        assert len(found) == len(many)
        assert "(+5 more)" in caplog.records[-1].getMessage()


class TestTheDocumentedReach:
    """The module must claim exactly the reach it has, and the reach is both transports.

    The resolver runs at both ``AcpClient``'s and ``AcpRuntime``'s composition; a
    shared-runtime host that reads no agent file of Crew's needs it most.
    """

    def test_the_module_names_both_transports_as_in_reach(self):
        doc = mcp_refs_mod.__doc__ or ""
        assert "AcpClient" in doc and "AcpRuntime" in doc
        assert "never reaches" not in doc, "the module still disclaims the runtime"

    def test_the_runtime_call_site_is_wired(self):
        from kiro_crew.acp import runtime as runtime_mod

        # runtime.py's owner modules (runtime_*.py) hold code that was its own.
        src = "".join(
            inspect.getsource(sys.modules[name])
            for name in (runtime_mod.__name__, *runtime_mod._RUNTIME_OWNERS)
        )
        assert "warn_unresolved_server_refs(" in src
        assert "agent_spec_snapshot" in src, "the runtime must read the spec the detector reads"


class TestTheReportSlot:
    def test_refs_reach_the_payload(self):
        r = McpSessionReport()
        r.begin_session(_wire("srv"))
        r.record_unresolved_refs(["@ghost"])
        payload = r.payload()
        assert payload is not None
        assert payload["unresolved_refs"] == ["@ghost"]

    def test_a_new_session_attempt_clears_them(self):
        # Same cross-attempt leak `begin_session` closes for every other bucket: a
        # failed session/load's finding must not be published as the replacement
        # session's own.
        r = McpSessionReport()
        r.record_unresolved_refs(["@ghost"])
        r.begin_session(_wire("srv"))
        payload = r.payload()
        assert payload is not None
        assert payload["unresolved_refs"] == []

    def test_a_second_evaluation_replaces_rather_than_appends(self):
        r = McpSessionReport()
        r.record_unresolved_refs(["@a", "@b"])
        r.record_unresolved_refs(["@b"])
        assert r.unresolved_refs == ("@b",)

    def test_refs_are_sanitized_and_deduplicated(self):
        r = McpSessionReport()
        r.record_unresolved_refs(["@a\nb", "@a b", "@x", "@x", 7, None, ""])
        # The newline collapses to a space, so the first two are one ref: a name
        # reaching a log line must not be able to forge a second line. The
        # non-strings are dropped rather than stringified -- a row reading `None`
        # would read as a server the spec asked for.
        assert r.unresolved_refs == ("@a b", "@x")

    @pytest.mark.parametrize("refs", [None, "@srv", 7])
    def test_a_non_list_records_nothing(self, refs):
        r = McpSessionReport()
        r.record_unresolved_refs(refs)
        assert r.unresolved_refs == ()


class TestTheCompositionPath:
    """The guard is reached where the wire array is actually built."""

    @pytest.fixture
    def agents_dir(self, tmp_path, monkeypatch):
        d = tmp_path / "agents"
        d.mkdir()
        monkeypatch.setattr(agent_mod, "KIRO_AGENTS_DIR", d)
        # The global settings file is a second source of per-tool restrictions;
        # these tests supply it (or leave it absent) rather than read the machine's.
        monkeypatch.setattr(agent_mod, "_KIRO_MCP_JSON", tmp_path / "settings-mcp.json")
        monkeypatch.setattr(session_mcp, "ensure_agent_materialized", lambda _a: True)
        monkeypatch.setattr(
            session_mcp,
            "managed_mcp_spec_entry",
            lambda name: {"kirocrew-core": dict(_CORE), "kirocrew-cron": dict(_CRON)}.get(name),
        )
        monkeypatch.setattr(session_mcp, "_mcp_registry_mode", lambda: False)
        return d

    def _spec(self, agents_dir, *, servers: dict, tools: list) -> None:
        (agents_dir / "kirocrew.json").write_text(
            json.dumps({"name": "kirocrew", "mcpServers": servers, "tools": tools}),
            encoding="utf-8",
        )

    def _client(self, tmp_path, agents_dir, backend: str) -> AcpClient:
        """A client whose spawn-path warms have run, as ``_spawn`` does.

        Both are deliberately off-loop in production: the composition site is
        shared with kiro-cli and must stay a synchronous in-memory read
        (harness-parity H13), so a test that skips the warm exercises the
        guard's silent path rather than its finding.
        """
        client = AcpClient(work_dir=tmp_path, agent="kirocrew", acp_backend=backend)
        client._write_settings_seed()
        client._mcp_ref_spec = client._read_mcp_ref_spec()
        return client

    def _compose(self, client: AcpClient) -> list[dict[str, Any]]:
        """The array the client's session/new call site builds, then the guard over it.

        Every backend the CLIENT still composes for. A backend served by the shared
        runtime composes elsewhere -- see :meth:`_codex_wire`, which is the same two
        steps on that path.
        """
        wire = [
            *client._harness_session_mcp_servers(),
        ]
        client._begin_session_report(wire)
        client._guard_unresolved_mcp_refs(wire)
        return wire

    def _codex_wire(self, tmp_path) -> tuple[list[dict[str, Any]], McpSessionReport]:
        """The array Crew sends a codex session, plus the report the guard wrote into.

        The mirror (:func:`codex_projection`) composes the array and
        :meth:`CodexHarness.session_mcp_servers` narrows it by advertised transport.
        The handshake advertises stdio, so any finding is the mirror's withhold.
        """
        projected = codex_projection("kirocrew", work_dir=tmp_path).params["mcpServers"]
        wire = CodexHarness().session_mcp_servers(
            list(projected), agent_capabilities={"mcpCapabilities": {"stdio": True}}
        )
        report = McpSessionReport()
        report.begin_session(wire)
        report.record_unresolved_refs(
            warn_unresolved_server_refs(
                session_mcp.agent_spec_snapshot("kirocrew", work_dir=tmp_path),
                wire,
                backend=ACP_BACKEND_CODEX,
                agent="kirocrew",
                # No shared MCP gateway in this session, so the remedy the line
                # names is the projection rather than stub routing.
                gateway_enabled=False,
            )
        )
        return wire, report

    def test_a_codex_session_records_what_its_mirror_withholds(self, tmp_path, agents_dir, caplog):
        """On a mirrored codex session the finding narrows to the withheld set.

        An identity-bound Crew server would answer ``not_bound`` on codex, so the mirror
        withholds it; the mirror logs why, and this report records that the spec asked.
        """
        self._spec(
            agents_dir,
            servers={"kirocrew-core": dict(_CORE), "kirocrew-guide": dict(_CORE)},
            tools=["@kirocrew-core", "@kirocrew-cron", "@kirocrew-guide"],
        )
        with caplog.at_level(logging.WARNING, logger=mcp_ref_guard.__name__):
            wire, report = self._codex_wire(tmp_path)
        names = {e["name"] for e in wire}
        assert {"kirocrew-core", "kirocrew-cron"} <= names
        assert "kirocrew-guide" not in names
        assert report.unresolved_refs == ("@kirocrew-guide",)
        assert "@kirocrew-guide" in caplog.text

    def test_a_claude_session_whose_mirror_projects_the_server_is_silent(
        self, tmp_path, agents_dir, caplog
    ):
        self._spec(
            agents_dir,
            servers={"kirocrew-core": dict(_CORE)},
            tools=["@kirocrew-core", "@kirocrew-cron"],
        )
        client = self._client(tmp_path, agents_dir, ACP_BACKEND_CLAUDE)
        with caplog.at_level(logging.WARNING, logger=mcp_ref_guard.__name__):
            names = {e["name"] for e in self._compose(client)}
        assert {"kirocrew-core", "kirocrew-cron"} <= names
        assert client.mcp_session_report().unresolved_refs == ()
        assert "name no MCP server" not in caplog.text

    def test_a_kiro_session_is_silent_on_its_empty_array(self, tmp_path, agents_dir, caplog):
        # kiro-cli receives no array by design and loads the spec via --agent, so
        # the guard must read its refs against the spec.
        self._spec(agents_dir, servers={"kirocrew-core": dict(_CORE)}, tools=["@kirocrew-core"])
        client = self._client(tmp_path, agents_dir, ACP_BACKEND_KIRO)
        with caplog.at_level(logging.WARNING, logger=mcp_ref_guard.__name__):
            assert self._compose(client) == []
        assert client.mcp_session_report().unresolved_refs == ()

    def test_the_guard_reads_no_disk_at_the_shared_call_site(
        self, tmp_path, agents_dir, monkeypatch
    ):
        """H13: the composition site is a pure in-memory read for every backend.

        A cold snapshot silences the guard rather than resolving inline, because
        nothing about the session depends on the answer -- unlike the MCP array
        itself, which does and therefore may.
        """
        self._spec(agents_dir, servers={}, tools=["@ghost"])
        client = AcpClient(work_dir=tmp_path, agent="kirocrew", acp_backend=ACP_BACKEND_CODEX)

        def _boom(*_a, **_k):
            raise AssertionError("the guard read the agent spec at the call site")

        monkeypatch.setattr(client_mod, "agent_spec_snapshot", _boom)
        client._begin_session_report([])
        client._guard_unresolved_mcp_refs([])
        assert client.mcp_session_report().unresolved_refs == ()

    def test_a_reset_drops_the_snapshot_so_an_edited_spec_is_reread(self, tmp_path, agents_dir):
        self._spec(agents_dir, servers={}, tools=["@ghost"])
        client = self._client(tmp_path, agents_dir, ACP_BACKEND_CODEX)
        assert client._mcp_ref_spec is not None
        client._reset_state()
        assert client._mcp_ref_spec is None

    def test_the_guard_never_raises_out_of_the_call_site(self, tmp_path, agents_dir, monkeypatch):
        # It runs on a session-establishment path shared with kiro-cli, so a
        # failure here must cost a log line and nothing else.
        self._spec(agents_dir, servers={}, tools=["@ghost"])
        client = self._client(tmp_path, agents_dir, ACP_BACKEND_CODEX)

        reached = []

        def _boom(*_a, **_k):
            reached.append(True)
            raise RuntimeError("guard exploded")

        monkeypatch.setattr(client_mod, "warn_unresolved_server_refs", _boom)
        client._begin_session_report([])
        client._guard_unresolved_mcp_refs([])  # must not raise
        assert reached == [True]

    def test_a_spec_that_cannot_be_read_leaves_no_snapshot(self, tmp_path, agents_dir, monkeypatch):
        client = AcpClient(work_dir=tmp_path, agent="kirocrew", acp_backend=ACP_BACKEND_CODEX)

        def _boom(*_a, **_k):
            raise OSError("spec unreadable")

        monkeypatch.setattr(client_mod, "agent_spec_snapshot", _boom)
        assert client._read_mcp_ref_spec() is None


class TestTheCallSitesAreWired:
    """The guard is reached from the real composition path, not only from a test.

    One drives ``session/new`` for real; the other holds every roster hand-off to the
    pairing, which covers ``session/load`` without standing up a resume.
    """

    @pytest.mark.asyncio
    async def test_session_new_reaches_the_guard(self, tmp_path, monkeypatch):
        client = AcpClient(work_dir=tmp_path, agent="kirocrew", acp_backend=ACP_BACKEND_CODEX)
        # A ref no projection can resolve, so this proves the CALL SITE rather than
        # re-testing the mirror: codex's array re-derives the control plane, so
        # ``@kirocrew-core`` would resolve and leave the guard nothing to report.
        client._mcp_ref_spec = {"tools": ["@ghost"], "mcpServers": {}}

        async def _work_dir():
            return str(tmp_path)

        async def _send(_method, _params):
            return 1

        async def _wait(_rid, **_kw):
            return {"sessionId": "s-1"}

        monkeypatch.setattr(client, "_session_work_dir", _work_dir)
        monkeypatch.setattr(client, "_send_request", _send)
        monkeypatch.setattr(client, "_wait_for_response", _wait)

        resp = await client._new_session_following_substitution()

        assert resp["sessionId"] == "s-1"
        assert client.mcp_session_report().unresolved_refs == ("@ghost",)

    def test_every_roster_handoff_is_paired_with_the_guard(self):
        """Both call sites, held to the pairing by structure.

        ``_begin_session_report`` marks where the wire array is final. The report clear
        must run first, or it would erase the guard's row.
        """
        import sys

        lines = [
            line
            for name in (client_mod.__name__, *client_mod._CLIENT_OWNERS)
            for line in inspect.getsource(sys.modules[name]).splitlines()
        ]
        handoffs = [i for i, ln in enumerate(lines) if "self._begin_session_report(" in ln]
        assert len(handoffs) == 3, "a session-establishment handoff was added or removed"
        for i in handoffs:
            roster = lines[i].split("_begin_session_report(", 1)[1]
            # The next statement, skipping the comments that explain the pairing.
            j = i + 1
            while j < len(lines) and (not lines[j].strip() or lines[j].lstrip().startswith("#")):
                j += 1
            guard = lines[j]
            assert (
                "self._guard_unresolved_mcp_refs(" in guard
            ), f"line {i} hands over a final roster and never reaches the guard: {guard!r}"
            # Same argument, so the guard judges the array that actually went out
            # rather than a stale or differently-composed one.
            assert guard.split("_guard_unresolved_mcp_refs(", 1)[1] == roster


class TestTheRuntimeCallSitesAreWired:
    """The shared-runtime twin of the class above.

    The host's harness narrows the array, so the wire array and the composed roster
    differ, and consumers must read the wire array.
    """

    @pytest.mark.asyncio
    async def test_a_runtime_session_reports_and_guards_the_wire_roster(self, monkeypatch):
        """Three facts, one session: the wire carries the narrowed array; the report
        says the narrowed array was sent (not the pre-filter roster); the guard judges
        refs against the narrowed array, so a ref satisfied only by a dropped element
        is reported. codex's harness drops an ``http`` element its adapter did not
        advertise, which is the narrowing this uses.
        """
        from contextlib import ExitStack
        from unittest.mock import MagicMock, patch

        from kiro_crew.acp.runtime import AcpRuntime
        from kiro_crew.acp.session_handle import AcpSessionHandle

        rt = AcpRuntime(work_dir="/tmp", acp_backend=ACP_BACKEND_CODEX, expect_mcp_reports=False)
        proc = MagicMock()
        proc.stdout = None
        proc.stdin = MagicMock()
        proc.returncode = None
        proc.pid = 4242
        rt._process = proc
        rt._pid = 4242
        rt._initialized = True
        # stdio only -- so the http element below is one the harness drops.
        rt._agent_capabilities = {"mcpCapabilities": {"http": False, "sse": False}}

        # The caller's roster: one element the wire will carry, one it will not.
        kept = {"name": "kept", "type": "stdio", "command": "x", "args": [], "env": []}
        dropped = {
            "name": "dropped",
            "type": "http",
            "url": "http://127.0.0.1:1/mcp",
            "headers": [],
        }
        # A spec whose refs name BOTH: ``@kept`` resolves on the wire, ``@dropped``
        # resolves only against the pre-filter roster -- which is the mistake.
        spec = {"tools": ["@kept", "@dropped"], "mcpServers": {}}

        sent: list[tuple[str, dict[str, Any]]] = []

        async def _send_and_await(method, params, timeout=None):
            sent.append((method, params))
            if method == "session/new":
                return {
                    "sessionId": "sid-1",
                    "modes": {"currentModeId": "agent"},
                    "configOptions": [
                        {"id": "mode", "options": [{"value": "read-only"}, {"value": "agent"}]}
                    ],
                }
            return {}

        async def _send_request(method, params, **_kw):
            return 999

        async def _wait_for_response(_self, req_id, timeout=None):
            return {}

        with ExitStack() as stack:
            stack.enter_context(patch.object(rt, "_send_and_await", _send_and_await))
            stack.enter_context(patch.object(rt, "send_request", _send_request))
            stack.enter_context(
                patch.object(rt, "send_request_for_answer", _answering_send_for_answer())
            )
            stack.enter_context(
                patch.object(AcpSessionHandle, "_wait_for_response", _wait_for_response)
            )
            # codex is a mirrored host, so its array and the guard's snapshot arrive
            # together from the mirror hop; stand that hop in with the roster above.
            from kiro_crew.acp.runtime import _MirroredSessionMcp

            async def _mirrored(*_a, **_k):
                return _MirroredSessionMcp(
                    servers=[kept, dropped],
                    denied_tools=frozenset(),
                    stub_token="",
                    derived_spec_snapshot=None,
                    ref_spec=spec,
                )

            stack.enter_context(patch.object(rt, "_mirrored_session_mcp", _mirrored))
            handle = await rt.create_session(cwd="/w", agent="kirocrew")

        wire = [p for m, p in sent if m == "session/new"][0]["mcpServers"]
        assert [e["name"] for e in wire] == ["kept"], "the harness did not narrow the array"

        report = handle.mcp_session_report()
        # The report describes what was SENT: the narrowed array, not the roster.
        assert report.configured == ("kept",), report.configured
        # The guard judged against the narrowed array: ``@dropped`` names a server the
        # wire never carried, and is reported as such.
        assert report.unresolved_refs == ("@dropped",), report.unresolved_refs

    def test_every_runtime_roster_handoff_is_paired_with_the_guard(self):
        """Both runtime call sites (session/new, session/load), held by structure.

        ``_open_mcp_report(`` marks where the wire array is final: it begins the
        session's report with that roster, together with the session's queue. The
        guard that follows in the same function must take the SAME roster, so a new
        establishment path that hands over a roster and forgets the guard -- or
        guards a different list than it reported -- is the omission this pins.
        """
        from kiro_crew.acp import runtime as runtime_mod

        # runtime.py's owner modules (runtime_*.py) hold code that was its own.
        lines = "".join(
            inspect.getsource(sys.modules[name])
            for name in (runtime_mod.__name__, *runtime_mod._RUNTIME_OWNERS)
        ).splitlines()
        # One reset, inside the helper both paths call: a second one elsewhere
        # would wipe what frames already reported.
        assert sum(".begin_session(" in ln for ln in lines) == 1
        handoffs = [i for i, ln in enumerate(lines) if "self._open_mcp_report(" in ln]
        assert len(handoffs) == 2, "a runtime session-establishment path was added or removed"
        for i in handoffs:
            roster = lines[i].split("_open_mcp_report(", 1)[1].rstrip(")").split(",")[1]
            # The guard of the same function: the first one before the next ``def``.
            j = i + 1
            while j < len(lines) and not (
                "self._guard_unresolved_mcp_refs(" in lines[j]
                or lines[j].startswith(("def ", "async def "))
            ):
                j += 1
            guard = lines[j] if j < len(lines) else ""
            assert (
                "self._guard_unresolved_mcp_refs(" in guard
            ), f"line {i} hands over a final roster and never reaches the guard: {guard!r}"
            # The guard's FOURTH argument (``wire_servers``) is the roster; it must be
            # the one reported. The mcp.json names the spec mounts follow it.
            args = guard.split("_guard_unresolved_mcp_refs(", 1)[1].rstrip(")").split(",")
            assert (
                args[3].strip() == roster.strip()
            ), f"line {i}: report and guard read different rosters: {roster!r} vs {guard!r}"

    def test_the_runtime_guard_never_raises_out_of_the_call_site(self, monkeypatch):
        """A diagnostic that can fail a session is a worse defect than the one it
        detects: a detector that explodes must resolve to silence."""
        from unittest.mock import MagicMock

        from kiro_crew.acp import runtime as runtime_mod
        from kiro_crew.acp.runtime import AcpRuntime

        def _boom(*_a, **_k):
            raise RuntimeError("detector exploded")

        monkeypatch.setattr(runtime_mod, "warn_unresolved_server_refs", _boom)
        rt = AcpRuntime(work_dir="/tmp", acp_backend=ACP_BACKEND_CODEX, expect_mcp_reports=False)
        handle = MagicMock()
        spec = {"tools": ["@x"]}
        wire: list[dict] = [{"name": "kirocrew-core"}]
        assert rt._guard_unresolved_mcp_refs(handle, spec, "kirocrew", wire) is None
        # Silence, and the session's inputs are left exactly as they were.
        assert handle.mcp_session_report.return_value.record_unresolved_refs.call_count == 0
        assert spec == {"tools": ["@x"]}
        assert wire == [{"name": "kirocrew-core"}]

    def test_the_runtime_guard_is_synchronous_and_reads_no_disk(self):
        """H13: the guard adds no suspension point to any host's session start.

        The spec rides the off-loop hop each branch already makes; the only
        ``agent_spec_snapshot`` read is in ``_ref_spec_snapshot``, called from those hops.
        """
        from kiro_crew.acp import runtime as runtime_mod
        from kiro_crew.acp.runtime import (
            AcpRuntime,
            _pooled_session_servers_and_ref_spec,
            _ref_spec_snapshot,
        )

        assert not inspect.iscoroutinefunction(AcpRuntime._guard_unresolved_mcp_refs)
        guard_src = inspect.getsource(AcpRuntime._guard_unresolved_mcp_refs)
        assert "await" not in guard_src
        assert "agent_spec_snapshot" not in guard_src
        # ONE read in the module, inside the fail-soft wrapper. runtime.py's owner modules
        # (runtime_*.py) hold code that was its own.
        module_src = "".join(
            inspect.getsource(sys.modules[name])
            for name in (runtime_mod.__name__, *runtime_mod._RUNTIME_OWNERS)
        )
        reads = module_src.count("agent_spec_snapshot(")
        assert reads == 1, f"expected one wrapped read of the spec, found {reads} call(s)"
        assert "agent_spec_snapshot(" in inspect.getsource(_ref_spec_snapshot)
        # The two hops that carry the read, and nothing else in the module.
        wrapper_calls = module_src.count("_ref_spec_snapshot(")
        assert wrapper_calls == 3, f"expected the def and two hop-body calls, found {wrapper_calls}"
        assert "_ref_spec_snapshot(" in inspect.getsource(_pooled_session_servers_and_ref_spec)
        assert "_ref_spec_snapshot(" in inspect.getsource(AcpRuntime._mirrored_session_mcp)
        # And no standalone hop for it anywhere.
        assert "to_thread(agent_spec_snapshot" not in module_src
        assert "to_thread(_ref_spec_snapshot" not in module_src

    def test_the_snapshot_read_cannot_fail_the_session(self, monkeypatch):
        """A refused or unreadable spec is ``None`` to the guard, never an exception.

        ``agent_spec_snapshot`` raises for an unrepairable stale mirror; a diagnostic must
        not fail a ``session/new`` that would succeed, so the pooled hop still returns its
        array, as ``AcpClient._read_mcp_ref_spec`` does.
        """
        from kiro_crew.acp import runtime as runtime_mod
        from kiro_crew.acp.runtime import _pooled_session_servers_and_ref_spec, _ref_spec_snapshot
        from kiro_crew.agent_sdk.backends import overlay_project_scope

        def _stale(agent, *, work_dir=None):
            raise RuntimeError("derived spec is stale and could not be repaired")

        monkeypatch.setattr(runtime_mod, "agent_spec_snapshot", _stale)
        assert _ref_spec_snapshot("kirocrew-worker", "/tmp") is None

        seen: dict[str, object] = {}

        def _pooled(overlay, agent, **scope):
            seen.update(scope)
            return ["s"]

        monkeypatch.setattr(runtime_mod, "pooled_session_servers", _pooled)
        servers, spec, mcp_json, _dropped = _pooled_session_servers_and_ref_spec(
            None, "kirocrew-worker", "kiro", "/tmp"
        )
        assert servers == ["s"]
        assert spec is None
        assert mcp_json == ()
        # The overlay lookup was scoped by the ONE decider, at this call: kiro-cli
        # resolves ``--agent`` from the checkout itself, so its scope names it.
        assert seen == overlay_project_scope("kiro", "/tmp")
        assert seen["work_dir"] == "/tmp"


class TestTheSpawnHopCarriesTheSnapshot:
    """The warm rides in the hop ``_spawn`` already had, and adds no await.

    A separate ``await asyncio.to_thread`` would add a suspension point for a
    diagnostic (harness-parity H13), so the snapshot rides the ``mkdir`` hop.
    """

    def test_the_hop_creates_the_dir_and_warms_the_snapshot(self, tmp_path, monkeypatch):
        work = tmp_path / "nested" / "work"
        client = AcpClient(work_dir=work, agent="kirocrew", acp_backend=ACP_BACKEND_CODEX)
        monkeypatch.setattr(
            client_mod, "agent_spec_snapshot", lambda _a, **_k: {"tools": ["@ghost"]}
        )
        client._mcp_ref_spec = None

        client._prepare_spawn_workspace()

        assert work.is_dir()
        assert client._mcp_ref_spec == {"tools": ["@ghost"]}

    def test_the_mkdir_still_raises_and_the_snapshot_never_does(self, tmp_path, monkeypatch):
        """Two halves, two failure contracts, and the order is what separates them.

        The spawn genuinely cannot proceed without the work dir, so that half must
        still raise. The diagnostic must never cost a session, so its half is
        swallowed -- and it runs SECOND, so a failed mkdir skips it rather than
        reporting on a session that has no workspace.
        """
        blocker = tmp_path / "blocked"
        blocker.write_text("not a directory", encoding="utf-8")
        client = AcpClient(
            work_dir=blocker / "work", agent="kirocrew", acp_backend=ACP_BACKEND_CODEX
        )
        with pytest.raises(OSError):
            client._prepare_spawn_workspace()
        assert client._mcp_ref_spec is None

        # The other direction: a spec that cannot be read leaves the dir made.
        def _boom(*_a, **_k):
            raise OSError("spec unreadable")

        ok = AcpClient(work_dir=tmp_path / "ok", agent="kirocrew", acp_backend=ACP_BACKEND_CODEX)
        monkeypatch.setattr(client_mod, "agent_spec_snapshot", _boom)
        ok._prepare_spawn_workspace()
        assert (tmp_path / "ok").is_dir()
        assert ok._mcp_ref_spec is None

    def test_the_detector_adds_no_await_to_the_construction_path(self, tmp_path):
        """The snapshot is never awaited on its own -- only inside the mkdir hop.

        Pinned as no separate hop, not a total await count, so an unrelated await in
        ``_spawn`` cannot fail it. Every function handed to a worker thread is recorded.
        """
        import asyncio
        import functools
        from unittest.mock import patch

        import acp_launch_capture as capture_mod

        from kiro_crew.acp_backends import ACP_BACKEND_KIRO

        hops: list[str] = []
        real_to_thread = asyncio.to_thread

        def _name(fn) -> str:
            while isinstance(fn, functools.partial):
                fn = fn.func
            if hasattr(fn, "_extract_mock_name"):
                return fn._extract_mock_name()
            return getattr(fn, "__name__", repr(fn))

        async def _recording_to_thread(fn, /, *args, **kwargs):
            hops.append(_name(fn))
            return await real_to_thread(fn, *args, **kwargs)

        capture_mod.capture(
            ACP_BACKEND_KIRO,
            tmp_path,
            extra_patches=(patch("asyncio.to_thread", _recording_to_thread),),
        )
        assert hops.count("_prepare_spawn_workspace") == 1, hops
        assert not [hop for hop in hops if "mcp_ref" in hop], hops

        # ...and the fold itself is not split back apart: one hop, both halves.
        hop = inspect.getsource(AcpClient._prepare_spawn_workspace)
        assert "ensure_directory(self._work_dir)" in hop
        assert "self._mcp_ref_spec = self._read_mcp_ref_spec()" in hop


class TestGateWithheldServers:
    """A managed server a closed ``spec_gate`` withholds is not a finding."""

    _SPEC = {"tools": ["@kirocrew-computer", "@glean"], "mcpServers": {}}

    def _gate(self, monkeypatch, closed):
        is_open = "kirocrew-computer" not in closed
        self._set_gate(monkeypatch, lambda: is_open)

    @staticmethod
    def _set_gate(monkeypatch, gate):
        entry = dict(agent_mod._MANAGED_MCP_SERVERS["kirocrew-computer"], spec_gate=gate)
        monkeypatch.setitem(agent_mod._MANAGED_MCP_SERVERS, "kirocrew-computer", entry)

    def test_a_gate_withheld_ref_is_not_reported(self, monkeypatch, caplog):
        self._gate(monkeypatch, {"kirocrew-computer"})
        with caplog.at_level(logging.WARNING, logger=mcp_ref_guard.__name__):
            found = warn_unresolved_server_refs(
                self._SPEC, [], backend=ACP_BACKEND_CODEX, agent="a", gateway_enabled=False
            )
        assert found == ["@glean"]
        assert "kirocrew-computer" not in caplog.records[-1].getMessage()

    def test_only_withheld_refs_means_no_warning_at_all(self, monkeypatch, caplog):
        self._gate(monkeypatch, {"kirocrew-computer"})
        spec = {"tools": ["@kirocrew-computer"], "mcpServers": {}}
        with caplog.at_level(logging.WARNING, logger=mcp_ref_guard.__name__):
            found = warn_unresolved_server_refs(
                spec, [], backend=ACP_BACKEND_CODEX, agent="a", gateway_enabled=False
            )
        assert found == []
        assert not [
            r
            for r in caplog.records
            if r.name == mcp_ref_guard.__name__ and r.levelno == logging.WARNING
        ]

    def test_an_open_gate_ref_is_still_reported(self, monkeypatch):
        self._gate(monkeypatch, set())
        found = warn_unresolved_server_refs(
            self._SPEC, [], backend=ACP_BACKEND_CODEX, agent="a", gateway_enabled=False
        )
        assert found == ["@glean", "@kirocrew-computer"]

    def test_a_raising_gate_keeps_its_ref_reported(self, monkeypatch):
        # Emission withholds the server; the diagnostic still names it, as doctor does.
        from kiro_crew.agent_materialization import managed_mcp

        def boom():
            raise RuntimeError("unreadable keystone")

        self._set_gate(monkeypatch, boom)
        assert "kirocrew-computer" in managed_mcp._gated_off_servers()
        found = warn_unresolved_server_refs(
            self._SPEC, [], backend=ACP_BACKEND_CODEX, agent="a", gateway_enabled=False
        )
        assert found == ["@glean", "@kirocrew-computer"]

    def test_an_unreadable_registry_drops_nothing(self, monkeypatch):
        class Broken(dict):
            def __iter__(self):
                raise RuntimeError("registry unreadable")

        monkeypatch.setattr(agent_mod, "_MANAGED_MCP_SERVERS", Broken())
        assert mcp_ref_guard.drop_gate_withheld(["@kirocrew-computer"]) == ["@kirocrew-computer"]

    def test_doctor_and_the_report_share_one_predicate(self, monkeypatch):
        from kiro_crew import cli_doctor

        calls = []

        def spy(name):
            calls.append(name)
            return True

        monkeypatch.setattr(agent_mod, "_spec_gate_answers_closed", spy)
        assert cli_doctor._spec_gate_closed("kirocrew-computer") is True
        assert mcp_ref_guard.drop_gate_withheld(["@kirocrew-computer"]) == []
        assert calls[0] == "kirocrew-computer" and "kirocrew-computer" in calls[1:]

    def test_doctors_static_rows_apply_the_same_filter(self):
        from kiro_crew.agent_sdk.drivers import acp as acp_driver

        src = inspect.getsource(acp_driver.agent_spec_mcp_refs)
        assert "drop_gate_withheld(" in src and "drop_opted_out(" in src
        assert src.index("drop_gate_withheld(") < src.index("unresolved_server_refs(")


class TestServersTheSpecExcludesWhole:
    """A ref to a server the spec itself withholds whole names what it asked for."""

    _SPEC = {"tools": ["@kirocrew-core", "@glean"], "excludedTools": ["@kirocrew-core"]}

    @pytest.mark.parametrize(
        "backend", [ACP_BACKEND_CLAUDE, ACP_BACKEND_CODEX, ACP_BACKEND_KIRO, ACP_BACKEND_KAS]
    )
    def test_it_is_not_reported_on_any_backend(self, backend):
        found = warn_unresolved_server_refs(
            self._SPEC, [], backend=backend, agent="a", gateway_enabled=False
        )
        assert found == ["@glean"]

    def test_a_per_tool_exclusion_keeps_its_ref_reported(self):
        spec = {"tools": ["@kirocrew-core"], "excludedTools": ["@kirocrew-core/spawn_run"]}
        found = warn_unresolved_server_refs(
            spec, [], backend=ACP_BACKEND_CODEX, agent="a", gateway_enabled=False
        )
        assert found == ["@kirocrew-core"]


class TestServersTheSpecMountsFromMcpJson:
    """A ref to a server the spec's ``includeMcpJson`` mounts names something.

    kiro-cli loads the user's ``mcp.json`` servers into an agent that opts in, so a
    ``tools`` ref to one of them is served. Reported as "declared by the agent spec
    but not configured", it reached a sub-agent's first prompt as "MCP servers are
    NOT available", which the model believes.
    """

    _SPEC = {"tools": ["@local-chorus-mcp"], "includeMcpJson": True, "mcpServers": {}}

    def _global(self, tmp_path, monkeypatch) -> None:
        home = tmp_path / "kiro-home"
        (home / "settings").mkdir(parents=True)
        (home / "settings" / "mcp.json").write_text(
            json.dumps({"mcpServers": {"local-chorus-mcp": {"command": "chorus"}}}),
            encoding="utf-8",
        )
        monkeypatch.setattr(agent_mod, "_KIRO_MCP_JSON", home / "settings" / "mcp.json")

    @pytest.mark.parametrize("backend", sorted(ACP_BACKENDS_SPEC_SERVERS_OFF_WIRE))
    def test_a_named_mcp_json_server_satisfies_the_ref_off_the_wire(self, backend):
        names = frozenset({"local-chorus-mcp"})

        assert unresolved_server_refs(self._SPEC, [], backend=backend, mcp_json=names) == []
        assert unresolved_server_refs(self._SPEC, [], backend=backend) == ["@local-chorus-mcp"]

    def test_a_host_reached_only_by_the_array_is_judged_on_the_array(self):
        """The names never stand in for the wire where the wire is the only channel."""
        names = frozenset({"local-chorus-mcp"})

        assert unresolved_server_refs(
            self._SPEC, [], backend=ACP_BACKEND_CODEX, mcp_json=names
        ) == ["@local-chorus-mcp"]

    def test_the_client_hop_reads_the_names_and_the_guard_finds_nothing(
        self, tmp_path, monkeypatch
    ):
        self._global(tmp_path, monkeypatch)
        monkeypatch.setattr(client_mod, "agent_spec_snapshot", lambda _a, **_k: dict(self._SPEC))
        client = AcpClient(work_dir=tmp_path / "w", agent="kirocrew", acp_backend=ACP_BACKEND_KIRO)

        client._prepare_spawn_workspace()
        client._mcp_report.begin_session([])
        client._guard_unresolved_mcp_refs([])

        assert client._mcp_report.unresolved_refs == ()
        assert "not configured" not in client._mcp_report.problem_summary()

    def test_with_the_opt_in_off_the_ref_is_still_reported(self, tmp_path, monkeypatch):
        self._global(tmp_path, monkeypatch)
        spec = {**self._SPEC, "includeMcpJson": False}
        monkeypatch.setattr(client_mod, "agent_spec_snapshot", lambda _a, **_k: dict(spec))
        client = AcpClient(work_dir=tmp_path / "w", agent="kirocrew", acp_backend=ACP_BACKEND_KIRO)

        client._prepare_spawn_workspace()
        client._mcp_report.begin_session([])
        client._guard_unresolved_mcp_refs([])

        assert client._mcp_report.unresolved_refs == ("@local-chorus-mcp",)

    def test_the_runtime_hop_reads_the_names_and_the_guard_finds_nothing(
        self, tmp_path, monkeypatch
    ):
        from unittest.mock import MagicMock

        from kiro_crew.acp import runtime as runtime_mod
        from kiro_crew.acp.runtime import AcpRuntime

        self._global(tmp_path, monkeypatch)
        monkeypatch.setattr(runtime_mod, "agent_spec_snapshot", lambda _a, **_k: dict(self._SPEC))
        monkeypatch.setattr(runtime_mod, "pooled_session_servers", lambda *_a, **_k: [])
        servers, spec, mcp_json, _dropped = runtime_mod._pooled_session_servers_and_ref_spec(
            None, "kirocrew", ACP_BACKEND_KIRO, tmp_path / "w"
        )
        rt = AcpRuntime(work_dir="/tmp", acp_backend=ACP_BACKEND_KIRO, expect_mcp_reports=False)
        handle = MagicMock()

        rt._guard_unresolved_mcp_refs(handle, spec, "kirocrew", servers, mcp_json)

        assert mcp_json == ("local-chorus-mcp",)
        assert handle.mcp_session_report.return_value.record_unresolved_refs.call_count == 0
