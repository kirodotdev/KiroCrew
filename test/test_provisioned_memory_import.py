"""Offline launch import on a synthetic, signed-in EC2 service home."""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import logging
import os
import stat
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

SOURCE = "c" * 32
OWNER = "a" * 64
CREDENTIAL_PIN = "a" * 64
#: Seeds of the synthetic credentials. The values are derived, compared in memory and
#: never written to a log, an assertion message or a child's output.
_ACCESS_SEED, _REFRESH_SEED, _SECRET_SEED = 91, 92, 93
_SECRET_NAME = "SYNTH_INTEGRATION"


def _synth(seed: int) -> str:
    from kiro_crew.testing.synthetic_credentials import synth

    return synth(64, seed=seed)


_SQLITE_TAILS = ("", "-wal", "-shm", "-journal")
#: Derived from the stores and rebuilt by the next gateway start.
_DERIVED_FILES = (
    *("memory_index.db" + tail for tail in _SQLITE_TAILS),
    *("workspace/memory_index.db" + tail for tail in _SQLITE_TAILS),
    "graph_layout.sqlite",
    "memory.faiss",
    "memory.ids.json",
)
_ROSTER_KEYS = ("agents", "default_agent", "memory_stores")


def _engine_tree(home: Path) -> Path:
    from kiro_crew.acp import kas_bundle
    from kiro_crew.acp.kas_pin import pinned_version

    root = kas_bundle.kas_engines_root(home) / pinned_version()
    server = root / "bundle" / "dist" / "server"
    server.mkdir(parents=True)
    (server / "acp-server.js").write_text("// synthetic engine\n", encoding="utf-8")
    (root / "bundle" / "MARKER").write_text("launch-import engine marker\n", encoding="utf-8")
    os.chmod(root / "bundle" / "MARKER", 0o444)
    node = root / "node" / "bin"
    node.mkdir(parents=True)
    (node / "node").write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    os.chmod(node / "node", stat.S_IRUSR | stat.S_IXUSR)
    os.symlink("node", node / "nodejs")  # relative, inside the tree
    record = {
        "version": pinned_version(),
        "acp_server": "bundle/dist/server/acp-server.js",
        "node_bin": "node/bin/node",
        "node_version": "22.24.0",
    }
    (root / kas_bundle.KAS_BUNDLE_INSTALL_RECORD_NAME).write_text(
        json.dumps(record), encoding="utf-8"
    )
    return root


def _wire_memory():
    """The gateway's global memory wiring, as ``memory_lifecycle`` prepares it."""
    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.context import reset_memory_caches
    from kiro_crew.memory import MemoryStore
    from kiro_crew.vector_memory import VectorMemoryStore

    memory = MemoryStore()
    memory.init()
    vectors = VectorMemoryStore(config=KiroCrewConfig.load())
    vectors.init()
    memory.vector_store = vectors
    indexed = memory.rebuild_index()
    reset_memory_caches(memory)
    return memory, vectors, indexed


def _cloud(path: Path):
    """The fake account, kept in a file between the processes that talk to it."""
    from memory_cloud_sync_helpers import FakeBff

    bff = FakeBff(owner_binding=OWNER)
    if path.exists():
        saved = json.loads(path.read_text(encoding="utf-8"))
        bff.records, bff.clock = saved["records"], saved["clock"]
        bff.log = {ns: [tuple(entry) for entry in log] for ns, log in saved["log"].items()}
    return bff


def _save_cloud(path: Path, bff) -> None:
    body = {"records": bff.records, "log": bff.log, "clock": bff.clock}
    path.write_text(json.dumps(body), encoding="utf-8")


def _round(bff) -> dict:
    """One real round over the home's real stores; only the transport is the fake account."""
    from types import SimpleNamespace

    from kiro_crew.memory_cloud_sync import engine, service
    from kiro_crew.memory_cloud_sync.cloud import UploadSession

    session = SimpleNamespace(credential_pin=CREDENTIAL_PIN, call=bff)

    async def capture():
        return session

    UploadSession.from_login = capture  # the vault read and its pin stay real (service._sign_in)
    # ``personal_memory_allowed`` needs the gateway's boot record; this child has none.
    service._shared_crew = lambda: False
    engine.WRITE_PAUSE_SECS = 0.0
    before = len(bff.calls)
    status = asyncio.run(service.run_round())
    sent = []
    for (operation, key), payload in zip(bff.calls[before:], bff.payloads[before:], strict=True):
        sent.append([operation, json.loads(payload)["namespace"], key])
    return {
        "stopped": status.get("stopped"),
        "error": status.get("error", ""),
        "instance": (status.get("instance") or {}).get("id", ""),
        "pass": status.get("pass"),
        "sent": sent,
    }


