"""Core-owned Cardinal module contracts and process-local service lifecycle.

The logical inventory stays canonical. Delivery probes are not runtime health
checks, dependency declarations are initialization requirements (not the Python
import graph), and no discovery may load arbitrary plug-in code. Crew owns
permissions and orchestration; all three Modes use the data-only lifecycle.
"""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
from threading import RLock, get_ident
from typing import Callable, Iterable, Any
from .module_registry import MODULES


@dataclass(frozen=True)
class ModuleContract:
    name: str
    requires: tuple[str, ...] = ()
    capabilities: tuple[str, ...] = ()
    delivery_id: str = ""


# Hard dependencies only; optional tools and policy packs must never disable
# the underlying chat harness. Core is implicit shared infrastructure.
CONTRACTS = (
    ModuleContract("Provider", capabilities=("provider.transport",)),
    ModuleContract("Model", ("Provider",), ("model.identity", "model.capabilities")),
    ModuleContract("Account", ("Provider",), ("account.usage",)),
    ModuleContract("Agent Harness", ("Provider", "Model", "Session", "Decision Engine", "Task"), ("runtime.agent_loop",)),
    ModuleContract("Session", capabilities=("session.state",)),
    ModuleContract("Task", ("Provider", "Session", "Decision Engine"), ("task.local_execution",)),
    ModuleContract("Decision Engine", ("Model",), ("decision.route",)),
    ModuleContract("Tiga", ("Decision Engine",), ("decision.tiga",), "tiga"),
    ModuleContract("Dyna", ("Decision Engine",), ("decision.dyna",), "dyna"),
    ModuleContract("Gaia", ("Decision Engine",), ("decision.gaia",), "gaia"),
    ModuleContract("Format", capabilities=("format.document",), delivery_id="format_module"),
    ModuleContract("Tool", capabilities=("tool.execution",), delivery_id="tool_layer"),
    ModuleContract("BYOM", ("Provider", "Model"), ("management.connections",), "byom"),
    ModuleContract("Diagnostics", capabilities=("diagnostics.records",)),
)


def dependency_order(contracts: Iterable[ModuleContract] = CONTRACTS) -> tuple[str, ...]:
    """Validate unique identities/capabilities and sort hard dependencies."""
    rows = tuple(contracts)
    by_name = {row.name: row for row in rows}
    if len(by_name) != len(rows):
        raise ValueError("duplicate Cardinal module")
    caps = [cap for row in rows for cap in row.capabilities]
    if len(set(caps)) != len(caps):
        raise ValueError("duplicate Cardinal capability")
    visiting: set[str] = set()
    visited: set[str] = set()
    order: list[str] = []

    def visit(name: str) -> None:
        if name in visited:
            return
        if name in visiting:
            raise ValueError(f"Cardinal dependency cycle: {name}")
        if name not in by_name:
            raise ValueError(f"unknown Cardinal dependency: {name}")
        visiting.add(name)
        for dep in by_name[name].requires:
            visit(dep)
        visiting.remove(name)
        visited.add(name)
        order.append(name)

    for row in rows:
        visit(row.name)
    return tuple(order)


@dataclass(frozen=True)
class ServiceRegistration:
    service: Any
    start: Callable[[], None] | None = None
    stop: Callable[[], None] | None = None
    health: Callable[[], bool] | None = None
    # Optional service-level hard requirements; unlike logical module contracts,
    # these must actually be registered and running before the consumer starts.
    requires: tuple[str, ...] = ()


