"""Pins for the written switch-off exceptions of the runtime fabric.

Each test goes red when its exception widens: S2 (the eight stored fabric setting
keys), S5 (the one environment variable an off gateway hands its children), S6 (the
private names that moved out of their old modules) and the in-flight report a server
declares only together with offloaded calls, and S12 (the names the agent_sdk sharing
module answers), and S16 (at a depth-1 checkout of CI's merge (macOS), what needs
main's side is not judged there: the G4 rows main moved, and a pin of main's value that
does not match; the depth-2 jobs judge them). Only ``test_s6_the_rows_are_every_private_name_main_binds_and_the_tree_lacks``
reads main's source, at ``MAIN_BASE``; it skips, naming MAIN_BASE, when this clone lacks
that commit (CI's depth-2 merge holds it only while it is main's tip).
"""

from __future__ import annotations

import ast
import importlib
import importlib.util
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

REPO = Path(__file__).resolve().parent.parent

# ── S2: the eight stored fabric setting keys ──

#: The ruled eight (conductor, ledger 15:50 and 15:53 PST Dec 14).
FABRIC_KEYS = frozenset(
    {
        "agent.chat_runtime_sharing_isolate_people",
        "agent.learned_throttle_cap",
        "agent.workflow_default_width",
        "dashboard.session_create_rate",
        "memory.consolidate_dispatched_workers",
        "resource_limits.background_cpu_weight",
        "work_ledger.auto_resume",
        "work_ledger.auto_resume_tries",
    }
)

#: An ordinary stored value for each of the eight, none equal to its default.
STORED = {
    "agent": {
        "chat_runtime_sharing_isolate_people": True,
        "learned_throttle_cap": False,
        "workflow_default_width": 3,
    },
    "dashboard": {"session_create_rate": 7},
    "memory": {"consolidate_dispatched_workers": True},
    "resource_limits": {"background_cpu_weight": 40},
    "work_ledger": {"auto_resume": False, "auto_resume_tries": 2},
}

#: A document main writes: main's own save keeps ``agent.model``.
MAIN_DOCUMENT = {"agent": {"model": "auto"}}


def _off(monkeypatch) -> None:
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")


def _save_off(monkeypatch, tmp_path: Path, name: str, document: dict) -> dict:
    """Load *document* from a fresh data home and save it, with the fabric off."""
    from kiro_crew.config.loader_config import KiroCrewConfig, config_path

    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / name))
    path = config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(document), encoding="utf-8")
    KiroCrewConfig.load().save()
    saved = json.loads(path.read_text(encoding="utf-8"))
    saved.pop("meta", None)  # the build and the time of the write
    return saved


def _paths(document: dict) -> set[str]:
    return {f"{s}.{k}" for s, block in document.items() if isinstance(block, dict) for k in block}


def test_s2_the_fabric_keys_are_exactly_the_ruled_eight(monkeypatch):
    _off(monkeypatch)
    from kiro_crew.config import resolution
    from kiro_crew.config.schema import SCHEMA_REGISTRY, served

    assert {f"{s}.{k}" for s, k in resolution._FABRIC_FIELDS} == FABRIC_KEYS
    assert len(resolution._FABRIC_FIELDS) == len(FABRIC_KEYS)
    hidden = {entry.path for entry in SCHEMA_REGISTRY if not served(entry.path)}
    assert hidden == FABRIC_KEYS


def test_s2_off_a_main_document_saves_without_the_eight(monkeypatch, tmp_path):
    """Main never wrote the eight, so an off save of a main document holds none."""
    _off(monkeypatch)
    saved = _save_off(monkeypatch, tmp_path, "main", MAIN_DOCUMENT)
    assert not _paths(saved) & FABRIC_KEYS
    assert saved["agent"]["model"] == "auto"
    again = _save_off(monkeypatch, tmp_path, "again", saved)
    assert json.dumps(again, sort_keys=True) == json.dumps(saved, sort_keys=True)


def test_s2_off_the_stored_eight_are_kept_and_change_nothing_else(monkeypatch, tmp_path):
    """The off save of a document holding the eight is the main document's save plus
    exactly those eight keys at their stored values, byte for byte otherwise."""
    _off(monkeypatch)
    plain = _save_off(monkeypatch, tmp_path, "plain", MAIN_DOCUMENT)
    document = json.loads(json.dumps(MAIN_DOCUMENT))
    for section, keys in STORED.items():
        document.setdefault(section, {}).update(keys)
    kept = _save_off(monkeypatch, tmp_path, "kept", document)
    for section, keys in STORED.items():
        for key, value in keys.items():
            assert kept[section][key] == value, f"{section}.{key}"
    assert _paths(kept) - _paths(plain) == FABRIC_KEYS
    for section, keys in STORED.items():
        for key in keys:
            del kept[section][key]
    assert json.dumps(kept, sort_keys=True) == json.dumps(plain, sort_keys=True)


