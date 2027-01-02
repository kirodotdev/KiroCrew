"""Whether this Crew may exchange memory with the Kiro account at all.

Two controls on this machine decide it, before the Kiro service is asked anything:

* the owner's setting ``memory.cloud_sync_enabled`` (off until the owner turns it on);
* the installed security policy's ``capabilities.memory_cloud_sync`` row, which an
  administrator sets in ``security_policy.json`` and nothing in the data home can lift.

:func:`refusal` is the one answer. Every entry point that would send a request for
this feature asks it first: a sync round, launch source discovery and the terminal
restore. A refused entry
point signs nothing and sends nothing, so no registration, upload, listing or
download leaves the machine. The Kiro account's own memory sync switch is a third,
separate control: the service applies it, and only once a request is made.

Two entry points ask the policy alone (:func:`policy_forbids`). Deleting this
instance's memory from the account at the owner's request (:mod:`.erase`) sends
record ids and no memory, and an owner whose setting is off may still delete the copy
the account holds. The one load a new Crew takes at creation
(:mod:`.launch_import`) was chosen by its owner in the creation wizard, on a Crew
whose own setting is on; the new home's setting is off, is not asked and is not
changed, so the new Crew sends nothing afterwards until its owner turns it on.

:func:`host_can_restore` is the other thing every restore entry point asks before
it offers or lists anything: whether this host can publish a restored home at all.
"""

from __future__ import annotations

import os

SETTING = "memory.cloud_sync_enabled"
SCOPE = "capabilities.memory_cloud_sync"

#: The owner's setting is off.
OFF_SETTING = "sync_off"
#: The installed security policy does not permit it.
OFF_POLICY = "sync_forbidden"
#: The setting could not be read, so the owner's choice is unknown.
UNREADABLE = "settings_unreadable"

#: Every answer of :func:`refusal` that stops the feature.
REFUSALS = frozenset((OFF_SETTING, OFF_POLICY, UNREADABLE))


def policy_forbids(*, audit_tool: str = "") -> bool:
    """Whether the installed security policy turns account memory sync off.

    The policy layer alone answers (:func:`kiro_crew.edition_locks.policy_permits`):
    a round carries no session, so no profile is the question. An answer that cannot
    be evaluated reads as forbidden. Pass *audit_tool* from an entry point that acts
    on the answer; a refusal is then written to the security event log. A permit is
    not written: a round runs every few minutes, and a row for each would bury the
    refusals.
    """
    from kiro_crew.edition_locks import policy_permits

    if policy_permits(SCOPE):
        return False
    if audit_tool:
        policy_permits(SCOPE, audit_tool=audit_tool)
    return True


def refusal(*, audit_tool: str = "") -> str:
    """Why nothing may be sent or fetched, or ``""``. Blocking: reads the configuration.

    The policy is asked first, so a forbidden Crew says so whatever its setting holds.
    A configuration file that cannot be read answers :data:`UNREADABLE`: the owner's
    choice is not known, and nothing is sent on a default.
    """
    if policy_forbids(audit_tool=audit_tool):
        return OFF_POLICY
    from kiro_crew.config.loader import KiroCrewConfig

    try:
        config = KiroCrewConfig.load()
    except Exception:  # noqa: BLE001 - whatever stopped the load, the setting is unknown
        return UNREADABLE
    if config._base_unreadable or config._overlay_unreadable:
        return UNREADABLE
    return "" if config.memory.cloud_sync_enabled else OFF_SETTING


def host_can_restore() -> bool:
    """Whether this host can publish a staged restore.

    Publication is one exclusive directory rename under POSIX owner and mode checks,
    and there is no other form of it. The launch picker and the terminal
    command ask this first, so a host that cannot restore says so before a sign-in is
    read or a backup is listed.
    """
    return os.name == "posix"
