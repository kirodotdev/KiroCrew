"""The ``app_hosts`` section: the owner's limits on the hosts an app launches.

``apps/hosts_sdk.py`` (``ctx.hosts``) reads it on every launch, and the lifetime sweep
(``dashboard/cloud_app_hosts_sweep.py``) does not read it: each host carries its own
``expires_at``, fixed when it was launched. The section is an owner setting on purpose:
``config.json`` is read-only inside an agent's sandbox, so the agent an app's tools serve
cannot raise its own limits.

An owner of the :mod:`kiro_crew.config.sections` facade; it never imports the facade.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field

from kiro_crew.config.fields import _meta, _safe_int, _safe_list
from kiro_crew.config.sections_defaults import SectionReader, _report_clamp

logger = logging.getLogger("kiro_crew.config.loader")

#: ``app_hosts.max_live_per_app`` default: the most hosts one app may have at once.
DEFAULT_MAX_LIVE_PER_APP = 2
#: 0 turns app launches off; the ceiling keeps a hand-edited value a real number.
MAX_LIVE_PER_APP_MIN = 0
MAX_LIVE_PER_APP_MAX = 20
#: ``app_hosts.lifetime_hours`` default: how long an app's host stands before it is removed.
DEFAULT_LIFETIME_HOURS = 4
LIFETIME_HOURS_MIN = 1
LIFETIME_HOURS_MAX = 72
#: ``app_hosts.max_attached_per_app`` default: the most machines the owner attaches for one app.
DEFAULT_MAX_ATTACHED_PER_APP = 3
MAX_ATTACHED_PER_APP_MIN = 0
MAX_ATTACHED_PER_APP_MAX = 20
#: ``app_hosts.sizes`` default: the two cheapest EC2 size tiers (``cloud/sizes.py``).
DEFAULT_SIZES: tuple[str, ...] = ("light", "light-x86")
#: The most size keys the list keeps, and the longest key.
SIZES_MAX_ITEMS = 32
SIZE_KEY_MAX_CHARS = 64


def _size_keys(value: object) -> list[str]:
    """The stored size list as unique, non-empty keys, in order, under the caps."""
    out: list[str] = []
    for item in _safe_list(value):
        if not isinstance(item, str):
            continue
        key = item.strip()
        if key and len(key) <= SIZE_KEY_MAX_CHARS and key not in out:
            out.append(key)
    return out[:SIZES_MAX_ITEMS]


@dataclass
class AppHostsConfig:
    """``app_hosts``: what an app's ``ctx.hosts`` may launch."""

    max_live_per_app: int = field(
        default=DEFAULT_MAX_LIVE_PER_APP,
        metadata=_meta(
            "Hosts per app",
            "The most remote hosts one app may have launched and not removed at once, "
            "through an app's hosts grant (for its agent tools). 0 stops apps from "
            "launching hosts. Default 2; loads clamped to [0, 20]. Read at each launch.",
        ),
    )
    lifetime_hours: int = field(
        default=DEFAULT_LIFETIME_HOURS,
        metadata=_meta(
            "Host lifetime (hours)",
            "How long a host an app launched stands before Kiro Crew removes it. An app "
            "may ask for less, never more. Default 4; loads clamped to [1, 72]. Read at "
            "each launch: a host keeps the lifetime it was launched with.",
        ),
    )
    max_attached_per_app: int = field(
        default=DEFAULT_MAX_ATTACHED_PER_APP,
        metadata=_meta(
            "Attached machines per app",
            "The most machines you already have, reached over SSH, that you may attach "
            "for one app. They cost nothing here and have no lifetime, so they do not count "
            "against Hosts per app. 0 stops attaching. Default 3; loads clamped to [0, 20].",
        ),
    )
    sizes: list[str] = field(
        default_factory=lambda: list(DEFAULT_SIZES),
        metadata=_meta(
            "Host sizes apps may use",
            "The size keys an app may launch a host with (the EC2 tiers are light, "
            "balanced, power and their -x86 forms; another lane's keys are its own). "
            "Default: the two cheapest EC2 tiers, light and light-x86. Empty stops apps "
            "from launching hosts.",
        ),
    )

    @classmethod
    def from_raw(cls, section: object) -> "AppHostsConfig":
        """Build from a raw ``app_hosts`` dict; a non-dict builds the defaults."""
        if not isinstance(section, dict):
            return cls()
        reader = SectionReader(cls, section)
        sizes = list(DEFAULT_SIZES)
        if "sizes" in section:
            sizes = _size_keys(section["sizes"])
            if sizes != section["sizes"]:
                _report_clamp(cls, "sizes", section["sizes"], sizes)
        return cls(
            max_live_per_app=reader.read(
                "max_live_per_app", _safe_int, MAX_LIVE_PER_APP_MIN, MAX_LIVE_PER_APP_MAX
            ),
            lifetime_hours=reader.read(
                "lifetime_hours", _safe_int, LIFETIME_HOURS_MIN, LIFETIME_HOURS_MAX
            ),
            max_attached_per_app=reader.read(
                "max_attached_per_app",
                _safe_int,
                MAX_ATTACHED_PER_APP_MIN,
                MAX_ATTACHED_PER_APP_MAX,
            ),
            sizes=sizes,
        )


