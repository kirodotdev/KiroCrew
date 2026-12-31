"""The private-target URL vet refuses the NAT64 spelling of a link-local address.

Under ``allow_private`` (the remote MCP probe) only link-local addresses and the
cloud metadata endpoint are refused. A DNS64/NAT64 host translates
``64:ff9b::a9fe:a9fe`` to ``169.254.169.254``, so that spelling must be refused
like the IPv4-mapped and 6to4 ones; LAN targets in the same spelling still pass.
"""

from __future__ import annotations

import pytest

from kiro_crew.link_unfurl import UnfurlRejected, vet_unfurl_url


def _no_dns(host: str, port: int) -> list[str]:
    raise AssertionError(f"no resolution expected for {host}:{port}")


@pytest.mark.parametrize(
    "url",
    [
        "http://[64:ff9b::a9fe:a9fe]/",
        "http://[64:ff9b::169.254.169.254]:8080/latest/meta-data/",
        "https://[64:ff9b::a9fe:1]/",
    ],
)
def test_private_vet_refuses_nat64_link_local(url: str) -> None:
    with pytest.raises(UnfurlRejected, match="blocked_url"):
        vet_unfurl_url(url, allow_any_port=True, allow_private=True, resolve=_no_dns)


def test_private_vet_refuses_a_name_answering_nat64_link_local() -> None:
    with pytest.raises(UnfurlRejected, match="blocked_url"):
        vet_unfurl_url(
            "http://mcp.example.test:8000/",
            allow_any_port=True,
            allow_private=True,
            resolve=lambda host, port: ["64:ff9b::a9fe:a9fe"],
        )


@pytest.mark.parametrize(
    "url",
    [
        "http://[64:ff9b::a00:1]:8000/",  # NAT64 form of 10.0.0.1
        "http://192.168.1.10:3000/mcp",
        "http://127.0.0.1:8443/",
        "https://[64:ff9b::808:808]/",  # NAT64 form of a public address
    ],
)
def test_private_vet_still_accepts_lan_and_nat64_lan(url: str) -> None:
    assert vet_unfurl_url(url, allow_any_port=True, allow_private=True, resolve=_no_dns)


def test_private_vet_still_accepts_a_public_hostname() -> None:
    vetted = vet_unfurl_url(
        "https://mcp.example.com/sse",
        allow_any_port=True,
        allow_private=True,
        resolve=lambda host, port: ["93.184.216.34"],
    )
    assert vetted.addresses == ("93.184.216.34",)


@pytest.mark.parametrize(
    "url", ["http://[64:ff9b::a9fe:a9fe]/", "http://[64:ff9b::a00:1]/", "http://10.0.0.1/"]
)
def test_default_vet_is_unchanged(url: str) -> None:
    with pytest.raises(UnfurlRejected, match="blocked_url"):
        vet_unfurl_url(url, resolve=_no_dns)
