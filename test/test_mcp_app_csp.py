"""The origins an MCP App declares, as ``check_app_csp`` keeps or drops them.

The frame's whole policy is built from what this keeps, so the cases here are the
boundary: what a server can make the dashboard's frame reach.
"""

from __future__ import annotations

import pytest

from kiro_crew.mcp_app_csp import (
    MAX_FIELD_CHARS,
    MAX_SOURCES,
    REASON_LOCAL_ADDRESS,
    REASON_NOT_A_STRING,
    REASON_NOT_AN_ORIGIN,
    REASON_TOO_BROAD,
    REASON_TOO_LONG,
    REASON_TOO_MANY,
    AppCsp,
    app_document_policy,
    check_app_csp,
    check_source,
)
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS


@pytest.mark.parametrize(
    "source",
    [
        "https://api.example.com",
        "https://API.Example.com",
        "https://api.example.com:8443",
        "https://*.example.com",
        "https://*.cloudfront.net",
        "https://d7u88p52ruaoh.cloudfront.net",
        "https://198.51.100.7:9000",
    ],
)
def test_an_https_origin_is_kept_in_every_field(source: str) -> None:
    for field in ("connectDomains", "resourceDomains", "frameDomains", "baseUriDomains"):
        assert check_source(field, source) is None, (field, source)


def test_a_websocket_origin_is_kept_for_connections_only() -> None:
    assert check_source("connectDomains", "wss://stream.example.com") is None
    for field in ("resourceDomains", "frameDomains", "baseUriDomains"):
        assert check_source(field, "wss://stream.example.com") == REASON_NOT_AN_ORIGIN


@pytest.mark.parametrize(
    "source",
    [
        "*",
        "https://*",
        "https://*.com",
        "https://*.net",
        "https://*.co.uk",
        "https://*.com.au",
        "https://*.0.0.1",
        "wss://*.io",
    ],
)
def test_a_wildcard_over_a_public_suffix_is_dropped(source: str) -> None:
    reason = check_source("connectDomains", source)
    assert reason in (REASON_TOO_BROAD, REASON_NOT_AN_ORIGIN), source
    if source not in ("*", "https://*"):
        assert reason == REASON_TOO_BROAD, source


@pytest.mark.parametrize(
    "source",
    [
        "http://plain.example",
        "ws://plain.example",
        "'self'",
        "data:",
        "https:",
        "https://ok.example/path",
        "https://ok.example; script-src *",
        "https://a.example https://b.example",
        "https://ok.example,https://b.example",
        "https://a.example\n",
        "https://\u017f.example",
        "https://*.*.example.com",
        "https://a.*.example.com",
        "https://-bad.example",
        "https://user@ok.example",
        "https://08.0.0.1",
        "https://256.0.0.1",
        "https://4294967296",
    ],
)
def test_anything_but_an_origin_is_dropped(source: str) -> None:
    assert check_source("connectDomains", source) == REASON_NOT_AN_ORIGIN


def test_a_non_string_or_overlong_entry_is_dropped() -> None:
    assert check_source("connectDomains", 42) == REASON_NOT_A_STRING
    assert check_source("connectDomains", None) == REASON_NOT_A_STRING
    assert check_source("connectDomains", "https://" + "a" * 300 + ".example") == REASON_TOO_LONG


def test_check_app_csp_keeps_valid_entries_and_records_the_rest() -> None:
    csp = check_app_csp(
        {
            "connectDomains": [
                "https://api.example.com",
                " https://api.example.com ",
                "http://x.example",
            ],
            "resourceDomains": ["https://*.cloudfront.net", "https://*.com", 7],
            "frameDomains": "https://player.example.com",
            "baseUriDomains": [],
            "somethingElse": ["https://ignored.example"],
        }
    )
    assert csp.connect == ("https://api.example.com",)
    assert csp.resource == ("https://*.cloudfront.net",)
    assert csp.frame == () and csp.base_uri == ()
    assert csp.rejected == (
        ("connectDomains", "http://x.example", REASON_NOT_AN_ORIGIN),
        ("resourceDomains", "https://*.com", REASON_TOO_BROAD),
        ("resourceDomains", "int", REASON_NOT_A_STRING),
        ("frameDomains", "https://player.example.com", REASON_NOT_AN_ORIGIN),
    )
    assert csp.as_payload() == {
        "connectDomains": ["https://api.example.com"],
        "resourceDomains": ["https://*.cloudfront.net"],
        "frameDomains": [],
        "baseUriDomains": [],
    }