def _child_provision(request: dict) -> dict:
    """What the EC2 bootstrap and the first gateway start leave under ``~/.kiro/crew``."""
    from kiro_crew import cli_setup, memory_backup
    from kiro_crew.agent import run_first_run_setup
    from kiro_crew.auth.bridge import default_token_store
    from kiro_crew.auth.store import KasToken
    from kiro_crew.config import loosening_provenance as lp
    from kiro_crew.config.loader_document import update_config_locked
    from kiro_crew.config.paths import config_dir, ensure_data_home
    from kiro_crew.dashboard.handlers_system import _get_telemetry_salt
    from kiro_crew.memory_cloud_sync import records
    from kiro_crew.owner_only_files import write_text_owner_only
    from kiro_crew.platform import admission
    from kiro_crew.secrets import SecretVault

    ensure_data_home()
    home = config_dir()
    # Supply a synthetic fleet seed body; admission itself writes all three files.
    admission._DEFAULT_POLICY_BODY = {"mode": "enforce", "approved": ["synthetic-approved"]}
    # `kirocrew kas install`, then `kirocrew setup --agent-only` (kirocrew-ec2.yaml).
    from kiro_crew.agent_materialization.first_crewmate import FIRST_CREWMATE_MARKER

    if request.get("import_roster", True):
        (home / FIRST_CREWMATE_MARKER).write_text(json.dumps({"version": 1, "created": False}))
    engine_root = _engine_tree(home)
    with contextlib.redirect_stdout(sys.stderr):
        cli_setup._setup_impl(agent_only=True)
    assert (home / "kiro/agents/kirocrew.json").is_file(), "agent installation was skipped"
    # The first gateway start: first-run steps, config adoption, the memory stores.
    run_first_run_setup()
    lp.adopt_unendorsed()
    memory, vectors, _ = _wire_memory()
    vectors._log_event(
        "migration", "system", "auto_migrate", None, "semantic=0 episodic=0 skipped=0", "auto"
    )
    vectors.close()
    memory_backup.backup_store(home / "memory.db")

    def settle(data: dict) -> dict:
        data.setdefault("memory", {})["migrated"] = True
        # Account memory sync is off in a new home. Only the home whose gateway ran a
        # round before the import had its owner turn it on.
        if request.get("register"):
            data["memory"]["cloud_sync_enabled"] = True
        data.setdefault("memory_stores", {}).setdefault("default", {})[
            "description"
        ] = "Provisioned store"
        data.setdefault("dashboard", {})["port"] = 18431
        data.setdefault("agent", {})["sandbox"] = "auto"
        return data

    update_config_locked(mutate=settle)
    # A managed admission policy in enforce mode; the marker and baseline are the seed's.
    assert admission.load_admission_policy().approved == ["synthetic-approved"]
    assert admission.seed_default_policy() is False
    # The sign-in, the way the login service lands one.
    store = default_token_store()
    token = KasToken(
        access_token=_synth(_ACCESS_SEED),
        refresh_token=_synth(_REFRESH_SEED),
        expires_at=datetime(2099, 1, 1, tzinfo=timezone.utc),
        provider="BuilderId",
        identity="builder_id",
    )

    def sign_in() -> None:
        store.bump_signin_generation()
        store.save(token)

    store.with_signout_lock(sign_in)
    SecretVault(home).set_sync(_SECRET_NAME, _synth(_SECRET_SEED))
    _get_telemetry_salt()
    write_text_owner_only(home / ".local_secret", _synth(491).encode("ascii")[:16].hex())
    # Derived vector files cannot be produced offline (no embedding model): stand-ins
    # of the names the store writes, to show the overlay removes them.
    (home / "graph_layout.sqlite").write_bytes(b"stale synthetic graph")
    (home / "memory.faiss").write_bytes(b"stale synthetic index")
    (home / "memory.ids.json").write_text("[]", encoding="utf-8")
    (home / "memory.db.index").mkdir()
    (home / "memory.db.index" / "current").write_text("g1", encoding="utf-8")
    # What only a running gateway owns.
    (home / "run").mkdir(exist_ok=True)
    (home / "run" / "gateway-18431.pid").write_text("1", encoding="utf-8")
    os.mkfifo(home / "run" / "leftover.fifo")
    (home / "gateway.lock").write_text("1", encoding="utf-8")

    result = {"home": str(home), "engine_root": str(engine_root), "own_id": ""}
    cloud = Path(request["cloud"])
    bff = _cloud(cloud)
    asyncio.run(
        bff(
            "PutMemory",
            records.instance_input(SOURCE, "Old laptop", host="old", version="1", synced_at=1.0),
        )
    )
    if request.get("register"):
        # The gateway's repair loop can run a round between sign-in and the import.
        _memory, vectors, _ = _wire_memory()
        first = _round(bff)
        vectors.close()
        assert not first["stopped"] and not first["error"], first
        result["own_id"] = first["instance"]
    _save_cloud(cloud, bff)
    return result