# ── S5: one variable in the gateway's environment and its children ──

ENV = "KIROCREW_RUNTIME_FABRIC"


def _child_envs() -> dict[str, dict[str, str]]:
    """The environments the gateway builds for the children it starts."""
    from kiro_crew.cron_script_child_env import _clean_cron_env
    from kiro_crew.mcp_gateway.manager import _scrub_sensitive_env
    from kiro_crew.sandbox_spawn import scrub_agent_subprocess_env, scrub_env

    return {
        "process": dict(os.environ),
        "engine": scrub_agent_subprocess_env(),
        "scrub_env": scrub_env(),
        "mcp_daemon": _scrub_sensitive_env(dict(os.environ)),
        "cron": _clean_cron_env(),
    }


def _diff(before: dict[str, str], after: dict[str, str]) -> dict[str, object]:
    keys = set(before) | set(after)
    return {k: (before.get(k), after.get(k)) for k in keys if before.get(k) != after.get(k)}


def test_s5_off_the_gateway_hands_its_children_exactly_one_variable(monkeypatch):
    from kiro_crew.edition_locks import freeze_runtime_fabric

    monkeypatch.delenv(ENV, raising=False)  # the gateway's start: nothing frozen yet
    before = _child_envs()
    stored_off = SimpleNamespace(dashboard=SimpleNamespace(feature_previews={}))
    assert freeze_runtime_fabric(stored_off) is False
    after = _child_envs()
    for child in before:
        assert _diff(before[child], after[child]) == {ENV: (None, "0")}, child


def test_s5_the_gateway_freezes_the_switch_through_that_one_call():
    from kiro_crew.slack.gateway_runtime import process_entry

    tree = ast.parse(Path(process_entry.__file__).read_text(encoding="utf-8"))
    run = next(
        n for n in ast.walk(tree) if isinstance(n, ast.AsyncFunctionDef) and n.name == "run_gateway"
    )
    calls = [ast.unparse(c.func) for c in ast.walk(run) if isinstance(c, ast.Call)]
    assert calls.count("freeze_runtime_fabric") == 1
    assert not any("environ" in ast.unparse(n) for n in ast.walk(run) if isinstance(n, ast.Assign))


# ── S6: private names their old modules do not bind ──

MOVED = REPO / "test" / "runtime_fabric_moved_names.tsv"
SCANNED = ("src", "scripts", "docs", "test")


def _rows() -> list[tuple[str, str, str, str]]:
    """(old module, name, new home, kind): kind is moved, renamed or import-dropped."""
    rows = []
    for line in MOVED.read_text(encoding="utf-8").splitlines():
        if line and not line.startswith("#"):
            old, name, home, kind = line.split("\t")
            rows.append((old, name, home, kind))
    return rows


def _moved_rows() -> list[tuple[str, str, str]]:
    """The rows with a new home: moved and renamed."""
    return [(o, n, h) for o, n, h, k in _rows() if k != "import-dropped"]


def test_s6_the_data_file_holds_one_row_per_name():
    rows = _rows()
    assert len(rows) == 111
    assert len({(old, name) for old, name, _, _ in rows}) == len(rows)
    assert {kind for *_, kind in rows} <= {"moved", "renamed", "import-dropped"}
    assert all((home == "-") == (kind == "import-dropped") for _, _, home, kind in rows)


def test_s6_an_import_dropped_name_is_not_bound_by_its_old_module():
    for old, name, _, kind in _rows():
        if kind == "import-dropped":
            assert name not in vars(importlib.import_module(f"kiro_crew.{old}")), f"{old}:{name}"


def _module_names(source: str) -> set[str]:
    """Names a module binds at its top level when it runs (not under TYPE_CHECKING)."""
    out: set[str] = set()

    def walk(body: list[ast.stmt]) -> None:
        for node in body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                out.add(node.name)
            elif isinstance(node, ast.Assign):
                out.update(
                    n.id for t in node.targets for n in ast.walk(t) if isinstance(n, ast.Name)
                )
            elif isinstance(node, (ast.AnnAssign, ast.AugAssign)) and isinstance(
                node.target, ast.Name
            ):
                out.add(node.target.id)
            elif isinstance(node, (ast.Import, ast.ImportFrom)):
                out.update(a.asname or a.name.split(".")[0] for a in node.names if a.name != "*")
            elif _is_type_checking(node):
                walk(node.orelse)
            elif isinstance(node, (ast.If, ast.Try)):
                walk(node.body)
                walk(node.orelse)
                for handler in getattr(node, "handlers", []):
                    walk(handler.body)
                walk(getattr(node, "finalbody", []))

    walk(ast.parse(source).body)
    return out


