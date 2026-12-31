"""Which Lightsail bundle each shared size key launches.

The size keys are the EC2 lane's (``cloud/sizes.py``), because the owner's
``app_hosts.sizes`` names them for every lane. Lightsail bundles are x86_64 only, so the
arm64 and x86_64 keys of a tier launch the same bundle. Only bundles with a public IPv4
address are used: an IPv6-only bundle cannot reach an IPv4-only host a pod build fetches
from, and Lightsail gives it no NAT64.

16 GB is the floor for the reason the EC2 lane's smallest size is 16 GB: a pod's unit is
capped at 4 GB (``pod/limits.py``), a host takes up to three pods, and the first-boot build
needs swap headroom besides.

Prices are us-east-1 Linux on-demand from the AWS Price List, shown only as
"approximate" and never used for anything else. A Lightsail bundle bills by the hour up to
its monthly price, and the hourly rate the Price List gives is the monthly price over 744
hours (31 days), so the hourly figure is derived from the monthly one.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final

#: Hours in the month a Lightsail bundle's monthly price covers.
HOURS_PER_MONTH: Final = 744


@dataclass(frozen=True)
class Bundle:
    """One Lightsail bundle the lane launches."""

    bundle_id: str
    vcpu: int
    ram_gb: int
    disk_gb: int
    usd_per_month: float

    @property
    def approx_usd_per_hr(self) -> float:
        return round(self.usd_per_month / HOURS_PER_MONTH, 4)


_XLARGE = Bundle("xlarge_3_0", vcpu=4, ram_gb=16, disk_gb=320, usd_per_month=84.0)
_2XLARGE = Bundle("2xlarge_3_0", vcpu=8, ram_gb=32, disk_gb=640, usd_per_month=164.0)
_4XLARGE = Bundle("4xlarge_3_0", vcpu=16, ram_gb=64, disk_gb=1280, usd_per_month=384.0)

#: Size key -> bundle. A key missing here (a custom EC2 instance type) is not offered.
BUNDLES: dict[str, Bundle] = {
    "light": _XLARGE,
    "light-x86": _XLARGE,
    "balanced": _2XLARGE,
    "balanced-x86": _2XLARGE,
    "power": _4XLARGE,
    "power-x86": _4XLARGE,
}


def bundle_for(size_key: str) -> Bundle:
    """The bundle *size_key* launches; ``KeyError`` for a key this lane does not offer."""
    return BUNDLES[size_key]


__all__ = ["BUNDLES", "Bundle", "HOURS_PER_MONTH", "bundle_for"]
