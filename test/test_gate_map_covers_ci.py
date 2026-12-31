"""``gate_map.json`` is pinned to CI: a gate mirrors a CI step, a CI check is not forgotten.

``pre_push_gate.py`` runs what the map says. A map that drifts from the workflows would
write a proof for checks CI has dropped, or leave out one CI has added. Three
pins keep it honest: every gate names CI text that is still in the workflow, every
script a gate runs exists, and every check script the workflows run is either a gate
or a ``ci_only`` entry with a reason.
"""

from __future__ import annotations

import ast
import json
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = (
    ROOT
    / "src"
    / "kiro_crew"
    / "builtin_skills"
    / "kirocrew-dev"
    / "kirocrew-prepare-pr"
    / "scripts"
)
WORKFLOWS = ROOT / ".github" / "workflows"
GATE_MAP = json.loads((SCRIPTS / "gate_map.json").read_text(encoding="utf-8"))

# The CI steps this map has to account for: the repository's own checks.
_CI_CHECK = re.compile(
    r"scripts/(?:check_[a-z_]+\.py|docs_lint\.py|docs-lint\.sh|verify_vendor_manifest\.py"
    r"|check-[a-z0-9-]+\.mjs)"
)


def _workflow_text() -> dict[str, str]:
    return {p.name: p.read_text(encoding="utf-8") for p in sorted(WORKFLOWS.glob("*.yml"))}


def _gate_ids() -> list[str]:
    return [g["id"] for g in GATE_MAP["gates"]]


def _commands(gate: dict) -> list[list[str]]:
    """Every command a gate can run: its self-test, its own, its per-file one."""
    commands = gate["cmd"] if isinstance(gate["cmd"][0], list) else [gate["cmd"]]
    if isinstance(gate.get("self_test"), list):
        commands = [*commands, gate["self_test"]]
    return [*commands, gate["files"]["cmd"]] if gate.get("files") else commands


def _tokens(gate: dict) -> list[str]:
    return [token for command in _commands(gate) for token in command]


def test_gate_ids_are_unique_and_never_also_ci_only() -> None:
    ids = _gate_ids() + [e["id"] for e in GATE_MAP["ci_only"]]
    assert len(ids) == len(set(ids))


@pytest.mark.parametrize("gate", GATE_MAP["gates"], ids=_gate_ids())
def test_every_gate_names_text_that_is_still_in_its_ci_workflow(gate) -> None:
    workflow = WORKFLOWS / gate["ci"]["file"]
    assert workflow.is_file(), "{} names no workflow".format(gate["id"])
    assert gate["ci"]["text"] in workflow.read_text(
        encoding="utf-8"
    ), "{}: CI no longer contains {!r}; update the gate or move it to ci_only".format(
        gate["id"], gate["ci"]["text"]
    )


@pytest.mark.parametrize("gate", GATE_MAP["gates"], ids=_gate_ids())
def test_every_gate_runs_a_file_that_exists_and_the_text_it_mirrors(gate) -> None:
    folder = ROOT / gate.get("cwd", "")
    for token in _tokens(gate):
        if re.match(r"^(?:\.github/)?(?:scripts|test)/", token):
            assert any(
                p.is_file() for p in folder.glob(token)
            ), "{}: {} is not in the repository".format(gate["id"], token)
    if gate["ci"]["text"].startswith(("scripts/check", "./scripts/")):
        assert gate["ci"]["text"].removeprefix("./") in _tokens(gate)


@pytest.mark.parametrize("gate", GATE_MAP["gates"], ids=_gate_ids())
def test_every_npm_script_and_locked_tool_a_gate_runs_exists(gate) -> None:
    """A renamed npm script would read as a defect in the branch, not as rot in the map.

    ``npx`` never appears: with no install it downloads the newest package of that name.
    """
    website = ROOT / "website"
    scripts = json.loads((website / "package.json").read_text(encoding="utf-8"))["scripts"]
    locked = json.loads((website / "package-lock.json").read_text(encoding="utf-8"))["packages"]
    for command in _commands(gate):
        assert "npx" not in command, gate["id"]
        if command[0] == "npm":
            assert command[command.index("run") + 1] in scripts, command
        for token in command:
            tool = re.match(r"\./(node_modules/(?:@[^/]+/)?[^/.][^/]*)/", token)
            assert tool is None or tool[1] in locked, "{} is not locked".format(token)


