"""Lease folders reach lease containers when the runner is a container on the host's engine."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from kiro_crew.kirocrew_server.sandboxes import lease_mounts, runner_lease_shell
from kiro_crew.kirocrew_server.sandboxes.base import SandboxError
from kiro_crew.kirocrew_server.sandboxes.runner_lease_shell import LeaseShell
from kiro_crew.kirocrew_server.sandboxes.runner_pool_agent import lease_command_argv

IMAGE = "builder:1"
VOLUME = "/var/lib/docker/volumes/runner/_data"


class HostEngine:
    """The host's engine: it sees the runner's folders only under ``sources``."""

    def __init__(self, root: Path, sources: list[str], mounts: dict[str, list[dict]]) -> None:
        self.root = root
        self.sources = sources
        self.mounts = mounts
        self.calls: list[tuple[str, ...]] = []
        self.binds: list[str] = []

    async def __call__(self, engine: str, *args: str) -> tuple[int, str]:
        self.calls.append(args)
        if args[0] == "ps":
            return 0, "\n".join(self.mounts)
        if args[:3] == ("inspect", "--format", "{{json .Mounts}}"):
            return 0, json.dumps(self.mounts[args[3]])
        if args[0] == "inspect":
            return (0, "true") if self.binds else (1, "no such container")
        if args[0] == "run" and "--mount" in args:
            source = args[args.index("--mount") + 1].split("source=")[1].split(",")[0]
            if source not in self.sources:
                return 125, f"bind source path does not exist: {source}"
            return 0, (self.root / args[-1].rsplit("/", 1)[1]).read_text(encoding="utf-8")
        if args[0] == "run":
            self.binds = [args[i + 1] for i, a in enumerate(args) if a == "-v"]
        if args[0] == "rm":
            self.binds = []
        return 0, ""

    def probes(self) -> int:
        return sum(1 for c in self.calls if "--mount" in c)


@pytest.fixture
def leases(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = tmp_path / "state" / "leases"
    (root / "l-abc" / "work").mkdir(parents=True)
    monkeypatch.setattr(lease_mounts, "_roots", {})
    monkeypatch.setattr(lease_mounts, "in_container", lambda: True)
    return root


def _install(monkeypatch: pytest.MonkeyPatch, engine: HostEngine) -> None:
    monkeypatch.setattr(lease_mounts, "engine_call", engine)
    monkeypatch.setattr(runner_lease_shell, "engine_call", engine)


def _volume(leases: Path, source: str) -> list[dict]:
    return [{"Type": "volume", "Source": source, "Destination": leases.parent.as_posix()}]


@pytest.mark.asyncio
async def test_the_lease_container_mounts_the_folder_by_its_host_path(
    leases: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Another container has a volume at the same path: its probe reads no marker.
    engine = HostEngine(
        leases,
        [f"{VOLUME}/leases"],
        {
            "other": _volume(leases, "/var/lib/docker/volumes/other/_data"),
            "unrelated": [{"Source": "/srv", "Destination": "/srv"}],
            "self": _volume(leases, VOLUME),
        },
    )
    _install(monkeypatch, engine)
    shell = LeaseShell("l-abc", leases / "l-abc" / "work", engine="docker", image=IMAGE)
    await shell.ensure()
    mounted = [
        f"{VOLUME}/leases/l-abc/work:/workspace",
        f"{VOLUME}/leases/l-abc/secrets:/run/kirocrew/secrets:ro",
    ]
    assert engine.binds == mounted
    assert list(leases.iterdir()) == [leases / "l-abc"], "the marker is removed"

    # The answer is kept, and the running container is kept with it.
    probes, runs = engine.probes(), len(engine.calls)
    await shell.ensure()
    assert engine.probes() == probes
    assert not any(c[0] in ("run", "rm") for c in engine.calls[runs:])


@pytest.mark.asyncio
async def test_an_engine_nested_in_the_runner_keeps_the_runners_path(
    leases: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    engine = HostEngine(leases, [str(leases)], {})
    _install(monkeypatch, engine)
    folder = leases / "l-abc" / "work"
    assert await lease_mounts.mount_source("docker", IMAGE, folder, leases) == str(folder)
    assert not any(c[0] == "ps" for c in engine.calls)


@pytest.mark.asyncio
async def test_a_folder_the_engine_cannot_see_fails_the_lease(
    leases: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    engine = HostEngine(leases, [], {"self": []})
    _install(monkeypatch, engine)
    with pytest.raises(SandboxError, match="keep the runner's home on a volume"):
        await lease_mounts.mount_source("docker", IMAGE, leases / "l-abc" / "work", leases)
    assert list(leases.iterdir()) == [leases / "l-abc"]


@pytest.mark.asyncio
async def test_a_runner_on_the_machine_itself_asks_the_engine_nothing(
    leases: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    engine = HostEngine(leases, [], {})
    _install(monkeypatch, engine)
    monkeypatch.setattr(lease_mounts, "in_container", lambda: False)
    folder = leases / "l-abc" / "work"
    assert await lease_mounts.mount_source("docker", IMAGE, folder, leases) == str(folder)
    assert engine.calls == []


def test_a_command_container_mounts_the_engines_path(tmp_path: Path) -> None:
    argv = lease_command_argv(
        "make", tmp_path, engine="docker", image=IMAGE, lease_id="l-abc", source="/host/work"
    )
    assert argv[argv.index("-v") + 1] == "/host/work:/workspace"