def _child_verify(request: dict) -> dict:
    """A fresh process on the home at the service path, through the product's own readers."""
    from kiro_crew.acp import kas_bundle
    from kiro_crew.agent import run_first_run_setup
    from kiro_crew.auth.bridge import default_token_store
    from kiro_crew.auth.whoami import vault_owns_sign_in
    from kiro_crew.config import loader
    from kiro_crew.config import loosening_provenance as lp
    from kiro_crew.config.paths import config_dir
    from kiro_crew.memory_cloud_sync import cloud, instance, service
    from kiro_crew.platform import admission
    from kiro_crew.secrets import SecretVault

    home = config_dir()
    facts: dict = {
        "home": str(home),
        "config_path": str(loader.config_path()),
    }
    engine = kas_bundle.installed_bundle()
    facts["engine"] = engine is not None and {
        "root": str(engine.root),
        "packaged": engine.packaged,
        "bundled": engine.bundled,
        "node_executable": os.access(engine.node_bin, os.X_OK),
    }

    def admission_facts() -> dict:
        errors: list[str] = []
        handler = logging.Handler(level=logging.ERROR)
        handler.emit = lambda record: errors.append(record.getMessage())  # type: ignore[method-assign]
        log = logging.getLogger(admission.__name__)
        log.addHandler(handler)
        try:
            mode = admission.load_admission_policy().mode
        finally:
            log.removeHandler(handler)
        return {
            "mode": mode,
            "errors": len(errors),
            "policy": hashlib.sha256(admission._policy_default_path().read_bytes()).hexdigest(),
            "baseline": admission._checksum_path().read_text(encoding="utf-8").strip(),
            "marker": admission._seed_marker_path().read_text(encoding="utf-8"),
        }

    facts["admission"] = admission_facts()
    reseeded = admission.seed_default_policy()
    run_first_run_setup()
    from kiro_crew.agent_materialization.first_crewmate import create_first_crewmate_once

    create_first_crewmate_once()
    facts["admission_after_first_run"] = {**admission_facts(), "reseeded": reseeded}

    store = default_token_store()
    token = store.resolve()
    facts["sign_in"] = {
        "token": token is not None
        and token.access_token == _synth(_ACCESS_SEED)
        and token.refresh_token == _synth(_REFRESH_SEED),
        "route": vault_owns_sign_in(),
        "usable": token is not None and token.is_usable(),
        "generation": bool(cloud.stored_sign_in()),
        "round_reads_it": service._sign_in() == store.signin_generation() != "",
        "secret": SecretVault(home).get(_SECRET_NAME).reveal() == _synth(_SECRET_SEED),
    }

    lp.enforcement_active = lambda: True  # the EC2 answer: the sandbox seals config.json
    config = loader.KiroCrewConfig.load()
    facts["config"] = {
        "agents": sorted(config.agents),
        "stores": sorted(config.memory_stores),
        "default_agent": config.default_agent,
        "pending": [row["leaf"] for row in lp.pending_changes()],
        "endorsed_is_disk": lp.endorsed_bytes(lp.LEAF_CONFIG)
        == (home / "config.json").read_bytes(),
        "served": json.loads(lp.reconcile(lp.LEAF_CONFIG, (home / "config.json").read_bytes())),
    }
    own = instance.recorded(service._dir())
    facts["instance"] = own is not None and {
        "id": own.id,
        "source": own.source_id,
        "owner": own.owner_binding,
        "first_sign_in": own.first_sign_in,
    }
    facts["sync_dir"] = sorted(p.name for p in service._dir().iterdir()) if own else []

    if request.get("rows"):
        from test_memory_cloud_sync_restore_stores import _normal_reads

        facts["reads"] = _normal_reads(request["rows"])
    memory, vectors, indexed = _wire_memory()
    hits = memory.search("café")
    facts["search"] = {"indexed": indexed, "paths": sorted(hit["path"] for hit in hits)}
    facts["global_keys"] = sorted(
        row[0] for row in vectors._db.execute("SELECT key FROM semantic_memory")  # noqa: SLF001
    )
    vectors.close()
    return facts


def _child_sync(request: dict) -> dict:
    cloud = Path(request["cloud"])
    bff = _cloud(cloud)
    _memory, vectors, _ = _wire_memory()
    rounds = [_round(bff) for _ in range(request.get("rounds", 2))]
    vectors.close()
    _save_cloud(cloud, bff)
    live = {ns: sorted(bff.live(ns)) for ns in bff.records}
    return {"rounds": rounds, "live": live}


_CHILDREN = {"provision": _child_provision, "verify": _child_verify, "sync": _child_sync}