class ModuleManager:
    """Own explicitly registered services only, never replace policy/permission gates.

    The manager is per process, not a global mutable service locator. It does
    not instantiate optional modules or claim that absent hooks are healthy.
    Existing modules can migrate to this boundary incrementally. Service
    handles are not revocable leases: callers must drain their own operations
    before shutdown. Lifecycle hooks run on the transition owner thread;
    other threads may inspect state but cannot acquire services until the
    transition completes. Health hooks must be bounded and read-only.
    """
    def __init__(self) -> None:
        if {c.name for c in CONTRACTS} != {m.name for m in MODULES}:
            raise ValueError("Cardinal contracts and inventory disagree")
        self.order = dependency_order()
        self._contracts = {c.name: c for c in CONTRACTS}
        self._owners = {cap: c.name for c in CONTRACTS for cap in c.capabilities}
        self._services: dict[str, ServiceRegistration] = {}
        self._running: list[str] = []
        self._failed_cleanup: set[str] = set()
        self._blocked_cleanup: set[str] = set()
        self._transitioning = False
        self._transition_thread: int | None = None
        self._probing = False
        self._lock = RLock()

    def register(self, capability: str, registration: ServiceRegistration) -> None:
        with self._lock:
            if self._transitioning or self._probing or self._running or self._failed_cleanup or self._blocked_cleanup:
                raise RuntimeError("Cardinal service registration requires a stopped manager")
            if capability not in self._owners:
                raise ValueError("unknown Cardinal capability")
            if capability in self._services:
                raise ValueError("Cardinal capability already registered")
            self._services[capability] = registration

    def service(self, capability: str) -> Any:
        with self._lock:
            if self._transitioning and self._transition_thread != get_ident():
                raise RuntimeError("Cardinal lifecycle transition in progress")
            if capability not in self._running or capability in self._failed_cleanup or (capability in self._blocked_cleanup and not self._transitioning):
                raise RuntimeError("Cardinal capability not active")
            return self._services[capability].service

    def _service_order(self) -> tuple[str, ...]:
        # Resolve explicitly registered requirements before running ANY hook.
        # Logical module order remains the stable tie-break for independent services.
        ordered: list[str] = []
        visiting: set[str] = set()
        def visit(cap: str) -> None:
            if cap in ordered:
                return
            if cap in visiting:
                raise ValueError(f"Cardinal service dependency cycle: {cap}")
            if cap not in self._services:
                raise ValueError(f"Cardinal service dependency not registered: {cap}")
            visiting.add(cap)
            for dep in self._services[cap].requires:
                visit(dep)
            visiting.remove(cap)
            ordered.append(cap)
        for name in self.order:
            for cap in self._contracts[name].capabilities:
                if cap in self._services:
                    visit(cap)
        return tuple(ordered)

    def _invoke_hook(self, hook: Callable[[], None]) -> None:
        # Only called by the transition owner with the manager lock held once.
        # External callbacks must never wait on a worker blocked by this lock.
        # Other threads can inspect state but cannot start/stop/register or
        # acquire a partially started/stopping service during the transition.
        self._lock.release()
        try:
            hook()
        finally:
            self._lock.acquire()

    def start(self) -> None:
        """Validate dependencies; roll back all newly attempted hooks on failure."""
        with self._lock:
            if self._transitioning or self._probing or self._failed_cleanup or self._blocked_cleanup:
                raise RuntimeError("Cardinal lifecycle transition or unresolved cleanup")
            order = self._service_order()
            added: list[str] = []
            self._transitioning = True
            self._transition_thread = get_ident()
            try:
                for cap in order:
                    if cap in self._running:
                        continue
                    reg = self._services[cap]
                    # A hook may allocate resources before raising. Its stop
                    # hook is required to tolerate partial initialization.
                    added.append(cap)
                    if reg.start is not None:
                        self._invoke_hook(reg.start)
                    self._running.append(cap)
            except BaseException as startup_error:
                try:
                    failed = self._stop(added)
                except BaseException as cleanup_error:
                    startup_error.add_note("Cardinal startup rollback interrupted: " + type(cleanup_error).__name__)
                else:
                    if failed:
                        startup_error.add_note("Cardinal startup rollback incomplete; retry stop before start")
                raise
            finally:
                self._transition_thread = None
                self._transitioning = False

    def _stop(self, caps: Iterable[str]) -> tuple[str, ...]:
        failed: list[str] = []
        blocked: set[str] = set()
        interrupted: BaseException | None = None

        def protect_requirements(cap: str) -> None:
            for dep in self._services[cap].requires:
                if dep not in blocked:
                    blocked.add(dep)
                    protect_requirements(dep)

        for cap in reversed(tuple(caps)):
            if cap in blocked:
                # A dependent still owns resources. Keep its prerequisites alive
                # until the failed cleanup can be retried, rather than breaking
                # the dependent's teardown contract.
                self._blocked_cleanup.add(cap)
                failed.append(cap)
                continue
            try:
                hook = self._services[cap].stop
                if hook is not None:
                    self._invoke_hook(hook)
            except BaseException as exc:
                if not isinstance(exc, Exception) and interrupted is None:
                    interrupted = exc
                failed.append(cap)
                self._failed_cleanup.add(cap)
                protect_requirements(cap)
            else:
                self._failed_cleanup.discard(cap)
            finally:
                self._blocked_cleanup.discard(cap)
                if cap in self._running:
                    self._running.remove(cap)
        if interrupted is not None:
            raise interrupted
        return tuple(failed)

    def stop(self) -> tuple[str, ...]:
        with self._lock:
            if self._transitioning or self._probing:
                raise RuntimeError("Cardinal lifecycle transition or health probe already in progress")
            self._transitioning = True
            self._transition_thread = get_ident()
            try:
                # Preserve dependency ordering for cleanup retries as well.
                active = set(self._running) | self._failed_cleanup | self._blocked_cleanup
                if not active:
                    return ()
                return self._stop(cap for cap in self._service_order() if cap in active)
            finally:
                self._transition_thread = None
                self._transitioning = False

    def service_status(self) -> dict[str, str]:
        # Snapshot under lock, run health callbacks outside it. While probing,
        # lifecycle operations fail fast; recursive/concurrent status readers
        # see unprobed state rather than calling the same probe again.
        with self._lock:
            result = {}
            probes = {}
            for cap, reg in self._services.items():
                if cap in self._failed_cleanup:
                    result[cap] = "cleanup_failed"
                elif cap in self._blocked_cleanup:
                    result[cap] = "cleanup_blocked"
                elif self._transitioning:
                    result[cap] = "transitioning"
                elif cap not in self._running:
                    result[cap] = "inactive"
                else:
                    result[cap] = "active_unprobed"
                    if reg.health is not None and not self._transitioning and not self._probing:
                        probes[cap] = reg.health
            if not probes:
                return result
            self._probing = True
        try:
            for cap, probe in probes.items():
                try:
                    result[cap] = "healthy" if probe() is True else "unhealthy"
                except Exception:
                    result[cap] = "unhealthy"
            return result
        finally:
            with self._lock:
                self._probing = False


