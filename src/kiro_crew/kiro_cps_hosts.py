"""The Kiro control-plane (CPS) host for each Region, one table per AWS partition.

Source literals, never config-derived. Sign-in's profile lookup
(``auth/login/control_plane.py``) and the credit-usage pill
(``dashboard/handlers/kiro_usage_api.py``) both read this table. It imports
nothing, so the usage handler can read it without loading ``kiro_crew.auth``
(and aiohttp) at dashboard boot.

The hosts are the ones kiro-cli's ``Endpoint::cps_for_region`` names. A token
stays in its partition, as kiro-cli's ``token_stays_in_partition`` holds: a
GovCloud Region is only ever answered with a GovCloud host, and a commercial
Region only with a commercial one.
"""

from __future__ import annotations

# Commercial partition (``aws``). eu-west-1 has no CPS host of its own (the name
# does not resolve); its profiles are served by the Frankfurt control plane,
# which is where kiro-cli sends EU Regions.
COMMERCIAL_CPS_ENDPOINTS = {
    "us-east-1": "https://management.us-east-1.kiro.dev/",
    "eu-central-1": "https://management.eu-central-1.kiro.dev/",
    "eu-west-1": "https://management.eu-central-1.kiro.dev/",
}
# AWS GovCloud (US) partition (``aws-us-gov``): Kiro Crew supports GovCloud sign-in, and a
# GovCloud token works only on these hosts. Kept apart from the commercial rows, because
# no token may cross partitions and some callers (the relay) take commercial hosts only.
# A new Region needs a row here: without one it falls back to its partition's default.
GOVCLOUD_CPS_ENDPOINTS = {
    "us-gov-west-1": "https://management.us-gov-west-1.kiro.dev/",
    "us-gov-east-1": "https://management.us-gov-east-1.kiro.dev/",
}
#: Every Region with a CPS host, commercial first.
CPS_ENDPOINTS = {**COMMERCIAL_CPS_ENDPOINTS, **GOVCLOUD_CPS_ENDPOINTS}

# Each partition's table and the Region a Region of it with no host falls back to.
# Any Region that is not GovCloud counts as commercial here: sign-in refuses the
# partitions Kiro does not run in first (:func:`is_served`).
_COMMERCIAL = (COMMERCIAL_CPS_ENDPOINTS, "us-east-1")
_GOVCLOUD = (GOVCLOUD_CPS_ENDPOINTS, "us-gov-west-1")


# How the Regions of the partitions Kiro does not run in start: China, the ISO
# partitions and the European Sovereign Cloud. Drop one when Kiro runs there.
_UNSERVED_REGION_PREFIXES = ("cn-", "us-iso", "eu-iso", "eusc-")


def is_served(region: str) -> bool:
    """Whether Kiro runs in *region*'s AWS partition.

    Not whether *region* has a control plane: an Identity Center in a commercial Region
    without one is served from another.
    """
    return not region.startswith(_UNSERVED_REGION_PREFIXES)


def is_govcloud(region: str) -> bool:
    """Whether *region* is an AWS GovCloud (US) Region."""
    return region.startswith("us-gov-")


def is_govcloud_arn(arn: str) -> bool:
    """Whether *arn* names the AWS GovCloud (US) partition."""
    return arn.startswith("arn:aws-us-gov:")


def arn_matches_region(arn: str, region: str) -> bool:
    """Whether *arn*'s partition and its own Region are both in *region*'s partition.

    Both are checked because a host is picked from the ARN's Region.
    """
    parts = arn.split(":")
    arn_region = parts[3] if len(parts) > 3 else ""
    return is_govcloud_arn(arn) == is_govcloud(arn_region) == is_govcloud(region)


def cps_url_matches_region(url: str, region: str) -> bool:
    """Whether a validated control-plane URL is in the token Region's partition.

    GovCloud accepts only the fixed endpoints, ignoring one trailing slash.
    Other Regions refuse any host with a us-gov- label; loopback and commercial
    developer overrides remain allowed. Paths, userinfo and queries are not hosts.
    """
    if is_govcloud(region):
        return url.removesuffix("/") in {
            endpoint.removesuffix("/") for endpoint in GOVCLOUD_CPS_ENDPOINTS.values()
        }
    authority = url.partition("://")[2]
    for separator in ("/", "?", "#"):
        authority = authority.split(separator, 1)[0]
    host = authority.rsplit("@", 1)[-1].split(":", 1)[0].lower()
    return not any(label.startswith("us-gov-") for label in host.split("."))


def _partition(region: str) -> tuple[dict[str, str], str]:
    return _GOVCLOUD if is_govcloud(region) else _COMMERCIAL


def cps_region(region: str) -> str:
    """*region* when it has a CPS host, else its partition's default Region."""
    table, default = _partition(region)
    return region if region in table else default


def cps_url(region: str) -> str:
    """The CPS base URL for *region*, never another partition's."""
    return CPS_ENDPOINTS[cps_region(region)]


def partition_cps_urls(region: str) -> list[str]:
    """Every CPS host in *region*'s partition, *region*'s own first, each once."""
    table, _default = _partition(region)
    return list(dict.fromkeys([cps_url(region), *table.values()]))