def _child(mode: str, user: Path, fixture_data: dict, outputs: list[str]) -> dict:
    """Run *mode* as its own process whose ``$HOME`` is *user*; keep its output for the leak scan."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("KIROCREW_")}
    home = user / ".kiro/crew"
    env.update(
        HOME=str(user),
        KIROCREW_HOME=str(home),
        KIRO_HOME=str(home / "kiro"),
        PYTHONDONTWRITEBYTECODE="1",
    )
    result = subprocess.run(
        [sys.executable, str(Path(__file__).resolve())],
        env=env,
        cwd=str(user),
        input=json.dumps({"mode": mode, "request": fixture_data}),
        capture_output=True,
        encoding="utf-8",
        timeout=240,  # flake-ok: a ceiling on one child process; the test never waits it out
    )
    outputs += [result.stdout, result.stderr]
    if result.returncode:
        raise RuntimeError(
            f"{mode} child failed: {result.stderr.splitlines()[-1].split(chr(58))[0]}"
        )
    return json.loads(result.stdout.splitlines()[-1])


if __name__ == "__main__":
    # Only the test parent may dispatch into a disposable home it created.
    user = Path.home().resolve(strict=True)
    if (
        user != Path.cwd().resolve()
        or user.name != "ec2-user"
        or not (user / ".launch-import-fixture").is_file()
    ):
        sys.exit("a disposable test fixture is required")
    os.umask(0o077)

    def offline(event, args):
        if event in {"socket.connect", "socket.getaddrinfo", "socket.bind"}:
            raise RuntimeError("network unavailable in this prototype")

    sys.addaudithook(offline)
    logging.basicConfig(level=logging.DEBUG)
    message = json.load(sys.stdin)
    answer = _CHILDREN[message["mode"]](message["request"])
    print(json.dumps(answer))
    sys.exit(0)


# ── the tests ────────────────────────────────────────────────────────────────────

import pytest  # noqa: E402 -- the children above run without the suite
from launch_import_snapshot import ROWS, Remote, _jsonl  # noqa: E402

from kiro_crew.memory_cloud_sync import records  # noqa: E402
from kiro_crew.testing.wait import default_timeout  # noqa: E402

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="the worker runs on Linux")

_SENSITIVE = (
    "kas/.vault/secrets.enc",
    "kas/.vault/.vault_key",
    "kas/signed-in",
    ".vault/secrets.enc",
    ".vault/.vault_key",
    ".local_secret",
    "telemetry_salt",
    "trust/sel_hmac.key",
    "admission_policy.json",
    ".migrations/admission_policy.sha256",
    ".migrations/admission_policy_seeded",
)
_MEMORY_FILES = frozenset(
    {"memory.db", *_DERIVED_FILES, "config.json", "config-provenance/endorsed/config.json"}
)
_MEMORY_TREES = (
    "memory_cloud_sync",
    "workspace/memory",
    "memory_stores",
    "memory.db.index",
    "backups",
)


def _is_memory_state(rel: str) -> bool:
    return (
        rel in _MEMORY_FILES
        or rel.startswith("memory.db-")
        or any(rel == tree or rel.startswith(tree + "/") for tree in _MEMORY_TREES)
    )


def _manifest(home: Path) -> dict[str, tuple]:
    """Every entry under *home*: its kind, mode and owner, and a file's bytes and time."""
    found: dict[str, tuple] = {}
    for root, dirs, files in os.walk(home):
        for name in (*dirs, *files):
            path = Path(root) / name
            st = path.lstat()
            entry: tuple = (stat.S_IFMT(st.st_mode), stat.S_IMODE(st.st_mode), st.st_uid, st.st_gid)
            if stat.S_ISREG(st.st_mode):
                entry += (hashlib.sha256(path.read_bytes()).hexdigest(), st.st_mtime_ns)
            elif stat.S_ISLNK(st.st_mode):
                entry += (os.readlink(path), st.st_mtime_ns)
            found[path.relative_to(home).as_posix()] = entry
    return found