def test_the_electron_gate_is_the_npm_script_with_a_worker_limit() -> None:
    """``npm run`` cannot hand ``--test-concurrency`` on, and Node reads it from no variable."""
    package = json.loads((ROOT / "website/electron/package.json").read_text(encoding="utf-8"))
    command = next(g["cmd"] for g in GATE_MAP["gates"] if g["id"] == "electron-tests")
    limited = package["scripts"]["test"].replace("node ", "node --test-concurrency {threads} ", 1)
    assert " ".join(command) == limited


@pytest.mark.parametrize(
    "gate",
    [g for g in GATE_MAP["gates"] if g.get("base_env") and not g.get("partial")],
    ids=lambda g: g["id"],
)
def test_a_gate_that_takes_a_base_reads_the_same_variable_as_ci(gate) -> None:
    assert gate["base_env"] in (WORKFLOWS / gate["ci"]["file"]).read_text(encoding="utf-8")


def test_a_partial_gate_says_what_it_leaves_to_ci() -> None:
    for gate in GATE_MAP["gates"]:
        assert len(gate.get("partial", "x" * 20)) >= 20, gate["id"]


def test_every_check_ci_runs_is_a_gate_or_ci_only_with_a_reason() -> None:
    covered = " ".join(token for gate in GATE_MAP["gates"] for token in _tokens(gate))
    covered += " " + " ".join(e["needle"] for e in GATE_MAP["ci_only"])
    missing = sorted(
        {
            name
            for text in _workflow_text().values()
            for name in _CI_CHECK.findall(text)
            if name.removeprefix("./") not in covered
        }
    )
    assert not missing, (
        "CI runs {} and gate_map.json neither runs nor lists it: add a gate, or a "
        "ci_only entry with a reason".format(missing)
    )


def test_every_tool_a_gate_pins_has_the_version_ci_pins() -> None:
    """``uv tool run --from <tool>==<version>`` fetches CI's version, whatever is installed."""
    pins = [t for g in GATE_MAP["gates"] for t in _tokens(g) if "==" in t]
    assert pins
    workflows = "\n".join(_workflow_text().values())
    for pin in pins:
        assert pin in workflows, pin


@pytest.mark.parametrize("entry", GATE_MAP["ci_only"], ids=lambda e: e["id"])
def test_every_ci_only_entry_has_a_reason_and_is_still_in_ci(entry) -> None:
    assert len(entry["reason"]) >= 20
    assert any(
        entry["needle"] in text for text in _workflow_text().values()
    ), "{}: no workflow contains {!r}; delete the entry".format(entry["id"], entry["needle"])


_PATH_GATED = [g for g in GATE_MAP["gates"] if g.get("paths")]
_REPO_ROOTS = r"(?:src|test|scripts|\.github|website|docs|packages|docker|packaging|semgrep)"
_REPO_PATH = re.compile(r"^" + _REPO_ROOTS + r"/[^\s]+$")
_ROOT_LIST_NAME = re.compile(r"(TARGETS|ROOTS?|DIRS|SCAN)")


def _docstring_nodes(tree: ast.AST) -> set[int]:
    ids = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            first = node.body[0] if node.body else None
            if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant):
                ids.add(id(first.value))
    return ids


def _inputs_the_script_names(script: Path) -> list[str]:
    """Repo paths a checker opens or compares: path literals, root lists, baseline files.

    Docstrings are prose and are skipped. A bare name counts only when it is assigned to a
    target or root list (``DEFAULT_TARGETS``, ``SCAN_ROOT``) and exists in the repository, so
    a word such as ``"test"`` in a set of path parts is not mistaken for an input.
    """
    source = script.read_text(encoding="utf-8")
    tree = ast.parse(source)
    skip = _docstring_nodes(tree)
    found: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in skip:
            if _REPO_PATH.match(node.value):
                found.append(node.value)
            elif node.value.endswith("-baseline.txt"):
                found.append(".github/" + node.value.removeprefix(".github/"))
        if isinstance(node, ast.Assign) and any(
            isinstance(t, ast.Name) and _ROOT_LIST_NAME.search(t.id) for t in node.targets
        ):
            found += [
                n.value
                for n in ast.walk(node.value)
                if isinstance(n, ast.Constant)
                and isinstance(n.value, str)
                and (ROOT / n.value).exists()
            ]
    if "ratchet_scope" in source:
        found.append("scripts/ratchet_scope.py")
    return found


def _probe(path: str) -> str:
    """A file under ``path`` when it names a directory, else ``path`` itself."""
    name = path.rstrip("/").rsplit("/", 1)[-1]
    return path if "." in name and not path.endswith("/") else path.rstrip("/") + "/probe.py"