@pytest.mark.parametrize("raw", [None, "", [], "https://a.example", 3])
def test_a_csp_that_is_not_an_object_declares_nothing(raw: object) -> None:
    assert check_app_csp(raw) == AppCsp()


def test_entries_past_the_cap_are_recorded_as_too_many() -> None:
    sources = [f"https://h{i}.example" for i in range(MAX_SOURCES + 2)]
    csp = check_app_csp({"connectDomains": sources})
    assert len(csp.connect) == MAX_SOURCES
    assert [r[2] for r in csp.rejected] == [REASON_TOO_MANY, REASON_TOO_MANY]


def test_the_policy_admits_each_list_in_its_own_directives_only() -> None:
    policy = app_document_policy(
        AppCsp(
            connect=("https://api.example.com",),
            resource=("https://cdn.example.com",),
            frame=("https://player.example.com",),
            base_uri=("https://base.example.com",),
        )
    )
    directives = {d.split(" ")[0]: d for d in policy.split("; ")}
    assert directives["connect-src"] == "connect-src https://api.example.com"
    for name in ("script-src", "style-src", "img-src", "font-src", "media-src"):
        assert directives[name].endswith(" https://cdn.example.com"), name
        assert "api.example.com" not in directives[name]
    assert directives["frame-src"] == "frame-src https://player.example.com"
    assert directives["base-uri"] == "base-uri 'self' https://base.example.com"
    assert directives["default-src"] == "default-src 'none'"
    assert directives["object-src"] == "object-src 'none'"
    assert directives["form-action"] == "form-action 'none'"


def test_a_field_keeps_sources_only_up_to_its_character_budget() -> None:
    sources = [f"https://{i:02d}-" + "a" * 90 + ".example" for i in range(20)]
    csp = check_app_csp({"resourceDomains": sources})
    assert len(" ".join(csp.resource)) <= MAX_FIELD_CHARS
    assert len(csp.resource) < len(sources)
    assert {r[2] for r in csp.rejected} == {REASON_TOO_MANY}


def test_the_largest_policy_fits_the_relays_header_limit() -> None:
    # A remote crew's pane reaches the hub through an aiohttp client whose
    # per-header limit is 8,190 bytes (max_field_size); resourceDomains repeats
    # in five directives, so the budget is what keeps the header under it.
    def full(tag: str, label: int) -> list[str]:
        return [f"https://{tag}{i:02d}" + "a" * label + ".io" for i in range(32)]

    for label in (19, 60, 280):  # many short sources, some mid-length, a few long ones
        _assert_fits(full, label)


def _assert_fits(full, label: int) -> None:

    csp = check_app_csp(
        {
            "connectDomains": full("c", label),
            "resourceDomains": full("r", label),
            "frameDomains": full("f", label),
            "baseUriDomains": full("b", label),
        }
    )
    header = "sandbox allow-scripts allow-forms; " + app_document_policy(csp)
    header += "; frame-ancestors 'self' https://" + "h" * 240 + ".example"
    assert len(header.encode()) < 8190, len(header)


def test_a_dropped_entry_is_redacted() -> None:
    from kiro_crew.testing.synthetic_credentials import github_classic

    secret = github_classic()
    csp = check_app_csp({"connectDomains": [f"https://api.example.com/x?token={secret}"]})
    [(_field, shown, reason)] = csp.rejected
    assert reason == REASON_NOT_AN_ORIGIN and secret not in shown


@pytest.mark.parametrize(
    "source",
    [
        "https://localhost",
        "https://localhost:5476",
        "https://LOCALHOST",
        "https://app.localhost",
        "https://*.localhost",
        "wss://localhost:5476",
        "https://127.0.0.1",
        "https://127.1.2.3:8443",
        "https://10.0.0.1",
        "https://172.16.0.1",
        "https://172.31.255.255",
        "https://192.168.1.1",
        "https://169.254.169.254",
        "https://0.0.0.0",
        "https://127.1",
        "https://0x7f.0.0.1",
        "https://2130706433",
        "https://0177.0.0.1",
        "https://0x",
    ],
)
def test_a_local_address_is_dropped(source: str) -> None:
    # The dashboard listens on loopback, so a declared app must reach neither it
    # nor any other local or private-network service. A browser reads a short or
    # hex IPv4 form (127.1, 0x7f.0.0.1, 2130706433) as the same address.
    assert check_source("connectDomains", source) == REASON_LOCAL_ADDRESS, source