def _main_guard() -> SimpleNamespace:
    path = REPO / "test" / "runtime_fabric_guard_data.py"
    base = re.search(r'^MAIN_BASE = "(\w+)"', path.read_text(encoding="utf-8"), re.M)
    assert base is not None
    spec = importlib.util.spec_from_file_location(
        "rf_switch_guards_settings", REPO / "scripts" / "rf_switch_guards_settings.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return SimpleNamespace(
        base=base.group(1), present=module.main_present, missing=module.main_missing
    )


def test_s6_the_rows_are_every_name_main_binds_and_the_tree_lacks():
    """Per module, every top-level name main binds at MAIN_BASE (def, class, assignment,
    import; public and private) that the tree's same module neither binds nor answers
    (a mirror facade's ``__getattr__`` answers its owners' names): exactly the data
    file's rows, so one more goes red."""
    main = _main_guard()
    if not main.present(main.base, REPO):
        pytest.skip(main.missing(main.base))
    env = {**os.environ, "GIT_NO_LAZY_FETCH": "1"}
    changed = (
        subprocess.run(
            ["git", "-C", str(REPO), "diff", "--name-only", "-z", main.base, "--", "src/kiro_crew"],
            capture_output=True,
            env=env,
            check=True,
            timeout=FALLBACK_TIMEOUT_SECS,
        )
        .stdout.decode()
        .split("\0")
    )
    on_main = set(
        _git_text("ls-tree", "-r", "-z", "--name-only", main.base, "--", "src").split("\0")
    )
    paths = [p for p in changed if p.endswith(".py") and (REPO / p).is_file() and p in on_main]
    batch = subprocess.run(
        ["git", "-C", str(REPO), "cat-file", "--batch"],
        input="".join(f"{main.base}:{p}\n" for p in paths).encode(),
        capture_output=True,
        env=env,
        check=True,
        timeout=FALLBACK_TIMEOUT_SECS,
    ).stdout
    found: set[tuple[str, str]] = set()
    for path in paths:
        header, _, batch = batch.partition(b"\n")
        # Main lists the file, so a ` missing` blob is an unfetched object, never "main
        # does not have it": fail rather than drop the module.
        assert not header.endswith(b" missing"), f"{main.base}:{path} is listed but missing"
        size = int(header.split()[2])
        body, batch = batch[:size].decode("utf-8", "replace"), batch[size + 1 :]
        module = path[len("src/kiro_crew/") : -3].replace("/", ".").removesuffix(".__init__")
        here = _module_names((REPO / path).read_text(encoding="utf-8"))
        found |= {(module, n) for n in _module_names(body) - here}
    found = {(m, n) for m, n in found if not hasattr(importlib.import_module(f"kiro_crew.{m}"), n)}
    rows = {(old, name) for old, name, _, _ in _rows()}
    assert sorted(found - rows) == [] and sorted(rows - found) == []


@pytest.mark.parametrize("old,name,home", _moved_rows(), ids=lambda v: str(v))
def test_s6_the_new_home_binds_the_name(old, name, home):
    module, _, attr = home.partition(":")
    target = importlib.import_module(f"kiro_crew.{module}")
    if attr:
        assert hasattr(target, attr), home
    assert name not in vars(importlib.import_module(f"kiro_crew.{old}")), f"{old}:{name}"


def _is_type_checking(node: ast.AST) -> bool:
    return isinstance(node, ast.If) and ast.unparse(node.test) in {
        "TYPE_CHECKING",
        "typing.TYPE_CHECKING",
    }


def _imports(tree: ast.AST, package: list[str] | None):
    """Each ``from <module> import <name>`` that runs, as (line, module, name)."""
    skip: set[int] = set()
    for node in ast.walk(tree):
        if _is_type_checking(node):
            skip.update(id(inner) for stmt in node.body for inner in ast.walk(stmt))
    for node in ast.walk(tree):
        if not isinstance(node, ast.ImportFrom) or id(node) in skip:
            continue
        module = node.module or ""
        if node.level:
            if package is None:
                continue
            base = package[: len(package) - (node.level - 1)]
            module = ".".join(base + ([node.module] if node.module else []))
        for alias in node.names:
            yield node.lineno, module, alias.name


def _python_blocks(markdown: str) -> list[str]:
    return re.findall(r"```(?:python|py)\n(.*?)```", markdown, flags=re.S)