def _reads_as_int(value: object) -> bool:
    """Whether :func:`_safe_int` reads *value* as itself rather than taking its default."""
    if isinstance(value, bool) or (isinstance(value, float) and not value.is_integer()):
        return False
    try:
        int(value)  # type: ignore[call-overload]
    except (TypeError, ValueError, OverflowError):
        return False
    return True


def fail_closed_app_hosts(data: dict) -> None:
    """Put a present ``app_hosts`` in the raw *data* in the form the load reads, before
    schema validation, reading a malformed limit as its tightest value.

    Validation drops a value of the wrong type and the load then takes the default,
    which may allow more than the owner wrote (a quoted ``"0"`` hosts would read as 2).
    So, as for ``telemetry`` and ``resource_limits``: a section that is not an object
    reads as no app launches or attachments, a limit that is not a whole number reads as its lowest
    value, and ``sizes`` that is not a list reads as none. An absent section, or an
    absent key, still takes the default.
    """
    from dataclasses import asdict  # noqa: PLC0415 - one name less on the sections facade

    if "app_hosts" not in data:
        return
    section = data["app_hosts"]
    if not isinstance(section, dict):
        logger.warning(
            "app_hosts is %s, not an object; apps may launch or attach no hosts until it "
            "is fixed.",
            type(section).__name__,
        )
        data["app_hosts"] = asdict(
            AppHostsConfig(
                max_live_per_app=MAX_LIVE_PER_APP_MIN,
                max_attached_per_app=MAX_ATTACHED_PER_APP_MIN,
            )
        )
        return
    tight = dict(section)
    for key, lowest in (
        ("max_live_per_app", MAX_LIVE_PER_APP_MIN),
        ("lifetime_hours", LIFETIME_HOURS_MIN),
        ("max_attached_per_app", MAX_ATTACHED_PER_APP_MIN),
    ):
        if key in tight and not _reads_as_int(tight[key]):
            logger.warning(
                "app_hosts.%s is %r, not a whole number; reading it as %d.",
                key,
                tight[key],
                lowest,
            )
            tight[key] = lowest
    if "sizes" in tight and not isinstance(tight["sizes"], list):
        logger.warning("app_hosts.sizes is not a list; apps may launch no size.")
        tight["sizes"] = []
    # A key the section does not define stays, so the load's spelling warning still names
    # it and a save keeps it.
    known = asdict(AppHostsConfig.from_raw(tight))
    data["app_hosts"] = {**{k: v for k, v in section.items() if k not in known}, **known}