class Box:
    """One provisioned instance: its user's home directory and the fake account."""

    def __init__(
        self, tmp_path: Path, monkeypatch, *, register: bool, import_roster: bool = True
    ) -> None:
        self.user = tmp_path / "ec2-user"
        self.user.mkdir(mode=0o700)
        (self.user / ".launch-import-fixture").touch(mode=0o600)
        self.cloud = tmp_path / "cloud.json"
        self.outputs: list[str] = []
        self.provisioned = self.child(
            "provision",
            {"cloud": str(self.cloud), "register": register, "import_roster": import_roster},
        )
        self.home = Path(self.provisioned["home"])
        assert self.home == self.user / ".kiro" / "crew"
        # The import worker runs in this process, as `launch_import` does on the box.
        monkeypatch.setenv("KIROCREW_HOME", str(self.home))
        self.remote = Remote(_jsonl(ROWS))

    def child(self, mode: str, request: dict) -> dict:
        return _child(mode, self.user, request, self.outputs)

    def verify(self, *, rows: bool) -> dict:
        requests = [[r["metadata"]["crew.store"], r["metadata"]["crew.id"]] for r in ROWS]
        return self.child("verify", {"rows": requests if rows else []})

    def install(self, monkeypatch):
        from unittest.mock import AsyncMock

        from kiro_crew.memory_cloud_sync import launch_import, restore
        from kiro_crew.shared_crew import preview

        monkeypatch.setattr(restore, "_login", AsyncMock(return_value=self.remote))
        # On the box the worker is a new process, and it reads whether this home is a
        # personal one at its own start. A test may have read it for another home
        # before it built this one (the launching Crew's, in the creation test).
        preview.reset_for_tests()
        launch_import._import(SOURCE, OWNER)
        return json.loads((self.home / "memory_cloud_sync/launch-import.json").read_bytes())

    def secrets(self) -> list[bytes]:
        """Every form of credential material a log could carry. Compared, never shown."""
        import base64

        found = [_synth(seed).encode() for seed in (_ACCESS_SEED, _REFRESH_SEED, _SECRET_SEED)]
        for rel in ("kas/.vault/.vault_key", ".vault/.vault_key", ".local_secret"):
            raw = (self.home / rel).read_bytes().strip()
            found += [raw, raw.hex().encode(), base64.b64encode(raw)]
        return [value for value in found if len(value) >= 16]


def _assert_complete_and_signed_in(facts: dict, box: Box) -> None:
    assert facts["home"] == str(box.home)
    assert facts["engine"] and facts["engine"]["root"].startswith(str(box.home))
    assert facts["admission"]["mode"] == "enforce" and not facts["admission"]["errors"]
    assert facts["sign_in"] == dict.fromkeys(
        ("token", "route", "usable", "generation", "round_reads_it", "secret"), True
    )
    assert facts["config"]["pending"] == []


def _assert_imported(facts: dict) -> None:
    assert facts["instance"]["source"] == SOURCE and facts["instance"]["owner"] == OWNER
    assert "alice" in facts["config"]["agents"] and "user.timezone" in facts["global_keys"]


def _assert_provisioned(facts: dict, box: Box) -> None:
    own = facts["instance"]
    assert (own["id"] if own else "") == box.provisioned["own_id"]
    assert not own or own["source"] is None
    assert facts["config"]["agents"] == ["default"] and facts["global_keys"] == []