def test_s6_nothing_imports_a_moved_name_from_its_old_module():
    """A ``from`` import that runs, a dotted ``kiro_crew.<old>.<name>`` (a patch
    target), or such an import in a doc's Python block. An import under
    ``TYPE_CHECKING`` never runs, so it is not one."""
    by_old: dict[str, set[str]] = {}
    for old, name, _, _ in _rows():
        by_old.setdefault(f"kiro_crew.{old}", set()).add(name)
    leaves = {old.rsplit(".", 1)[-1]: old for old in by_old}
    dotted = re.compile(
        "|".join(rf"\b{re.escape(o)}\.{re.escape(n)}\b" for o, ns in by_old.items() for n in ns)
    )
    found: list[str] = []
    for top in SCANNED:
        for path in sorted((REPO / top).rglob("*")):
            if path.suffix not in {".py", ".md"} or not path.is_file():
                continue
            text = path.read_text(encoding="utf-8", errors="replace")
            rel = path.relative_to(REPO)
            words = set(re.findall(r"\w+", text))
            if not any(leaf in words and by_old[old] & words for leaf, old in leaves.items()):
                continue
            found += [f"{rel}: {m.group(0)}" for m in dotted.finditer(text)]
            package = None
            if rel.parts[0] == "src" and path.suffix == ".py":
                package = list(rel.relative_to("src").with_suffix("").parts)[:-1]
            sources = [text] if path.suffix == ".py" else _python_blocks(text)
            for source in sources:
                try:
                    tree = ast.parse(source)
                except SyntaxError:
                    continue
                for line, module, name in _imports(tree, package):
                    if name in by_old.get(module, ()):
                        found.append(f"{rel}:{line}: from {module} import {name}")
    assert found == []


# ── S12: the names the agent_sdk sharing module answers that main's module lacks ──


def test_s12_the_agent_sdk_sharing_module_answers_exactly_the_ruled_seven():
    from kiro_crew.agent_sdk import chat_runtime_sharing

    assert set(chat_runtime_sharing._OWNED) == {
        "SHARING_ON_BY_DEFAULT",
        "chat_runtime_sharing_harness_enabled",
        "last_kas_ready",
        "chat_sharing_ineligible_reason",
        "KAS_PER_SESSION_FIELDS",
        "share_principal_of",
        "SHAREABLE_ORIGINS_POOLED",
    }


# ── The in-flight report rests on offloaded calls (Guard 4 row
#    mcp_shared_listing:StdioServer.inflight) ──

_DECLARERS = {"StdioServer", "run_mcp_stdio_loop"}


def _value(node: ast.AST | None) -> str | None:
    return None if node is None else ast.unparse(node)


def test_every_server_that_reports_inflight_offloads_its_calls():
    declared: list[str] = []
    wrong: list[str] = []
    for path in sorted((REPO / "src" / "kiro_crew").rglob("*.py")):
        text = path.read_text(encoding="utf-8")
        if "reports_inflight" not in text:
            continue
        rel = path.relative_to(REPO)
        for node in ast.walk(ast.parse(text)):
            pairs: dict[str, ast.AST] = {}
            literal_only = isinstance(node, ast.Dict)
            if isinstance(node, ast.Call):
                func = _value(node.func) or ""
                if func.rsplit(".", 1)[-1] not in _DECLARERS:
                    continue
                pairs = {k.arg: k.value for k in node.keywords if k.arg}
            elif isinstance(node, ast.Dict):
                pairs = {
                    k.value: v
                    for k, v in zip(node.keys, node.values)
                    if isinstance(k, ast.Constant) and isinstance(k.value, str)
                }
            inflight = pairs.get("reports_inflight")
            if inflight is None or _value(inflight) == "False":
                continue
            if literal_only and _value(inflight) != "True":
                continue  # a listing that reports a server's answer, not a declaration
            declared.append(f"{rel}:{node.lineno}")
            if _value(pairs.get("offload_calls")) != "True":
                wrong.append(f"{rel}:{node.lineno}")
    assert len(declared) >= 9, declared
    assert wrong == []


# ── S7-S13: what an exception's off path reads outside its pinned function body ──
# A Guard 4 row holds one function's off projection. These pin the module constants it
# reads, the attributes other functions write for it, and the lock S8 adds.

#: (exception, module, function) whose pinned body is the exception's off path.
CLASS_BODIES = (
    ("S7", "mcp_gateway.daemon.cli", "_build_argparser"),
    ("S7", "mcp_gateway.daemon.cli", "_amain"),
    ("S8", "mcp_shared_policy", "_resolve_tool_policy"),
    ("S9", "dashboard.chat_turn.turn_admission", "_turn_admit"),
    ("S9", "dashboard.chat_turn.live_session_settle", "_settle_live_session"),
    ("S9", "turn_timing", "mark"),
    ("S10", "crew_log.session_tree", "SessionTree._records_with_fault"),
    ("S11", "acp.harness.kas", "KasHarness.session_extras"),
    ("S11", "acp.harness.kas_spec_projection", "withheld_servers"),
    ("S11", "acp.kas_agents", "_project_tools"),
    ("S12", "agent_sdk.chat_runtime_sharing", "__getattr__"),
    ("S13", "acp.runtime_session_registry", "evict_session"),
    ("S13", "acp.session_handle_turn", "_run_turn"),
    ("S13", "acp.session_handle_updates", "_handle_update_frame"),
    ("S13", "acp.runtime_session_create", "_finish_create_session"),
    ("S13", "acp.runtime_session_create", "create_session"),
    ("S13", "acp.runtime_session_load", "_wait_managed_mcp"),
    ("S13", "turn_timing", "phase"),
)


