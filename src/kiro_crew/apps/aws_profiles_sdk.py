"""``ctx.aws_profiles``: the deploy profile registry, read and edited through the gateway.

The registry (``deploy/profiles.py``) is the person's list of the AWS profiles they work
with: a name, a region, the account it last resolved to, and which one is the default.
Names only, never a key. An app that works on those accounts needs it, and the owner's
ruling on that reach (D8, option A) is read plus add and remove through the host's own
registry lock, as a declared permission:

* ``hostData: ["awsProfiles.read"]`` gives :meth:`AwsProfilesSDK.registry`,
  :meth:`~AwsProfilesSDK.resolve`, :meth:`~AwsProfilesSDK.discover` (the names
  ``aws configure list-profiles`` reports, never a file read),
  :meth:`~AwsProfilesSDK.aws_cli_is_v1` and :meth:`~AwsProfilesSDK.drive_policy` (the
  drive-tier IAM policy text the person pastes into their account).
* ``hostData: ["awsProfiles.edit"]`` gives :meth:`~AwsProfilesSDK.add` and
  :meth:`~AwsProfilesSDK.remove`. Each runs inside ``deploy.profiles.locked_registry``,
  so the read, the change and the save happen under the registry's exclusive lock, and
  an unreadable registry is moved aside or refused, never saved over. The gateway, not
  the app, holds the registry's rules: a name added must be one the AWS CLI reports on
  this machine and in the stored form, a region the region form, the registry keeps at
  most ``deploy.profiles.MAX_PROFILES`` entries, and the default always names a registered profile.
  A removal first withdraws every paid-service consent grant that names the profile, so
  a later registration under the same name starts unconsented, and refuses, removing
  nothing, when that withdrawal cannot be written.

Nothing here touches ``~/.aws``: the registry holds names, and an edit changes the
registry only. Every method is blocking (a file lock, a CLI run), so an app calls it off
the event loop. Every call re-reads the live declaration, the owner's approved set and
the owner's enable (``host_data_grants.grant_refusal``); a refusal raises
:class:`~kiro_crew.apps.host_data_grants.HostDataRefused` having read or written
nothing. Every call writes exactly one Security Event Log row however it leaves
(``host_data_grants.admitted``), naming the operation and the count of names, never the
names. Nothing here names an app id.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence
from typing import Any

from kiro_crew.apps.host_data_grants import (
    AWS_PROFILES_EDIT,
    AWS_PROFILES_READ,
    HostDataRefused,
    admitted,
)

logger = logging.getLogger(__name__)


INVALID_NAMES = "invalid_names"
INVALID_REGION = "invalid_region"
UNKNOWN_PROFILE = "unknown_profile"
PROFILES_UNAVAILABLE = "profiles_unavailable"
REGISTRY_UNREADABLE = "registry_unreadable"
REGISTRY_UNWRITABLE = "registry_unwritable"
CONSENT_UNWRITABLE = "consent_unwritable"

#: The fields of each registry entry :meth:`AwsProfilesSDK.registry` hands over: the ones
#: the trust prompt names for ``awsProfiles.read``.
REGISTRY_ENTRY_FIELDS: tuple[str, ...] = ("name", "region", "account")


def _profiles() -> Any:
    from kiro_crew.deploy import profiles  # noqa: PLC0415

    return profiles


def _stored_form(value: Any, spec: Any) -> bool:
    """*value* is a string the field spec returns unchanged (the registry's load rule)."""
    from kiro_crew.validation import ValidationError, validate_field  # noqa: PLC0415

    if not isinstance(value, str) or not value:
        return False
    try:
        return bool(validate_field(value, spec) == value)
    except ValidationError:
        return False


def _names_refusal(names: Any) -> str:
    if (
        not isinstance(names, Sequence)
        or isinstance(names, (str, bytes))
        or not 0 < len(names) <= _profiles().MAX_PROFILES
    ):
        return INVALID_NAMES
    spec = _profiles().STORED_PROFILE_SPEC
    if not all(_stored_form(name, spec) for name in names) or len(set(names)) != len(names):
        return INVALID_NAMES
    return ""


def _regions_refusal(names: Sequence[str], regions: Any) -> str:
    if regions is None:
        return ""
    if not isinstance(regions, Mapping):
        return INVALID_REGION
    spec = _profiles().REGION_SPEC
    for name, region in regions.items():
        if name not in names or not (region == "" or _stored_form(region, spec)):
            return INVALID_REGION
    return ""


class AwsProfilesSDK:
    """The deploy profile registry for one app, under its ``hostData`` grant."""

    def __init__(self, app_name: str) -> None:
        self._app = app_name

    # ── read ────────────────────────────────────────────────────────────────

    def registry(self) -> dict[str, Any]:
        """The registry as the trust prompt discloses it, and nothing more.

        ``{"profiles": [{"name", "region", "account"}], "default"}``: each entry's name,
        region and the AWS account id it was last verified against. A stored entry's
        free-text note and its verification time are not handed over. Read through the
        registry's own reader, which degrades an unreadable file to an empty registry
        so one bad file does not fail every page; an edit never starts from that answer
        (:meth:`add`, :meth:`remove`).
        """
        with admitted(self._app, AWS_PROFILES_READ, "aws_profiles_read") as call:
            reg = _profiles().load_registry()
            entries = [
                {field: str(entry.get(field, "")) for field in REGISTRY_ENTRY_FIELDS}
                for entry in reg.get("profiles", [])
            ]
            call.resources = f"profiles={len(entries)}"
            return {"profiles": entries, "default": str(reg.get("default", ""))}

    def resolve(self, name: str = "") -> tuple[str, str] | None:
        """``(name, region)`` of a registered profile, the default for ``""``, else None."""
        with admitted(self._app, AWS_PROFILES_READ, "aws_profiles_resolve"):
            if name and _names_refusal([name]):
                raise HostDataRefused(INVALID_NAMES)
            return _profiles().resolve_profile(name)

    def discover(self) -> list[str] | None:
        """The profile names the AWS CLI reports (``aws configure list-profiles``).

        ``None`` when the gateway could not ask (an AWS CLI v1, Windows), which is not
        ``[]``: asked, and there are none.
        """
        with admitted(self._app, AWS_PROFILES_READ, "aws_profiles_discover") as call:
            names = _profiles().discover_aws_profiles()
            call.resources = "unavailable" if names is None else f"profiles={len(names)}"
            return names

    def aws_cli_is_v1(self) -> bool:
        """Whether the ``aws`` the gateway runs is AWS CLI v1, which cannot list profiles."""
        with admitted(self._app, AWS_PROFILES_READ, "aws_profiles_cli_version"):
            return bool(_profiles().aws_cli_is_v1())

    def drive_policy(self) -> str:
        """The drive-tier IAM policy JSON the person pastes into their AWS account."""
        with admitted(self._app, AWS_PROFILES_READ, "aws_profiles_drive_policy"):
            from kiro_crew.deploy import iam  # noqa: PLC0415

            return iam.policy_json(tier="drive")

    # ── edit, under the registry's own lock ─────────────────────────────────

    def add(
        self, names: Sequence[str], regions: Mapping[str, str] | None = None
    ) -> dict[str, list[str]]:
        """Register *names*, each with its region from *regions* (``""``: the default).

        Every name must be in the registry's stored form and one the AWS CLI reports on
        this machine; a name already registered, or past the registry's own cap
        (``deploy.profiles.MAX_PROFILES``), is
        skipped. Records no account: that is whatever a live identity check resolves.
        Answers ``{"added": [...], "skipped": [...]}``.
        """
        with admitted(self._app, AWS_PROFILES_EDIT, "aws_profiles_add") as call:
            if reason := _names_refusal(names) or _regions_refusal(names, regions):
                raise HostDataRefused(reason)
            requested = list(names)
            call.resources = f"names={len(requested)}"
            profiles = _profiles()
            available = profiles.discover_aws_profiles()
            if available is None:
                raise HostDataRefused(PROFILES_UNAVAILABLE)
            if not set(requested) <= set(available):
                raise HostDataRefused(UNKNOWN_PROFILE)
            wanted = dict(regions or {})
            added: list[str] = []
            skipped: list[str] = []

            def _mutate(reg: dict[str, Any]) -> None:
                existing = {str(p.get("name", "")) for p in reg["profiles"]}
                for name in requested:
                    if name in existing or len(reg["profiles"]) >= profiles.MAX_PROFILES:
                        skipped.append(name)
                        continue
                    reg["profiles"].append(profiles.make_entry(name, wanted.get(name, "")))
                    existing.add(name)
                    added.append(name)
                if not reg.get("default") and reg["profiles"]:
                    reg["default"] = reg["profiles"][0]["name"]

            _locked(_mutate)
            call.resources = f"added={len(added)} skipped={len(skipped)}"
            return {"added": added, "skipped": skipped}

    def remove(self, names: Sequence[str]) -> dict[str, list[str]]:
        """Drop *names* from the registry; nothing outside it changes.

        Every paid-service consent grant that names a registered one is withdrawn
        first, inside the registry's lock and from the registry that lock read, so the
        profile stays registered (and this refuses) when the withdrawal cannot be
        written, and a later registration under the name starts unconsented. A
        registry that cannot be read refuses (``registry_unreadable``), never answers
        empty. The default is re-pointed at the first kept profile when it named a
        removed one.
        Answers ``{"removed": [...], "skipped": [...], "consentWithdrawn": [...]}``.
        """
        with admitted(self._app, AWS_PROFILES_EDIT, "aws_profiles_remove") as call:
            if reason := _names_refusal(names):
                raise HostDataRefused(reason)
            from kiro_crew import aws_consent  # noqa: PLC0415

            targets = set(names)
            call.resources = f"names={len(targets)}"
            withdrawn: list[str] = []
            removed: list[str] = []

            def _mutate(reg: dict[str, Any]) -> None:
                # Decided from the locked registry, the one this save writes: the
                # grants withdrawn are those of the entries it removes, and a
                # withdrawal that cannot be written refuses before any is removed.
                registered = {str(p.get("name", "")) for p in reg["profiles"]}
                for name in sorted(targets & registered):
                    try:
                        withdrawn.extend(aws_consent.revoke_for_profile(name))
                    except (OSError, ValueError):
                        logger.warning(
                            "app %s: a consent withdrawal failed; profile kept", self._app
                        )
                        raise HostDataRefused(CONSENT_UNWRITABLE) from None
                kept = []
                for entry in reg["profiles"]:
                    if str(entry.get("name", "")) in targets:
                        removed.append(str(entry.get("name", "")))
                    else:
                        kept.append(entry)
                reg["profiles"] = kept
                if reg.get("default") not in {str(p.get("name", "")) for p in kept}:
                    reg["default"] = str(kept[0].get("name", "")) if kept else ""

            _locked(_mutate)
            skipped = sorted(targets - set(removed))
            call.resources = (
                f"removed={len(removed)} skipped={len(skipped)} withdrawn={len(withdrawn)}"
            )
            return {"removed": removed, "skipped": skipped, "consentWithdrawn": sorted(withdrawn)}


def _locked(mutate: Any) -> None:
    """Run *mutate* on the registry inside ``locked_registry``; refuse, saving nothing, on failure."""
    profiles = _profiles()
    try:
        with profiles.locked_registry() as reg:
            mutate(reg)
    except HostDataRefused:
        raise  # a PermissionError, so an OSError: the edit's own refusal, kept as it is
    except profiles.RegistryUnreadableError:
        raise HostDataRefused(REGISTRY_UNREADABLE) from None
    except OSError:
        raise HostDataRefused(REGISTRY_UNWRITABLE) from None


__all__ = [
    "AwsProfilesSDK",
    "CONSENT_UNWRITABLE",
    "INVALID_NAMES",
    "INVALID_REGION",
    "PROFILES_UNAVAILABLE",
    "REGISTRY_ENTRY_FIELDS",
    "REGISTRY_UNREADABLE",
    "REGISTRY_UNWRITABLE",
    "UNKNOWN_PROFILE",
]