def test_the_imported_home_keeps_the_provisioned_state_and_holds_the_imported_memory(
    tmp_path, monkeypatch, caplog
):
    caplog.set_level(logging.DEBUG)
    box = Box(tmp_path, monkeypatch, register=True)
    home = box.home
    before = _manifest(home)
    config_before = json.loads((home / "config.json").read_text(encoding="utf-8"))
    provisioned = box.verify(rows=False)
    _assert_complete_and_signed_in(provisioned, box)
    _assert_provisioned(provisioned, box)
    assert provisioned["instance"]["owner"] == OWNER, "the provisioned home registered itself"
    assert set(_SENSITIVE) <= set(before)
    # The verification above started "a gateway" once more; take the picture after it.
    before = _manifest(home)
    old_inode = home.stat().st_ino

    receipt = box.install(monkeypatch)
    assert receipt["count"] == len(ROWS) and box.remote.downloads == 1
    assert home.stat().st_ino == old_inode
    after = _manifest(home)
    # B.2, B.4, B.8 -- everything that is not memory state is the same entry: same
    # bytes, mode, owner and time for a file, same target for a link.
    kept = {rel for rel in before if not _is_memory_state(rel)}
    assert kept == {rel for rel in after if not _is_memory_state(rel)}
    directory = stat.S_IFDIR
    changed = {
        rel
        for rel in kept
        if (before[rel][:4] if before[rel][0] == directory else before[rel])
        != (after[rel][:4] if after[rel][0] == directory else after[rel])
    }
    assert changed == set()
    engine = Path(box.provisioned["engine_root"]).relative_to(home).as_posix()
    engine_entries = {rel for rel in kept if rel.startswith(engine + "/")}
    assert len(engine_entries) >= 9
    assert after[f"{engine}/node/bin/node"][1] == stat.S_IRUSR | stat.S_IXUSR
    assert after[f"{engine}/bundle/MARKER"][1] == 0o444
    assert after[f"{engine}/node/bin/nodejs"][0] == stat.S_IFLNK
    assert set(_SENSITIVE) <= kept
    for rel in _SENSITIVE:
        assert after[rel][1:4] == before[rel][1:4], rel  # mode and owner, not widened
        assert after[rel][1] & 0o077 == 0 or rel == "kas/signed-in", rel
    # The derived indexes and the old registration's bookkeeping are gone.
    for rel in (
        "memory_index.db",
        "memory.faiss",
        "memory.ids.json",
        "memory.db.index",
        "graph_layout.sqlite",
    ):
        assert rel in before and rel not in after, rel
    assert any(rel.startswith("backups/memory.") for rel in before)
    assert not any(rel.startswith("backups/memory.") for rel in after)
    assert {"memory_cloud_sync/status.json"} <= set(before) - set(after)
    assert sorted(rel for rel in after if rel.startswith("memory_cloud_sync/")) == [
        "memory_cloud_sync/instance.json",
        "memory_cloud_sync/launch-import.json",
        "memory_cloud_sync/upload.claim",
    ]

    # B.5 -- only the roster keys differ, and they are the merge.
    config_after = json.loads((home / "config.json").read_text(encoding="utf-8"))
    assert set(config_after) == set(config_before) | set(_ROSTER_KEYS)
    for key in set(config_before) - set(_ROSTER_KEYS):
        assert json.dumps(config_after[key], indent=2) == json.dumps(config_before[key], indent=2)
    assert config_after["memory"]["migrated"] is True and config_after["dashboard"]["port"] == 18431
    assert config_after["agents"]["default"] == config_before["agents"]["default"]
    assert config_after["agents"]["alice"]["member_id"] == "alice"
    store = config_after["agents"]["alice"]["memory_store"]
    assert config_after["memory_stores"] == {
        "default": {**config_before["memory_stores"]["default"], "memory_version": 1},
        store: {"memory_version": 2, "owner_member_id": "alice", "owner_member": "alice"},
    }
    assert config_after["default_agent"] == config_before["default_agent"] == "default"

    facts = box.verify(rows=True)
    # B.1 -- the normal layout.
    assert facts["config_path"] == str(home / "config.json")
    # B.2, B.3, B.4 -- engine, admission and sign-in through the product's readers.
    _assert_complete_and_signed_in(facts, box)
    assert facts["engine"] == provisioned["engine"]
    assert facts["engine"]["node_executable"] and not facts["engine"]["packaged"]
    assert facts["admission"]["baseline"] == facts["admission"]["policy"]
    assert facts["admission"] == provisioned["admission"]
    assert facts["admission_after_first_run"] == {**provisioned["admission"], "reseeded": False}
    # B.5 again, as a sandbox-sealing host loads it: the merge is served, nothing is pending.
    assert facts["config"]["endorsed_is_disk"] and facts["config"]["served"] == config_after
    assert facts["config"]["agents"] == ["alice", "default"]
    assert facts["config"]["stores"] == ["default", store]
    # B.6 -- the imported values, distinct per store, and a rebuilt index.
    reads = {(row["metadata"]["crew.store"], row["metadata"]["crew.id"]): row for row in ROWS}
    assert len(facts["reads"]) == len(ROWS)
    for (label, item_id), (read_store, item, _raw) in zip(reads, facts["reads"], strict=True):
        assert read_store == ("default" if label == "global" else store)
        assert item["text"] == reads[label, item_id]["content"], (label, item_id)
    by_key = {(s, i["id"]): raw for s, i, raw in facts["reads"]}
    assert by_key["default", "fact:user.timezone"] == '"Pacific time"'
    assert by_key[store, "fact:user.timezone"] == '"Central time"'
    assert facts["search"]["indexed"] >= 2
    assert facts["search"]["paths"] == [str(home / "workspace" / "memory" / "preferences.md")]
    assert (home / "memory_index.db").is_file()
    # B.7 -- the identity, and the first two rounds.
    _assert_imported(facts)
    new_id = facts["instance"]["id"]
    old_id = box.provisioned["own_id"]
    assert new_id not in (SOURCE, old_id) and old_id and facts["instance"]["first_sign_in"] is None
    assert facts["sync_dir"] == ["instance.json", "launch-import.json", "upload.claim"]
    sync = box.child("sync", {"cloud": str(box.cloud)})
    first, second = sync["rounds"]
    assert not first["stopped"] and not first["error"] and first["instance"] == new_id, first
    registry, own = records.INSTANCES_NAMESPACE, records.namespace_for_instance(new_id)
    assert first["sent"][:3] == [
        ["GetMemory", registry, SOURCE],
        ["PutMemory", registry, new_id],
        ["GetMemory", registry, new_id],
    ]
    items = first["sent"][3:]
    assert {namespace for _op, namespace, _key in items} == {own}
    assert {op for op, _ns, _key in items} == {"ListMemoryChanges", "PutMemory"}
    uploaded = sorted(key for op, _ns, key in items if op == "PutMemory")
    assert uploaded == sorted(sync["live"][own]) == sorted(r["id"] for r in ROWS)
    assert first["pass"]["pushed"] == len(ROWS) and not first["pass"]["removed_in_account"]
    assert not second["stopped"] and not second["error"]
    assert {op for op, _ns, _key in second["sent"]} <= {"GetMemory", "ListMemoryChanges"}
    assert second["instance"] == new_id and not second["pass"]["pending"]
    assert not any(second["pass"][k] for k in ("pushed", "pushed_removed", "removed_in_account"))
    everything = first["sent"] + second["sent"]
    assert not any(op == "DeleteMemory" for op, _ns, _key in everything)
    for foreign in (records.namespace_for_instance(SOURCE), records.namespace_for_instance(old_id)):
        assert not any(namespace == foreign for _op, namespace, _key in everything)
    # The provisioned home's own registration stays in the account, empty.
    assert sorted(sync["live"][registry]) == sorted([SOURCE, old_id, new_id])
    assert not sync["live"].get(records.namespace_for_instance(old_id))

    assert json.loads((home / "memory_cloud_sync/launch-import.json").read_bytes()) == receipt
    # B.8 -- no credential material in anything this test or its children logged.
    logged = "\n".join([caplog.text, *box.outputs, json.dumps(sync), json.dumps(facts)]).encode()
    for secret in box.secrets():
        if secret in logged:
            pytest.fail("credential present in captured output", pytrace=False)