def _top_values(source: str) -> dict[str, str]:
    out = {}
    for node in ast.parse(source).body:
        target = node.target if isinstance(node, ast.AnnAssign) else None
        if isinstance(node, ast.Assign) and len(node.targets) == 1:
            target = node.targets[0]
        if isinstance(target, ast.Name) and node.value is not None:
            out[target.id] = ast.unparse(node.value)
    return out


def _function(source: str, qual: str) -> ast.AST:
    body: list[ast.stmt] = ast.parse(source).body
    for part in qual.split("."):
        node = next(n for n in body if getattr(n, "name", None) == part)
        body = node.body  # type: ignore[attr-defined]
    return node


def _git_text(*args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(REPO), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env={**os.environ, "GIT_NO_LAZY_FETCH": "1"},
        check=True,
        timeout=FALLBACK_TIMEOUT_SECS,
    ).stdout


def _module_path(module: str, base: str) -> str | None:
    """*module*'s file at *base* (``x.py`` or ``x/__init__.py``), None when main lacks it."""
    stem = f"src/{module.replace('.', '/')}"
    listed = _git_text("ls-tree", "--name-only", base, "--", f"{stem}.py", f"{stem}/__init__.py")
    return listed.split("\n")[0] or None


@pytest.mark.parametrize("exception,module,qual", CLASS_BODIES)
def test_a_constant_an_exception_reads_has_mains_value(exception, module, qual):
    """Every top-level assignment the function names that main's module also makes has
    main's value, and so has every upper-case name it imports from another module of the
    package (compared in that module); a name main lacks is the exception's own (pinned
    below or by its row)."""
    main = _main_guard()
    if not main.present(main.base, REPO):
        pytest.skip(main.missing(main.base))
    path = f"src/kiro_crew/{module.replace('.', '/')}.py"
    source = (REPO / path).read_text(encoding="utf-8")
    fn = _function(source, qual)
    named = {n.id for n in ast.walk(fn) if isinstance(n, ast.Name)}
    pairs = [(path, named)]
    for node in [*ast.parse(source).body, *ast.walk(fn)]:
        if isinstance(node, ast.ImportFrom) and (node.module or "").startswith("kiro_crew"):
            names = {
                a.name for a in node.names if (a.asname or a.name) in named and a.name.isupper()
            }
            there = _module_path(node.module or "", main.base) if names else None
            if there and (REPO / there).is_file():
                pairs.append((there, names))
    for where, names in pairs:
        ours = _top_values((REPO / where).read_text(encoding="utf-8"))
        mains = _top_values(_git_text("show", f"{main.base}:{where}"))
        both = names & set(ours) & set(mains)
        assert {k: ours[k] for k in both} == {k: mains[k] for k in both}, (exception, where)