@pytest.mark.parametrize("gate", _PATH_GATED, ids=lambda g: g["id"])
def test_a_path_gated_gate_paths_cover_every_input_its_script_names(gate) -> None:
    """A gate that is filtered by path must be selected by everything its checker reads.

    The filter is derived from the checker, not guessed: a path, root list or baseline file
    the script names that no pattern matches would give a false green proof for a change to it.
    """
    patterns = [re.compile(p) for p in gate["paths"]]
    folder = gate["cwd"] + "/" if gate.get("cwd") else ""
    inputs: list[str] = []
    for command in _commands(gate):
        for token in command:
            path = folder + token.removeprefix("./")
            if token.startswith("scripts/") and token.endswith(".py"):
                inputs.append(path)
                # A self-test names the paths it makes up, not what it reads.
                inputs += [] if "--test" in command else _inputs_the_script_names(ROOT / path)
            elif token.startswith(("-", "{", "node_modules/")) or token in ("bash", "website"):
                continue
            elif (ROOT / path).exists():
                inputs.append(path)  # a tool run on named directories and files
        if command[1:3] == ["-m", gate.get("module")]:
            inputs += ["pyproject.toml", "setup.cfg"]  # isort, flake8, mypy and pytest read these
    unselected = [i for i in inputs if not any(p.search(_probe(i)) for p in patterns)]
    assert not unselected, "{}: paths miss inputs {}".format(gate["id"], sorted(set(unselected)))


@pytest.mark.parametrize("gate", _PATH_GATED, ids=lambda g: g["id"])
def test_only_a_measured_slow_gate_has_a_path_filter(gate) -> None:
    """Or one that needs the website install: a backend diff must not ask for ``npm ci``."""
    if gate["id"] == "website-install" or gate.get("needs") == "website-install":
        assert any("website/" in p for p in gate["paths"]), gate["id"]
        return
    assert re.match(r"^\d+(\.\d+)? s", gate.get("slow", "")), (
        "{}: a gate runs on every diff unless it has a measured 'slow' time; "
        "add the measurement or drop 'paths'".format(gate["id"])
    )
    assert float(gate["slow"].split()[0]) >= 10 or re.search("cold|download", gate["slow"])


@pytest.mark.parametrize(
    "gate", [g for g in GATE_MAP["gates"] if g.get("files")], ids=lambda g: g["id"]
)
def test_a_per_file_gate_reads_the_whole_tree_when_its_rules_change(gate) -> None:
    """``files.match`` picks what the whole run reads, and each rule file is in ``whole``."""
    folder = gate["cwd"] + "/" if gate.get("cwd") else ""
    roots = [folder + t for t in gate["cmd"] if not t.startswith(("-", "{", "."))]
    named = [r for r in roots if (ROOT / r).exists()]
    assert named, gate["id"]
    for path in named:
        probe = path if path.endswith(".py") else path.rstrip("/") + "/probe.py"
        probe = probe.replace(".py", ".tsx") if folder else probe
        assert any(re.search(p, probe) for p in gate["files"]["match"]), probe
    rules = (
        ["website/eslint.config.js", "website/eslint-rules/x.js", "website/package-lock.json"]
        if folder
        else ["pyproject.toml", "setup.cfg"]
    )
    for path in rules:
        assert any(re.search(p, path) for p in gate["files"]["whole"]), path
        assert any(re.search(p, path) for p in gate["paths"]), path


def test_a_gate_that_needs_another_is_never_selected_without_it() -> None:
    """The website gates name one cause, a missing install, instead of failing one by one."""
    by_id = {g["id"]: g for g in GATE_MAP["gates"]}
    for gate in GATE_MAP["gates"]:
        if not gate.get("needs"):
            continue
        first = [re.compile(p) for p in by_id[gate["needs"]]["paths"]]
        for pattern in gate["paths"]:
            probe = pattern.lstrip("^").replace("(website/electron|packaging)", "packaging")
            probe = re.sub(r"\(([^|)]+)\|[^)]*\)", r"\1", probe).replace("\\", "").rstrip("$")
            assert any(p.search(probe) for p in first), (gate["id"], pattern)


def test_the_cheap_gates_the_findings_named_have_no_path_filter() -> None:
    by_id = {g["id"]: g for g in GATE_MAP["gates"]}
    for gate_id in ("black", "acp-frame-host-data"):
        assert "paths" not in by_id[gate_id], gate_id