def _private_mount_namespace_refusal() -> str:
    """Why this host cannot make a private mount namespace as this user, or ``""``."""
    try:
        probe = subprocess.run(
            ["unshare", "-Urnm", "--propagation", "private", "true"],
            capture_output=True,
            encoding="utf-8",
            timeout=default_timeout(),
        )
    except OSError as exc:
        return type(exc).__name__
    return "" if probe.returncode == 0 else (probe.stderr.strip() or "unshare failed")


def test_the_imported_config_loads_from_a_home_sealed_read_only(tmp_path, monkeypatch):
    refusal = _private_mount_namespace_refusal()
    if refusal:
        # A runner that denies unprivileged user namespaces (AppArmor on the CI fleet).
        pytest.skip(f"this host cannot make a private mount namespace: {refusal}")
    box = Box(tmp_path, monkeypatch, register=True)
    box.install(monkeypatch)
    facts = box.verify(rows=False)
    assert facts["config"]["agents"] == ["alice", "default"]
    # In a private mount namespace seal the config and the sync state read-only,
    # as the Linux sandbox does. Read with the same resolver a gateway uses.
    child_code = "from kiro_crew.config.loader import KiroCrewConfig, config_path; import json; print(json.dumps([str(config_path()), sorted(KiroCrewConfig.load().agents)]))"
    probe = subprocess.run(
        [
            "unshare",
            "-Urnm",
            "--propagation",
            "private",
            "sh",
            "-ec",
            'for path in "$KIROCREW_HOME/config.json" "$KIROCREW_HOME/memory_cloud_sync"; do mount --no-mtab --bind "$path" "$path"; mount --no-mtab -o remount,bind,ro "$path"; done; exec "$@"',
            "sh",
            sys.executable,
            "-c",
            child_code,
        ],
        check=True,
        capture_output=True,
        encoding="utf-8",
        timeout=default_timeout(),
        env={**os.environ, "HOME": str(box.user)},
    )
    assert json.loads(probe.stdout) == [facts["config_path"], facts["config"]["agents"]]


def test_a_new_home_with_sync_off_takes_the_chosen_load_and_then_sends_nothing(
    tmp_path, monkeypatch
):
    """The wizard's choice is the opt-in for one load; it turns no ongoing sync on."""

    def setting() -> object:
        document = json.loads((box.home / "config.json").read_text(encoding="utf-8"))
        return document.get("memory", {}).get("cloud_sync_enabled", "not stored")

    box = Box(tmp_path, monkeypatch, register=False)
    assert setting() == "not stored", "a new home never chose: sync is off by default"

    receipt = box.install(monkeypatch)

    assert receipt["count"] == len(ROWS) and box.remote.downloads == 1
    assert setting() == "not stored", "the load does not turn sync on"
    facts = box.verify(rows=False)
    _assert_imported(facts)
    (only,) = box.child("sync", {"cloud": str(box.cloud), "rounds": 1})["rounds"]
    assert only["stopped"] == "sync_off" and only["sent"] == [] and not only["instance"]