@contextmanager
def capability_scope(registrations: dict[str, ServiceRegistration]):
    """Short-lived composition for synchronous management/format operations.

    No global registry, optional imports, network probes or persistent health
    claims. Callers must finish the actual operation inside this scope.
    """
    manager = ModuleManager()
    for capability, registration in registrations.items():
        manager.register(capability, registration)
    manager.start()
    try:
        yield manager
    except BaseException as operation_error:
        try:
            failed = manager.stop()
        except BaseException as cleanup_error:
            operation_error.add_note("Cardinal scoped service cleanup failed: " + type(cleanup_error).__name__)
        else:
            if failed:
                operation_error.add_note("Cardinal scoped service cleanup failed")
        raise
    else:
        failed = manager.stop()
        if failed:
            raise RuntimeError("Cardinal scoped service cleanup failed")


def delivery_snapshot() -> dict[str, Any]:
    """Content-free management-plane inventory; no model calls or credential reads.

    This is NOT an ACP-process health report. Mode discovery retains existing
    data-only parsing and does not probe provider execution.
    """
    from ..cardinal_modules.catalog import status
    from ..mode_registry import load_mode_registry

    optional = status()
    try:
        registry = load_mode_registry()
        modes = {p.id: "present" if p.enabled else "disabled" for p in registry.plugins}
        mode_errors = len(registry.errors)
    except (OSError, ValueError, RuntimeError):
        modes = {"tiga": "unverified", "dyna": "unverified", "gaia": "unverified"}
        mode_errors = 1
    contracts = {c.name: c for c in CONTRACTS}
    rows = []
    for module in MODULES:
        c = contracts[module.name]
        if module.delivery == "optional":
            delivery = "present" if optional[c.delivery_id] else "absent"
        elif module.delivery == "strategy":
            delivery = modes.get(c.delivery_id, "absent_or_invalid")
        else:
            delivery = "bundled"
        rows.append({"name": module.name, "group": module.group, "delivery": delivery,
                     "requires": list(c.requires), "capabilities": list(c.capabilities),
                     "runtime_health": "not_probed"})
    return {"schema": 1, "modules": rows, "dependency_order": list(dependency_order()),
            "mode_discovery_error_count": mode_errors, "read_only": True,
            "runtime_health_verified": False}