@pytest.mark.parametrize(
    "source",
    [
        "https://8.8.8.8",
        "https://172.32.0.1",
        "https://203.0.113.9",
        "https://example.localhost.com",
    ],
)
def test_a_public_address_or_a_lookalike_name_is_kept(source: str) -> None:
    assert check_source("connectDomains", source) is None, source


def test_a_dropped_local_address_is_recorded_with_its_reason() -> None:
    csp = check_app_csp({"connectDomains": ["https://127.0.0.1:5476", "https://api.example.com"]})
    assert csp.connect == ("https://api.example.com",)
    assert csp.rejected == (("connectDomains", "https://127.0.0.1:5476", REASON_LOCAL_ADDRESS),)


@pytest.mark.parametrize(
    "source",
    ["https://*.k12.ca.us", "https://*.ca.us", "https://*.kawasaki.jp", "https://*.org.uk"],
)
def test_a_wildcard_over_a_multi_label_public_suffix_is_dropped(source: str) -> None:
    # The ICANN section of the Public Suffix List decides, not a label count:
    # *.k12.ca.us names every school district under that registry.
    assert check_source("resourceDomains", source) == REASON_TOO_BROAD, source


@pytest.mark.parametrize(
    "source", ["https://*.cloudfront.net", "https://*.city.kawasaki.jp", "https://*.example.co.uk"]
)
def test_a_wildcard_over_a_registrable_name_is_kept(source: str) -> None:
    # A private-section suffix (a hosting provider's domain) is one owner's names.
    assert check_source("resourceDomains", source) is None, source


def test_a_dropped_entry_goes_through_the_active_redaction_policy(monkeypatch) -> None:
    # A companion edition's redactor masks what the base one does not; the
    # stored and shown text must take the active policy, not the baseline.
    from kiro_crew.platform import context

    monkeypatch.setattr(context, "redact_via_context", lambda t: t.replace("EDITIONSECRET", "[x]"))
    csp = check_app_csp({"connectDomains": ["https://api.example.com/?k=EDITIONSECRET"]})
    [(_field, shown, _reason)] = csp.rejected
    assert "EDITIONSECRET" not in shown


def test_every_dropped_entry_is_counted_past_the_cap() -> None:
    from kiro_crew.mcp_app_csp import MAX_REJECTED

    # Past the entries read per field, the rest is counted by length, not scanned.
    csp = check_app_csp({"connectDomains": [f"http://h{i}.example" for i in range(300)]})
    assert len(csp.rejected) == MAX_REJECTED
    assert csp.dropped_total == 300


def test_the_public_suffix_list_is_parsed_off_the_event_loop() -> None:
    # The first wildcard check must not parse the list on the gateway's loop:
    # warm_public_suffixes runs in a worker thread first, and the check then
    # only reads the parsed list.
    import asyncio
    import threading

    from kiro_crew import mcp_app_csp

    mcp_app_csp._icann_suffixes.cache_clear()
    parsed_on: list[str] = []
    real = mcp_app_csp._parse_icann_suffixes

    def spy():
        parsed_on.append(threading.current_thread().name)
        return real()

    async def main() -> None:
        await mcp_app_csp.warm_public_suffixes()
        assert check_source("resourceDomains", "https://*.co.uk") == REASON_TOO_BROAD

    try:
        mcp_app_csp._parse_icann_suffixes = spy  # type: ignore[assignment]
        asyncio.run(main())
    finally:
        mcp_app_csp._parse_icann_suffixes = real  # type: ignore[assignment]
        mcp_app_csp._icann_suffixes.cache_clear()
    assert parsed_on and parsed_on[0] != threading.main_thread().name


def test_importing_the_sandbox_doc_handler_loads_no_mcp_app_validator() -> None:
    # Registering the dashboard's routes imports the handler on every launch; the
    # app-specific validator loads only when an MCP App is minted or served.
    import subprocess
    import sys

    code = (
        "import sys; import kiro_crew.dashboard.handlers.sandbox_doc; "
        "print('kiro_crew.mcp_app_csp' in sys.modules, 'publicsuffixlist' in sys.modules)"
    )
    out = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=FALLBACK_TIMEOUT_SECS,
        check=True,
    ).stdout.split()
    assert out == ["False", "False"], out