@pytest.mark.parametrize(
    "reason",
    [
        "saved_fact",
        "private_store",
        "prior_layout",
        "roster_conflict",
        "mate_saved_fact",
        "mate_renamed",
        "mate_rebound",
        "pending",
        "backup",
        "receipt",
        "source_owner",
        "policy",
        "bad_snapshot",
    ],
)
def test_refusal_preserves_provisioned_home(tmp_path, monkeypatch, reason):
    from kiro_crew.config.loader_document import update_config_locked
    from kiro_crew.memory_cloud_sync import cloud, control, launch_empty, launch_sources
    from kiro_crew.memory_cloud_sync.restore_snapshot import InvalidSnapshot
    from kiro_crew.vector_memory import VectorMemoryStore

    box = Box(tmp_path, monkeypatch, register=False, import_roster=not reason.startswith("mate_"))
    home = box.home
    if reason in ("saved_fact", "backup"):
        db = (
            home / "memory.db"
            if reason == "saved_fact"
            else next((home / "backups").glob("memory.*.db"))
        )
        store = VectorMemoryStore(db_path=db)
        store.init()
        try:
            store.set_semantic("project.saved", "Keep this", 1.0, "user_explicit")
        finally:
            store.close()
    elif reason.startswith("mate_"):
        from kiro_crew.vector_memory import open_member_database

        row = json.loads((home / "config.json").read_bytes())["agents"]["mate"]
        store_id = row["memory_store"]
        if reason == "mate_saved_fact":
            store = open_member_database(
                home / "memory_stores" / store_id / "memory.db",
                member_id=row["member_id"],
                store_id=store_id,
            )
            try:
                store.set_semantic("project.saved", "Keep this", 1.0, "user_explicit")
            finally:
                store.close()
        else:

            def edit(data):
                if reason == "mate_renamed":
                    data["agents"]["renamed"] = data["agents"].pop("mate")
                else:
                    data["agents"]["mate"]["workspace"] = "default"
                return data

            update_config_locked(mutate=edit)
    elif reason == "roster_conflict":

        def conflicting(data):
            data["agents"]["default"]["member_id"] = "alice"
            return data

        update_config_locked(mutate=conflicting)
    elif reason == "prior_layout":
        (home / "memory-generation/active").mkdir(parents=True)
    elif reason == "private_store":
        (home / "memory_stores/member-existing").mkdir(parents=True)
    elif reason == "pending":
        (home / "backups/pending-v1-restore.json").write_text("{}")
    elif reason == "receipt":
        directory = home / "memory_cloud_sync"
        directory.mkdir(exist_ok=True)
        (directory / launch_empty.RECEIPT).write_text("{}")
    elif reason == "source_owner":
        box.remote.registrations[SOURCE] = "b" * 64
    elif reason == "policy":
        monkeypatch.setattr(control, "policy_forbids", lambda **_: True)
    else:
        box.remote.data = b'{"invalid":true}\n'
    before = _manifest(home)
    expected = {
        "source_owner": cloud.CloudError,
        "policy": ValueError,
        "bad_snapshot": InvalidSnapshot,
    }.get(reason, launch_sources.LoadRefused)
    with pytest.raises(expected):
        box.install(monkeypatch)
    assert _manifest(home) == before
    assert box.remote.downloads == int(reason == "bad_snapshot")
    assert not list(home.parent.glob(".crew-import-*"))


@pytest.mark.parametrize(
    "step",
    ["_install_stores", "_clear_indexes", "_replace_sync", "_write_config", "receipt", "read_back"],
)
def test_partial_install_never_succeeds(tmp_path, monkeypatch, step):
    from kiro_crew import atomic_write
    from kiro_crew.memory_cloud_sync import launch_import

    box = Box(tmp_path, monkeypatch, register=False)

    def interrupt(*args, **kwargs):
        raise OSError("synthetic interrupt")

    if step == "receipt":
        original = atomic_write.atomic_write

        def fail_receipt(path, *args, **kwargs):
            if Path(path).name == "launch-import.json":
                interrupt()
            return original(path, *args, **kwargs)

        monkeypatch.setattr(atomic_write, "atomic_write", fail_receipt)
    elif step == "read_back":
        digest = launch_import._digest

        def read_back(path):
            if path.is_relative_to(box.home):
                interrupt()
            return digest(path)

        monkeypatch.setattr(launch_import, "_digest", read_back)
    else:
        monkeypatch.setattr(launch_import, step, interrupt)
    with pytest.raises(OSError, match="synthetic interrupt"):
        box.install(monkeypatch)
    assert not list(box.home.parent.glob(".crew-import-*"))


def test_member_hot_backup_inspection(tmp_path, monkeypatch):
    from member_memory_helpers import forget_declared_stores, write_member_home

    from kiro_crew import memory_backup
    from kiro_crew.memory_cloud_sync import launch_empty, launch_sources
    from kiro_crew.vector_memory import open_member_database

    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    write_member_home(tmp_path, "alice")
    forget_declared_stores(monkeypatch)
    path = tmp_path / "memory_stores/member-alice/memory.db"
    backup = memory_backup.backup_store(path)
    assert backup and backup.suffix == ".zip"
    scratch = tmp_path / "inspect"
    scratch.mkdir(mode=0o700)
    launch_empty._member_backups(backup.parent.parent, scratch)
    store = open_member_database(path, member_id="alice", store_id="member-alice")
    try:
        store.set_semantic("project.saved", "Keep this", 1.0, "user_explicit")
    finally:
        store.close()
    assert memory_backup.backup_store(path)
    scratch2 = tmp_path / "inspect-again"
    scratch2.mkdir(mode=0o700)
    with pytest.raises(launch_sources.LoadRefused):
        launch_empty._member_backups(backup.parent.parent, scratch2)
