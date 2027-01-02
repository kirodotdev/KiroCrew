"""Link unfurl refuses Azure wire server, OCI metadata, and EKS Pod Identity IPv6."""

from __future__ import annotations

import pytest

from kiro_crew.link_unfurl import UnfurlRejected, address_is_not_public, vet_unfurl_url


def _no_dns(host: str, port: int) -> list[str]:
    raise AssertionError(f"no resolution expected for {host}:{port}")


_BLOCKED_METADATA_URLS = [
    # Azure wire server (reports is_global=True in Python ipaddress)
    "http://168.63.129.16/",
    "http://[::ffff:168.63.129.16]/",
    "http://[64:ff9b::168.63.129.16]/",
    "http://[64:ff9b::a83f:8110]/",
    # Oracle Cloud (OCI) metadata
    "http://192.0.0.192/",
    "http://[::ffff:192.0.0.192]/",
    "http://[64:ff9b::192.0.0.192]/",
    "http://[64:ff9b::c000:c0]/",
    # AWS EKS Pod Identity over IPv6 (bare and scoped)
    "http://[fd00:ec2::23]/",
    "http://[fd00:ec2::23%250]/",
]


@pytest.mark.parametrize("url", _BLOCKED_METADATA_URLS)
@pytest.mark.parametrize("allow_private", [False, True])
def test_vet_refuses_cloud_metadata_urls(url: str, allow_private: bool) -> None:
    with pytest.raises(UnfurlRejected, match="blocked_url"):
        vet_unfurl_url(
            url, allow_any_port=allow_private, allow_private=allow_private, resolve=_no_dns
        )


@pytest.mark.parametrize(
    "address",
    [
        "168.63.129.16",
        "::ffff:168.63.129.16",
        "64:ff9b::a83f:8110",
        "192.0.0.192",
        "::ffff:192.0.0.192",
        "64:ff9b::c000:c0",
        "fd00:ec2::23",
        "fd00:ec2::23%0",
    ],
)
@pytest.mark.parametrize("allow_private", [False, True])
def test_vet_refuses_host_resolving_to_cloud_metadata(address: str, allow_private: bool) -> None:
    with pytest.raises(UnfurlRejected, match="blocked_url"):
        vet_unfurl_url(
            "https://metadata.example.test/",
            allow_any_port=allow_private,
            allow_private=allow_private,
            resolve=lambda host, port: [address],
        )


@pytest.mark.parametrize(
    "address",
    [
        "168.63.129.16",
        "::ffff:168.63.129.16",
        "2002:a83f:8110::1",
        "192.0.0.192",
        "::ffff:192.0.0.192",
        "2002:c000:00c0::1",
        "fd00:ec2::23",
        "fd00:ec2::23%0",
    ],
)
def test_address_is_not_public_refuses_cloud_metadata(address: str) -> None:
    assert address_is_not_public(address) is True


def test_public_and_private_targets_still_allowed() -> None:
    vetted = vet_unfurl_url(
        "https://example.com/",
        resolve=lambda host, port: ["93.184.216.34"],
    )
    assert vetted.addresses == ("93.184.216.34",)
    assert vet_unfurl_url("http://10.0.0.1:8080/", allow_any_port=True, allow_private=True, resolve=_no_dns)
    assert vet_unfurl_url("http://192.168.1.5:3000/", allow_any_port=True, allow_private=True, resolve=_no_dns)
