"""Project Crew's session restrictions without projecting tool authority."""
from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Any

VERSION = 1
OPTIONS_META = "kiro-byo/session-options"
MEMORY_MODES = ("unknown", "persistent", "incognito", "temporary")
PERMISSION_MODES = {
    "normal": "Normal", "trust_reads": "Reads", "trust": "Trust", "yolo": "YOLO",
}


@dataclass(frozen=True)
class CrewSessionOptions:
    memory_mode: str = "persistent"
    include_memory: bool | None = None
    side_read_only: bool = False
    permission_mode: str = ""
    crew_managed: bool = False
    confirmed: bool = False
    orchestration_role: str = ""
    # Display-only projection of Crew’s canonical session channel; not persisted.
    attribution_channel: str = ""

    @property
    def allows_learning(self) -> bool:
        return self.memory_mode == "persistent" and self.allows_memory

    @property
    def allows_memory(self) -> bool:
        return (not self.crew_managed or self.confirmed) and not self.side_read_only and (
            self.memory_mode in {"persistent", "incognito"} and self.include_memory is not False
        )

    @property
    def allows_runtime_evidence(self) -> bool:
        return self.allows_learning

    @classmethod
    def from_host(cls, data: Any, *, confirmed: bool = False) -> CrewSessionOptions:
        if not isinstance(data, dict):
            raise ValueError("Crew session options must be an object")
        # The same strict contract applies to in-band and late handshakes.
        # A malformed false/true string must not become an implicit grant.
        if confirmed and (data.get("memory_mode") not in MEMORY_MODES
                or type(data.get("side_read_only")) is not bool
                or (data.get("include_memory") is not None and type(data["include_memory"]) is not bool)):
            raise ValueError("invalid Crew session options projection")
        memory = data.get("memory_mode")
        mode = data.get("permission_mode")
        include = data.get("include_memory")
        role = data.get("orchestration_role")
        channel = data.get("attribution_channel")
        return cls(
            memory_mode=memory if memory in MEMORY_MODES else "unknown",
            include_memory=include if type(include) is bool else None,
            side_read_only=data.get("side_read_only") is True,
            permission_mode=mode if isinstance(mode, str) and mode in PERMISSION_MODES else "",
            crew_managed=True,
            confirmed=confirmed,
            orchestration_role=role if isinstance(role, str) and role in ("conductor", "bot", "worker") else "",
            attribution_channel=channel if isinstance(channel, str) and channel in ("cron", "subagent", "taskrunner", "workflow", "workflow_pool", "workflow_author", "consolidation", "heartbeat", "background", "secretary", "side", "thread", "dashboard", "cli") else "",
        )

    def restricted_by(self, floor: CrewSessionOptions) -> CrewSessionOptions:
        """Carry forward denials from the same conversation or a parent."""
        mode = self.memory_mode
        if floor.memory_mode == "temporary":
            mode = "temporary"
        elif floor.memory_mode == "incognito" and mode == "persistent":
            mode = "incognito"
        # Unknown is not a weaker version of incognito: it denies reads.
        # Keep the unknown state unless the floor is explicitly temporary.
        return replace(
            self,
            memory_mode=mode,
            include_memory=False if floor.include_memory is False else self.include_memory,
            side_read_only=self.side_read_only or floor.side_read_only,
        )

    def for_restore(self, recorded: CrewSessionOptions) -> CrewSessionOptions:
        # Crew's resume wrapper supplies persistent even for legacy records.
        # An unknown record is not proof of permission to read memory, even
        # when the new host asks for incognito (which normally permits reads).
        live = self
        if self.memory_mode in {"persistent", "incognito"} and recorded.memory_mode == "unknown":
            live = replace(self, memory_mode="unknown")
        return live.restricted_by(recorded)

    def record(self) -> dict[str, Any]:
        # Never restore approval-mode hints. Remember only privacy restrictions.
        return {"memory_mode": self.memory_mode, "include_memory": self.include_memory,
                "side_read_only": self.side_read_only}

    def public(self) -> dict[str, Any]:
        return {
            "version": VERSION,
            "confirmed": self.confirmed,
            "permissionMode": self.permission_mode or "unknown",
            "permissionModeSource": "crew_snapshot" if self.permission_mode else "unavailable",
            "hostToolApprovalRequired": True,
            "memoryMode": self.memory_mode,
            "includeMemory": self.include_memory,
            "sideReadOnly": self.side_read_only,
            "orchestrationRole": self.orchestration_role,
        }


def initial_options(params: dict[str, Any], record: dict[str, Any] | None = None) -> tuple[CrewSessionOptions, bool]:
    meta = params.get("_meta")
    kiro = meta.get("kiro") if isinstance(meta, dict) else None
    pending = isinstance(kiro, dict) and "byoSessionOptionsVersion" in kiro
    restoring = record is not None
    record = record or {}
    # Legacy Crew snapshots contain the source on their lifecycle event. This
    # is only a privacy veto and is independent of the caller's Agent identity.
    stored = record.get("crew_privacy")
    projected = isinstance(meta, dict) and OPTIONS_META in meta
    crew_managed = projected or isinstance(kiro, dict) or "crew_privacy" in record or any(
        isinstance(event.get("data"), dict) and event["data"].get("host_adapter") == "kirocrew"
        for event in (record.get("events") or [])
        if isinstance(event, dict) and event.get("type") in {"session/start", "session/resume"}
    )
    if not crew_managed:
        return CrewSessionOptions(), False
    # Durable state supplies privacy only. Ignore any stored approval or role.
    floor = CrewSessionOptions(memory_mode="unknown", crew_managed=True)
    if isinstance(stored, dict):
        stored_policy = CrewSessionOptions.from_host(stored)
        floor = CrewSessionOptions(**stored_policy.record(), crew_managed=True)
    if not projected:
        return floor, pending
    version = kiro.get("byoSessionOptionsVersion") if isinstance(kiro, dict) else None
    data = meta[OPTIONS_META]
    if (type(version) is not int or version != VERSION or not isinstance(data, dict)
            or data.get("memory_mode") not in MEMORY_MODES
            or type(data.get("side_read_only")) is not bool
            or (data.get("include_memory") is not None and type(data["include_memory"]) is not bool)):
        raise ValueError("invalid Crew session options projection")
    options = CrewSessionOptions.from_host(data, confirmed=True)
    return (options.for_restore(floor) if restoring else options), False


def options_for(session: Any) -> CrewSessionOptions:
    # Generic ACP clients and existing internal callers retain normal behavior.
    return getattr(session, "host_options", None) or CrewSessionOptions()


def inherit_parent_privacy(server: Any, options: CrewSessionOptions, link: dict[str, str]) -> CrewSessionOptions:
    parent_id = link.get("parentSessionId")
    if not options.crew_managed or not parent_id:
        return options
    parent = server._get_session(parent_id)
    if parent is not None:
        floor = options_for(parent)
    else:
        record = server._load_persisted_record(parent_id)
        if record is None:
            # A projected parent can live on a different runtime. Without its
            # privacy state, this child must not read or contribute evidence.
            return replace(options, include_memory=False)
        floor, _ = initial_options({}, record)
    if floor.crew_managed and floor.memory_mode == "unknown":
        # No opt-in is available from this parent. Keep the child private
        # without converting a display hint into an authorization decision.
        floor = replace(floor, memory_mode="incognito", include_memory=False)
    return options.restricted_by(floor)