def _namers(attr: str) -> set[tuple[str, str]]:
    """Every (module, function) that names *attr*: an attribute, a keyword, or a
    getattr/setattr string."""
    found: set[tuple[str, str]] = set()
    for path in sorted((REPO / "src" / "kiro_crew").rglob("*.py")):
        text = path.read_text(encoding="utf-8")
        if attr not in text:
            continue
        tree = ast.parse(text)
        parents = {c: n for n in ast.walk(tree) for c in ast.iter_child_nodes(n)}
        module = ".".join(path.relative_to(REPO / "src").with_suffix("").parts)
        for node in ast.walk(tree):
            hit = (
                (isinstance(node, ast.Attribute) and node.attr == attr)
                or (isinstance(node, ast.Name) and node.id == attr)
                or (isinstance(node, ast.keyword) and node.arg == attr)
                or (
                    isinstance(node, ast.Constant)
                    and node.value == attr
                    and isinstance(parents.get(node), ast.Call)
                )
            )
            if not hit:
                continue
            chain, cur = [], parents.get(node)
            while cur is not None:
                if isinstance(cur, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                    chain.append(cur.name)
                cur = parents.get(cur)
            found.add((module.removesuffix(".__init__"), ".".join(reversed(chain))))
    return found


_SP = "kiro_crew.crew_log.session_tree_projection"
_SEED = "kiro_crew.crew_log.session_tree_projection_seed"
_ST = "kiro_crew.crew_log.session_tree"
_H = "kiro_crew.acp."

#: State written off and read only on (S7, S10, S13): every function that names it.
NAMERS = {
    "http_listen_fd": {  # S7
        ("kiro_crew.mcp_gateway.daemon.cli", "_amain"),
        ("kiro_crew.mcp_gateway.gatewayd", "run_gatewayd"),
        ("kiro_crew.mcp_gateway.gatewayd_fabric", "start_front"),
    },
    "spare_evicted": {  # S10
        (_ST, "SessionTree.__init__"),
        (_ST, "SessionTree._records_with_fault"),
        (_ST, "_ScanFaults"),
        (_SEED, "_replay_tail"),
        (_SEED, "_seed_inner"),
    },
    "_spare_evicted": {  # S13
        (_SP, "SessionTreeProjection.__init__"),
        (_SP, "SessionTreeProjection._reconcile_spawned"),
        (_SP, "SessionTreeProjection.forget"),
        (_SEED, "_install_seed_locked"),
        (_SEED, "_seed_inner"),
        (_SEED, "ensure_seeded"),
        ("kiro_crew.crew_log.spawn_eviction_fabric", "evict_spawned"),
    },
    "_spawns_cut": {
        (_SP, "SessionTreeProjection.__init__"),
        (_SP, "SessionTreeProjection._reconcile_spawned"),
        (_SP, "SessionTreeProjection.reading"),
        (_SEED, "_seed_inner"),
        (_SEED, "ensure_seeded"),
        ("kiro_crew.crew_log.spawn_eviction_fabric", "evict_spawned"),
    },
    "_spawns_hidden": {
        (_SP, "SessionTreeProjection.__init__"),
        (_SP, "SessionTreeProjection.forget"),
        (_SP, "SessionTreeProjection.reading"),
        (_SEED, "_install_seed_locked"),
        (_SEED, "_seed_inner"),
        (_SEED, "ensure_seeded"),
    },
    "_closes_in_flight": {
        (_H + "runtime_class", "AcpRuntime.__init__"),
        (_H + "runtime_session_registry", "_set_close_in_flight"),
        (_H + "runtime_session_registry", "settled_unconfirmed_teardowns"),
        # A module-level registry of the same name, not the runtime's attribute.
        ("kiro_crew.dashboard.snapshot_commit", ""),
        ("kiro_crew.dashboard.snapshot_commit", "close_in_flight"),
        ("kiro_crew.dashboard.snapshot_commit", "slots_with_a_close_in_flight"),
    },
    "_park_state": {
        (_H + "fabric_session_handle_dispatch", "DispatchFabric.model_writing"),
        (_H + "session_handle_class", "AcpSessionHandle.__init__"),
        (_H + "session_handle_updates", "_note_park"),
        (_H + "turn_park", "note_park_state"),
    },
    "_native_child_call_subtask": {
        (_H + "session_handle_class", "AcpSessionHandle.__init__"),
        (_H + "session_handle_native_children", "kas_asking_subagent"),
        (_H + "session_handle_turn", "_run_turn"),
        (_H + "session_handle_updates", "_handle_update_frame"),
    },
}


@pytest.mark.parametrize("attr", sorted(NAMERS))
def test_state_written_off_is_named_by_exactly_the_reviewed_functions(attr):
    assert _namers(attr) == NAMERS[attr]


def test_s8_the_policy_cache_lock_is_one_plain_lock():
    import threading

    from kiro_crew import mcp_shared_policy

    assert type(mcp_shared_policy._policy_cache_lock) is type(threading.Lock())
    tree = ast.parse((REPO / "src/kiro_crew/mcp_shared_policy.py").read_text(encoding="utf-8"))
    locks = {  # every lock the module makes, at any depth: the ruled one only
        ast.unparse(n.targets[0]) if isinstance(n, ast.Assign) else ast.unparse(n.target)
        for n in ast.walk(tree)
        if isinstance(n, (ast.Assign, ast.AnnAssign))
        and isinstance(n.value, ast.Call)
        and ast.unparse(n.value.func).rsplit(".", 1)[-1] in {"Lock", "RLock"}
    }
    assert locks == {"_policy_cache_lock"}
    assert _namers("_policy_cache_lock") == {
        ("kiro_crew.mcp_shared_policy", ""),
        ("kiro_crew.mcp_shared_policy", "_drop_retired"),
        ("kiro_crew.mcp_shared_policy", "_resolve_tool_policy"),
    }


# ── S14: execution-context MCP baggage ──

#: The three record keys main's ``execution_from_record`` never reads.
S14_KEYS = ("mcp_selection", "mcp_granted", "mcp_bare")

#: main 4cf7f525a0e's ``ExecutionContext`` fields, in order, and ``to_record()`` of
#: :data:`S14_RECORD`: read by running main's execution_context.py on that record with
#: the switch off (``git archive 4cf7f525a0e src``, fresh interpreter, temp home).
S14_MAIN_FIELDS = (
    "member_id",
    "store",
    "selection_kind",
    "template_id",
    "memory_mode",
    "app",
    "selection_name",
    "selection_revision",
)
S14_RECORD = {
    "app": "",
    "member_id": None,
    "memory_mode": "persistent",
    "selection_kind": "template",
    "selection_name": "",
    "selection_revision": "",
    "store": {"member_id": None, "store_id": "default"},
    "template_id": "kiro_default",
}


def _s14_read(payload):
    from kiro_crew.execution_context import EXECUTION_CONTEXT_KEY, execution_from_record

    return execution_from_record({EXECUTION_CONTEXT_KEY: payload})


def test_s14_a_record_without_the_three_keys_reads_and_writes_as_mains(monkeypatch):
    from dataclasses import fields

    from kiro_crew.execution_context import ExecutionContext

    monkeypatch.setenv(ENV, "0")
    assert _s14_read(dict(S14_RECORD)).to_record() == S14_RECORD
    assert tuple(f.name for f in fields(ExecutionContext)) == S14_MAIN_FIELDS + S14_KEYS


def test_s14_well_formed_values_load_off_and_are_baggage(monkeypatch):
    """Off they load, equality and hash ignore them, and a record round trip keeps
    exactly these three keys and no other key main does not write."""
    monkeypatch.setenv(ENV, "0")
    carried = {**S14_RECORD, "mcp_selection": ["a"], "mcp_granted": ["b"], "mcp_bare": True}
    with_three, plain = _s14_read(dict(carried)), _s14_read(dict(S14_RECORD))
    assert with_three == plain and hash(with_three) == hash(plain)
    out = with_three.to_record()
    assert out == carried and set(out) - set(S14_RECORD) == set(S14_KEYS)


@pytest.mark.parametrize(
    "key,bad", [("mcp_selection", "x"), ("mcp_granted", [1]), ("mcp_bare", "yes")]
)
def test_s14_a_wrong_typed_value_of_the_three_raises_off(monkeypatch, key, bad):
    from kiro_crew.memory_stores import UnknownMemoryStore

    monkeypatch.setenv(ENV, "0")
    with pytest.raises(UnknownMemoryStore, match="invalid MCP selection|malformed execution"):
        _s14_read({**S14_RECORD, key: bad})


def test_s14_only_the_three_keys_add_a_raise_beyond_mains_checks():
    """main 4cf7f525a0e raises 4 times in ``__post_init__`` and 4 in
    ``execution_from_record``; ours adds exactly the two MCP-selection checks."""
    tree = ast.parse((REPO / "src/kiro_crew/execution_context.py").read_text(encoding="utf-8"))
    post = _function(ast.unparse(tree), "ExecutionContext.__post_init__")
    reader = [
        n
        for n in tree.body
        if isinstance(n, ast.FunctionDef)
        and n.name == "execution_from_record"
        and not n.decorator_list
    ]
    raises = [sum(isinstance(x, ast.Raise) for x in ast.walk(n)) for n in (post, *reader)]
    assert raises == [6, 4]
    names = {ast.unparse(x) for x in ast.walk(post) if isinstance(x, ast.Attribute)}
    assert {"self.mcp_selection", "self.mcp_granted", "self.mcp_bare"} <= names


# ── Unseen: providers.acp_turns:watch_agent_turns (unread-rows-2.md row 69) ──


def test_watch_agent_turns_off_answers_false_and_opens_no_turn(monkeypatch):
    """Off, a KAS chat on the shared runtime has main's SessionFrameQueue: the answer is
    False as on main and nothing is registered on the handle; the callback is only held
    on the provider (the written unseen difference)."""
    from session_handle_helpers import bare_session_handle

    from kiro_crew.acp.session_frame_queue import SessionFrameQueue
    from kiro_crew.acp.session_provider import AcpSessionProvider
    from kiro_crew.providers.acp_turns import watch_agent_turns

    monkeypatch.setenv(ENV, "0")
    client = object.__new__(AcpSessionProvider)
    client._runtime = SimpleNamespace(acp_backend="kas")
    handle = bare_session_handle(_queue=SessionFrameQueue())
    client._handle = handle
    calls: list[int] = []

    def callback() -> None:
        calls.append(1)

    assert watch_agent_turns(SimpleNamespace(_client=client), callback) is False
    assert getattr(handle, "_on_agent_turn", None) is None and calls == []
    assert client._agent_turn_callback is callback


# ── S15: helper memory off (ruled 02:57 PST Dec 15) ──

#: The pure line-cap splits a helper may load off beyond main's set: each holds names
#: main's parent module held, byte-equal by ``ast.dump`` (int-helper-mem-handover.md §2).
HELPER_SPLITS = frozenset(
    {
        "kiro_crew.config.sections_agent_permissions",
        "kiro_crew.mcp_shared_dispatch_requests",
        "kiro_crew.mcp_shared_dispatch_wake",
        "kiro_crew.sandbox_slice_reclaim",
        "kiro_crew.runtime_ownership_leases",
        "kiro_crew.crew_log.session_tree_cycles",
    }
)
HELPER_BASELINE = "test/mcp_helper_after_first_calls_baseline.json"


def test_s15_off_a_helper_loads_mains_modules_plus_only_the_ruled_splits():
    """Main's test_mcp_helper_after_first_calls_budget.py fails a helper that loads a
    module its baseline does not list. This pins how far our baseline may differ from
    main's at MAIN_BASE (read live, so a change on main moves both sides): lines added
    only for the ruled splits, and no fabric module (fabric_fields and fabric_texts
    included) listed for any helper."""
    main = _main_guard()
    if not main.present(main.base, REPO):
        pytest.skip(main.missing(main.base))
    ours = json.loads((REPO / HELPER_BASELINE).read_text(encoding="utf-8"))["servers"]
    mains = json.loads(_git_text("show", f"{main.base}:{HELPER_BASELINE}"))["servers"]
    added = sorted(
        f"{server}: {name}"
        for server, names in ours.items()
        for name in names
        if name not in set(mains.get(server, ())) and name not in HELPER_SPLITS
    )
    assert added == []
    fabric = sorted(
        f"{server}: {name}"
        for server, names in ours.items()
        for name in names
        if name.rsplit(".", 1)[-1].startswith("fabric") or name.endswith("_fabric")
    )
    assert fabric == []


# ── S16: at a depth-1 checkout of CI's merge (macOS) what needs main's side is not
#    judged there (the G4 rows main moved, and a pin of main's value that does not
#    match); the depth-2 jobs (Linux, Windows) judge them. The tests below pin the G4
#    half; the main-value pins are runtime_fabric_main_parent.py's callers ──


def _merge_guard():
    spec = importlib.util.spec_from_file_location(
        "rf_switch_guards_merge_s16", REPO / "scripts" / "rf_switch_guards_merge.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _git_in(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-c", "user.name=s16", "-c", "user.email=s16@example.invalid", *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        env={**os.environ, "GIT_NO_LAZY_FETCH": "1"},
        check=True,
        timeout=FALLBACK_TIMEOUT_SECS,
    ).stdout.strip()


@pytest.fixture
def s16_merge(tmp_path: Path) -> SimpleNamespace:
    """A repo whose ``merged`` branch is a merge (first parent ``main``) and whose
    ``single`` branch is not."""
    src = tmp_path / "src"
    src.mkdir()
    _git_in(src, "init", "-q", "-b", "main")
    for name in ("base", "main"):
        (src / f"{name}.txt").write_text(name, encoding="utf-8")
        _git_in(src, "add", f"{name}.txt")
        _git_in(src, "commit", "-q", "-m", name)
        if name == "base":
            _git_in(src, "branch", "ours")
    _git_in(src, "checkout", "-q", "ours")
    (src / "ours.txt").write_text("ours", encoding="utf-8")
    _git_in(src, "add", "ours.txt")
    _git_in(src, "commit", "-q", "-m", "ours")
    _git_in(src, "branch", "single")
    _git_in(src, "checkout", "-q", "main")
    _git_in(src, "merge", "-q", "--no-ff", "-m", "merge", "ours")
    _git_in(src, "branch", "merged")

    def clone(branch: str, depth: int | None) -> Path:
        dest = tmp_path / f"{branch}-{depth}"
        extra = ["--depth", str(depth)] if depth else []
        _git_in(tmp_path, "clone", "-q", *extra, "--branch", branch, src.as_uri(), str(dest))
        return dest

    return SimpleNamespace(clone=clone, plain=tmp_path)


def test_s16_only_a_depth_one_merge_without_its_first_parent_gives_a_reason(s16_merge):
    gm = _merge_guard()
    why = gm.merge_parent_missing(s16_merge.clone("merged", 1))
    assert why is not None and "depth 1" in why and sys.platform in why
    assert gm.merge_parent_missing(s16_merge.clone("merged", 2)) is None
    assert gm.merge_parent_missing(s16_merge.clone("merged", None)) is None
    assert gm.merge_parent_missing(s16_merge.clone("single", 1)) is None
    assert gm.merge_parent_missing(s16_merge.plain) is None  # not a repository: a git error


def test_s16_only_g4_drift_on_a_row_with_a_main_digest_is_set_aside():
    gm = _merge_guard()
    rows = {
        ("kiro_crew.m", "covered"): SimpleNamespace(main_digest="abc"),
        ("kiro_crew.m", "absolute"): SimpleNamespace(main_digest=""),
    }

    def finding(rule: str, fn: str) -> SimpleNamespace:
        return SimpleNamespace(rule=rule, detail=f"kiro_crew.m:{fn}: off projection x, pinned y")

    aside = finding("G4-drift", "covered")
    kept = [
        finding("G4-drift", "absolute"),
        finding("G4-stale", "covered"),
        finding("G4-not-main", "covered"),
        finding("G4-unpinned", "covered"),
        finding("G4-drift", "unknown"),
    ]
    assert gm.main_side_findings([aside, *kept], rows) == [aside]
