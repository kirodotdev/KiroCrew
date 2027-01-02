"""The exact bytes every agent-spec writer puts on disk, pinned as golden digests.

Each scenario runs :func:`kiro_crew.agent.rebuild_agent_config` on the SHIPPED defaults,
prompts and server registry, pinning only the launcher path, the kiro-cli version and
the SEL writer. Spec files, audit records and sidecar state are normalized and compared
to SHA-256 goldens, so a dropped, reordered or re-typed field fails here even when no
field-level test names it; a mismatch prints the differing content.

The goldens pin what kiro-cli reads from each spec (``tools``, ``allowedTools``,
``permissions``, ``hooks``, ``mcpServers``, ``toolsSettings``) and the STRUCTURE of each
``prompt``: every shipped prompt piece is replaced by its source name before hashing (see
:func:`_mask_prompt`), so a piece that is dropped, swapped or added fails, and an edit to a
piece's wording does not. Masking names a piece by the constant it is bound to, so it
cannot see two constants trade their text or a role lose its core instruction:
:data:`_CHARTERS` pins those as a contract, the sentences that say what each agent is for.

With the runtime fabric on, the same goldens judge each spec with the fabric's part taken
out (:mod:`runtime_fabric_spec_bytes`), so a main change moves both states' expectation
and nothing is pinned twice; every lane runs that check, with the fabric on by fixture.

The goldens carry POSIX paths and exec bits, so these run off Windows.
"""

from __future__ import annotations

import hashlib
import importlib
import json
import os
import pkgutil
import re
import string
from functools import lru_cache
from pathlib import Path
from typing import Any, Callable

import pytest
from hook_root_helpers import (  # noqa: F401
    admitted_tmp_path_fixture,
    hook_plant_root_fixture,
    no_git_bash_fixture,
)
from runtime_fabric_spec_bytes import mains_bytes

import kiro_crew.config.paths as paths_mod
from kiro_crew import agent, agent_state, crewmate_prompts, edition_locks
from kiro_crew.agent_materialization.kiro_hooks import _windows_cmd_prefix
from kiro_crew.agent_spec_format import parse_markdown_spec
from kiro_crew.kiro_cli import SPEC_PERMISSIONS_MIN_VERSION

#: One path segment under a normalized root, with the separator run before it: a
#: Windows spec spells ``<TMP>\\bin\\kirocrew`` where POSIX spells ``<TMP>/bin/kirocrew``.
_UNDER_ROOT = re.compile(r"(<TMP>|<HOME>|<PKG>)((?:\\+[^\\\"\s]+)+)")
_SEPARATORS = re.compile(r"\\+")


#: The packages whose module-level text the spec writers put into a ``prompt``.
_PROMPT_PACKAGES = ("kiro_crew.agent_parts", "kiro_crew.agent_materialization")
#: Shorter text is glue (a separator, a filled-in name) and stays in the digest.
_MIN_PIECE = 40


def _literal_parts(text: str) -> list[str]:
    """*text* and, when it is a ``str.format`` template, each literal run between fields."""
    try:
        parts = [literal for literal, _f, _s, _c in string.Formatter().parse(text)]
    except ValueError:
        return [text]
    return [text] + [part for part in parts if part != text]


@lru_cache(maxsize=1)
def _prompt_pieces() -> tuple[tuple[str, str], ...]:
    """Every shipped prompt piece and its source name, longest first.

    Read from the source itself: module-level strings, ``(name, text)`` section tuples,
    ``{name: text}`` tables and shipped ``.md`` specs of the spec-writer packages and
    :mod:`kiro_crew.agent`, plus every :mod:`kiro_crew.crewmate_prompts` piece as its file
    holds it, whatever the runtime fabric switch says, so the table is the same whichever
    test built it first. A template contributes each literal run between its fields,
    since the writer fills them. Pieces are stripped so two adjacent pieces cannot claim
    the same blank line. Longest first, so a prompt joined from sections is replaced by
    the one name it is bound to: adding, editing or removing one of its sections is an
    edit to that prompt's wording.
    """
    modules = [agent]
    for package_name in _PROMPT_PACKAGES:
        package = importlib.import_module(package_name)
        modules += [
            importlib.import_module(f"{package_name}.{info.name}")
            for info in pkgutil.iter_modules(package.__path__)
        ]
    names: dict[str, set[str]] = {}

    def add(label: str, text: str) -> None:
        for index, part in enumerate(_literal_parts(text)):
            part = part.strip()
            if len(part) >= _MIN_PIECE:
                names.setdefault(part, set()).add(label if index == 0 else f"{label}#{index}")

    for module in modules:
        for name, value in vars(module).items():
            if name.startswith("__"):
                continue
            if isinstance(value, str):
                add(name, value)
            elif isinstance(value, tuple):
                for item in value:
                    if isinstance(item, tuple) and len(item) == 2:
                        key, text = item
                        if isinstance(key, str) and isinstance(text, str):
                            add(f"{name}[{key}]", text)
            elif isinstance(value, dict):
                for key, text in value.items():
                    if isinstance(key, str) and isinstance(text, str):
                        add(f"{name}[{key}]", text)
            elif isinstance(value, Path) and value.suffix == ".md" and value.is_file():
                add(value.name, parse_markdown_spec(value.read_text(encoding="utf-8"))["prompt"])
    for key in sorted(crewmate_prompts.keys()):
        add(key, crewmate_prompts._table()[key])
    assert names, "no prompt pieces were found in the spec-writer packages"
    return tuple(
        (piece, min(labels))
        for piece, labels in sorted(names.items(), key=lambda p: (-len(p[0]), p[0]))
    )


def _mask_prompt(text: str) -> str:
    """*text* (one spec file) with each shipped piece of its ``prompt`` replaced by its name.

    The glue between pieces, and any text no piece holds, is kept as written, so the
    digest still sees which pieces a spec carries, in which order, and what joins them.
    """
    try:
        spec = json.loads(text)
    except ValueError:
        return text
    prompt = spec.get("prompt") if isinstance(spec, dict) else None
    if not isinstance(prompt, str) or not prompt:
        return text
    masked = prompt
    for piece, label in _prompt_pieces():
        masked = masked.replace(piece, f"<{label}>")
    for spelled in (json.dumps(prompt), json.dumps(prompt, ensure_ascii=False)):
        if spelled in text:
            return text.replace(spelled, json.dumps(masked))
    raise AssertionError("a spec's prompt is not spelled in its file as JSON writes it")


class _SelRecorder:
    """Stands in for ``sel()``: records each audit call instead of writing it."""

    def __init__(self, events: list[dict[str, Any]]) -> None:
        self._events = events

    def log_api_access(self, **fields: Any) -> None:
        self._events.append({"api": fields})

    def log(self, event: Any) -> None:
        self._events.append(
            {
                "event": {
                    "event_type": event.event_type,
                    "operation": event.operation,
                    "outcome": event.outcome,
                    "source": event.source,
                    "resources": event.resources,
                    "error": getattr(event, "error", None),
                }
            }
        )


class _Materialized:
    """One rebuild's full output, normalized for comparison."""

    def __init__(
        self, files: dict[str, str], events: list[Any], state: str, unrefreshed: list[str]
    ) -> None:
        self.files = files
        self.events = events
        self.state = state
        self.unrefreshed = unrefreshed

    def digests(self) -> dict[str, Any]:
        return {
            "files": {name: _sha(_mask_prompt(text)) for name, text in sorted(self.files.items())},
            "events": _sha(json.dumps(self.events, sort_keys=True)),
            "state": _sha(self.state),
            "unrefreshed": self.unrefreshed,
        }


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


class _Rig:
    """A private agents directory plus the pinned machine-specific inputs."""

    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.tmp = tmp_path
        self.agents = tmp_path / "agents"
        self.agents.mkdir()
        # The mate conductor and worker specs are written to the crewmate folder
        # (``mate_agents_dir``), not here; their bytes are pinned all the same.
        self.mates = tmp_path / "mates" / "agents"
        bindir = tmp_path / "bin"
        bindir.mkdir()
        self.bin = bindir / "kirocrew"
        self.bin.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        self.bin.chmod(0o755)
        self.home = Path(os.environ["KIROCREW_HOME"])
        self.kiro_mcp = tmp_path / "kiro-global-mcp.json"
        self.hooks_dir = tmp_path / "hooks"
        self.hooks_dir.mkdir()
        self.events: list[dict[str, Any]] = []
        monkeypatch.setattr(agent, "KIRO_AGENTS_DIR", self.agents)
        monkeypatch.setattr(paths_mod, "mate_agents_dir", lambda: self.mates)
        monkeypatch.setattr(agent, "_KIROCREW_BIN", str(self.bin))
        monkeypatch.setattr(agent, "_KIRO_MCP_JSON", self.kiro_mcp)
        monkeypatch.setattr(agent, "_DEFAULT_KIRO_HOOKS_DIR", self.hooks_dir)
        monkeypatch.setattr(agent, "sel", lambda: _SelRecorder(self.events))
        # The goldens are the POSIX hooks; the Windows audit-hook form is pinned
        # by test_default_audit_hook_windows.py.
        monkeypatch.setattr(agent, "platform_spec_hooks", lambda hooks: hooks)
        monkeypatch.setattr(
            "kiro_crew.apps.bridges._mcp_json_path", lambda: self.agents / "kirocrew.json"
        )
        monkeypatch.setattr(
            "kiro_crew.kiro_cli.installed_kiro_cli_version",
            lambda: SPEC_PERMISSIONS_MIN_VERSION,
        )

    def executable(self, name: str) -> Path:
        path = self.tmp / "bin" / name
        path.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        path.chmod(0o755)
        return path

    def write_json(self, path: Path, data: Any) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data, indent=2), encoding="utf-8")

    def config(self, data: dict[str, Any]) -> None:
        self.write_json(self.home / "config.json", data)

    def normalize(self, text: str) -> str:
        """Replace this run's scratch and home roots with labels, in every spelling.

        Roots appear as-is or JSON-escaped once or twice; separators under a root fold
        to ``/``. ``<PKG>`` is the installed package (the prompt names its docs index).
        A root under ``$HOME`` is also spelled ``~/...`` (``skill://`` resources, and the
        Windows scratch home), and both forms fold to one label. A Windows hook under a root
        that holds a space is written as ``cmd.exe /d /c "<path>"`` and folds to its path.
        """
        package = Path(agent.__file__).resolve().parent
        bases = {
            self.tmp: "<TMP>",
            self.tmp.resolve(): "<TMP>",
            self.home: "<HOME>",
            self.home.resolve(): "<HOME>",
            package: "<PKG>",
        }
        # A spec may also write a root forward-slashed (``Path.as_posix()``, as a
        # ``skill://`` resource does), which on Windows differs from ``str()``.
        roots = {str(p): label for p, label in bases.items()}
        roots.update({p.as_posix(): label for p, label in bases.items()})
        for base, label in bases.items():
            try:
                relative = base.relative_to(Path.home())
            except ValueError:
                continue
            roots[f"~/{relative.as_posix()}"] = label
            roots[f"~/{relative}"] = label
        spellings: dict[str, str] = {}
        for root, label in roots.items():
            once = json.dumps(root)[1:-1]
            for spelled in (root, once, json.dumps(once)[1:-1]):
                spellings[spelled] = label
        for spelling in sorted(spellings, key=len, reverse=True):
            text = text.replace(spelling, spellings[spelling])
        if " " in str(self.tmp.resolve()):
            written = re.escape(json.dumps(_windows_cmd_prefix())[1:-1])
            text = re.sub(written + r'(<TMP>(?:[^"\\]|\\\\)*)\\"', r"\1", text)
        return _UNDER_ROOT.sub(lambda m: m.group(1) + _SEPARATORS.sub("/", m.group(2)), text)

    def snapshot(self) -> _Materialized:
        files = {
            p.name: self.normalize(p.read_text(encoding="utf-8"))
            for folder in (self.agents, self.mates)
            if folder.is_dir()
            for p in sorted(folder.iterdir())
            if p.is_file() and not p.name.startswith(".")
        }
        state_path = agent_state._state_path()
        state = state_path.read_text(encoding="utf-8") if state_path.is_file() else ""
        if state:
            # The worker's mirror bookkeeping records the default spec's file identity
            # and content fingerprint, both of which carry this run's scratch paths. What
            # is contractual is that they describe the default spec now on disk.
            parsed = json.loads(state)
            # The dashboard-author ownership digest is the SHA-256 of the installed spec's
            # bytes, which carry this run's scratch paths (the kirocrew-core launcher). What
            # is contractual is that it equals the digest of the dashboard-author spec now on
            # disk -- so fold it to a stable label when it does, exactly as the worker's
            # mirror bookkeeping below is folded.
            da_file = self.agents / "kirocrew-dashboard-author.json"
            da_digest = None
            if da_file.is_file():
                da_digest = agent_state.spec_digest(json.loads(da_file.read_text(encoding="utf-8")))
            for entry in parsed.values():
                if not isinstance(entry, dict):
                    continue
                if da_digest is not None and entry.get("managed_digest") == da_digest:
                    entry["managed_digest"] = "<DASHBOARD-AUTHOR-DIGEST>"
                if entry.get("mirrored_stat") == agent.default_spec_identity():
                    entry["mirrored_stat"] = "<DEFAULT-SPEC-IDENTITY>"
                if entry.get("mirrored_from") == agent.default_spec_fingerprint():
                    entry["mirrored_from"] = "<DEFAULT-SPEC-FINGERPRINT>"
            state = json.dumps(parsed, indent=2, sort_keys=True)
        events = json.loads(self.normalize(json.dumps(self.events, sort_keys=True, default=str)))
        unrefreshed = sorted(agent._fork_refresh_failed)
        return _Materialized(files, events, self.normalize(state), unrefreshed)


# ── scenarios ────────────────────────────────────────────────────────────────


def _fresh(rig: _Rig) -> dict[str, Any]:
    """A first install: no spec on disk, no MCP sources, no user config."""
    return {}


def _customized(rig: _Rig) -> dict[str, Any]:
    """An existing spec a user has customized, with every MCP source populated."""
    tool = rig.executable("some-mcp")
    rig.write_json(
        rig.agents / "kirocrew.json",
        {
            "name": "kirocrew",
            "description": "customized",
            "model": "claude-opus-4.6-1m",
            "prompt": "file:///somewhere/else/prompt.md",
            "tools": ["fs_read", "@kirocrew-cron", "@kirocrew-core", "@user-srv", "@gone/tool"],
            "allowedTools": ["fs_read", "@kirocrew-core", "@user-srv/do_it", "@gone/tool"],
            "resources": [],
            "toolsSettings": {
                "execute_bash": {
                    "deniedCommands": ["rm -rf /"],
                    "autoAllowReadonly": True,
                    "allowedCommands": ["ls"],
                },
                "subagent": {
                    "availableAgents": ["kirocrew-worker", "review-*"],
                    "trustedAgents": ["kirocrew-worker"],
                },
                "fs_write": {"allowedPaths": ["~/work"]},
            },
            "mcpServers": {
                "kirocrew-cron": {
                    "command": "/stale/kirocrew",
                    "args": ["mcp-cron"],
                    "timeout": 90000,
                    "url": "http://stale",
                    "env": {"FOO": "bar", "HOME": "/elsewhere", "PATH": "/x"},
                    "autoApprove": ["cron_list"],
                },
                "user-srv": {"command": str(tool), "args": ["--serve"], "disabledTools": ["x"]},
            },
            "hooks": {"preToolUse": [{"command": "/bin/true"}]},
            "unknownTopLevel": {"kept": True},
        },
    )
    rig.write_json(
        rig.kiro_mcp,
        {
            "mcpServers": {
                "global-srv": {"command": str(tool), "args": ["g"], "timeout": 5},
                "npm:@scope/pkg": {"command": str(tool), "args": ["scoped"]},
                "missing-bin": {"command": "definitely-not-on-path-b08", "args": []},
                "no-command": {"args": ["x"]},
                "muted-srv": {"command": str(tool), "disabled": True},
                "remote-srv": {
                    "url": "https://mcp.example.test/mcp",
                    "oauth": {"scopes": ["read"], "clientId": "cid"},
                },
            }
        },
    )
    rig.write_json(
        rig.home / "mcp.json",
        {
            "mcpServers": {
                "store-srv": {"command": str(tool), "args": ["store"], "env": {"A": "1"}},
                "global-srv": {"env": {"B": "2"}},
            }
        },
    )
    rig.write_json(rig.home / "agent.json", {"toolsSettings": {"custom_tool": {"k": "v"}}})
    return {}


def _governed(rig: _Rig) -> dict[str, Any]:
    """The customized install under a ceiling that denies some auto-approvals."""
    _customized(rig)
    return {
        "may_auto_approve": lambda ref: ref
        not in {"fs_read", "@kirocrew-core", "@global-srv", "@kirocrew-core/select_crew"}
    }


def _clean_over_customized(rig: _Rig) -> dict[str, Any]:
    """A ``--clean`` rebuild over the customized install."""
    _customized(rig)
    return {"clean": True}


def _user_hooks(rig: _Rig) -> dict[str, Any]:
    """Explicit hooks in both spec shapes plus an autoimported script."""
    guard = rig.executable("guard.sh")
    script = rig.hooks_dir / "audit-post.sh"
    script.write_text("#!/bin/sh\n# matcher: fs_write\nexit 0\n", encoding="utf-8")
    script.chmod(0o755)
    off = rig.hooks_dir / "off-pre.sh"
    off.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    off.chmod(0o755)
    rig.config(
        {
            "agent": {
                "kiro_hooks": [
                    {
                        "name": "guard",
                        "trigger": "PreToolUse",
                        "matcher": "execute_bash",
                        "action": {"type": "command", "command": str(guard)},
                    },
                    {
                        "trigger": "PostFileSave",
                        "action": {"type": "command", "command": str(guard)},
                    },
                    {
                        "trigger": "Stop",
                        "enabled": False,
                        "action": {"type": "command", "command": str(off)},
                    },
                    {"trigger": "nope", "action": {"type": "command", "command": "x"}},
                ],
                "kiro_hooks_autoimport": True,
            }
        }
    )
    return {}


def _object_hooks(rig: _Rig) -> dict[str, Any]:
    """The object-of-arrays hook shape, with the rejections it audits."""
    guard = rig.executable("guard2.sh")
    rig.config(
        {
            "agent": {
                "kiro_hooks": {
                    "preToolUse": [
                        {"command": str(guard), "matcher": "fs_*"},
                        {"command": str(guard), "matcher": "fs_*"},
                        {"command": "relative.sh"},
                        {"matcher": "x"},
                    ],
                    "fileEdited": [{"command": str(guard)}],
                    "bogusEvent": [{"command": str(guard)}],
                    "stop": "not-a-list",
                },
                "kiro_hooks_autoimport": False,
            }
        }
    )
    return {}


def _registry_mode(rig: _Rig) -> dict[str, Any]:
    """An install the operator declared registry-governed."""
    rig.config({"agent": {"mcp_registry_mode": True, "model": "claude-sonnet-4.5"}})
    return {}


def _forks(rig: _Rig) -> dict[str, Any]:
    """Two private template copies: one corroborated by a crew binding, one orphaned."""
    from kiro_crew.config.loader import KiroCrewAgentConfig, KiroCrewConfig

    cfg = KiroCrewConfig()
    cfg.agents = {"my-crew": KiroCrewAgentConfig(kiro_agent="my-crew")}
    cfg.save()
    for name in ("my-crew", "orphan-crew"):
        rig.write_json(
            rig.agents / f"{name}.json",
            {
                "name": name,
                "prompt": "file:///old-home/.kiro/crew/prompt.md",
                "tools": ["fs_read", "@kirocrew-core"],
                "allowedTools": ["fs_read", "@kirocrew-core", 7],
                "toolsSettings": {
                    "execute_bash": {"deniedCommands": ["rm"]},
                    "subagent": {"availableAgents": "not-a-list"},
                },
                "mcpServers": {"kirocrew-core": {"command": "/old", "autoApprove": ["x"]}},
                "hooks": {"old": "hook"},
            },
        )
        agent_state.set_fork_info(name, forked_from="kirocrew", private_to=name)
    return {"may_auto_approve": lambda ref: ref != "@kirocrew-core"}


SCENARIOS: dict[str, Callable[[_Rig], dict[str, Any]]] = {
    "fresh": _fresh,
    "customized": _customized,
    "governed": _governed,
    "clean_over_customized": _clean_over_customized,
    "user_hooks": _user_hooks,
    "object_hooks": _object_hooks,
    "registry_mode": _registry_mode,
    "forks": _forks,
}


def materialize(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, scenario: str) -> _Materialized:
    """Run one scenario's rebuild in a private rig and return its normalized output."""
    rig = _Rig(tmp_path, monkeypatch)
    options = SCENARIOS[scenario](rig)
    if "may_auto_approve" in options:
        monkeypatch.setattr(agent, "_may_auto_approve", options["may_auto_approve"])
    agent.rebuild_agent_config(clean=options.get("clean", False))
    return rig.snapshot()


def _less_the_fabrics_part(got: _Materialized) -> _Materialized:
    """*got*, written with the runtime fabric on, with the fabric's part of each spec
    taken out (:func:`runtime_fabric_spec_bytes.mains_bytes`): the bytes main writes."""
    files = {name: mains_bytes(name, text) for name, text in got.files.items()}
    return _Materialized(files, got.events, got.state, got.unrefreshed)


#: Digests of each scenario's normalized output, prompts masked. See the module docstring.
GOLDEN: dict[str, dict[str, Any]] = {
    "clean_over_customized": {
        "events": "8a1292a50cf6d7b109e4bfdb616cccb735a3e7af58d474f78f45657aa864e06f",
        "files": {
            "kirocrew-conductor.json": "f65679acd0711a458addb4f6e01a6cb8bc73fcf53b139fbd6ce4a04afe5506fe",
            "kirocrew-dashboard-author.json": "194e669965a46fb03eac5ad4dfdcfc9f682f80f1292fa479785ab93cf45e511c",
            "kirocrew-dashboard-manager.json": "1839dfce0f7fbae4d5fc08a12f73bfba2ac365b56c86c692326473557217e38a",
            "kirocrew-guest.json": "f80d828a806d2b1db0ad3d6834b39b3bc4dc44597d513235b7e14e689a2cff92",
            "kirocrew-heartbeat.json": "fc8d646d52fcea34947739d561dfb0a4918d7373463cb34209deccde3f64b1fb",
            "kirocrew-knowledge.json": "233c8529fd60b101f8a381a943147701921932103147c4b8472579c92037a825",
            "kirocrew-ledger-conductor.json": "0e804ca0ea235789c671447ff11e96a4064afed3db945c2211b0d9f7a559977b",
            "kirocrew-lite.json": "c24c577f0102ce20ccdd15f28e045888356e3a36db3e5646d86f02f62ca38612",
            "kirocrew-mate-conductor.json": "699030421002f63c51b3efb334d4752706cd6c05dd46960b60b241901d68b8c4",
            "kirocrew-mate-worker.json": "b87c758aefd469a5aaaf8e1051aa8ca5f6efa491220195d2e96003678391f6fd",
            "kirocrew-pipeline-conductor.json": "bcd2ea7c0a4d31ee4a6a1f6ab8164316e5c82b331d9fdd1539971367c4f3be10",
            "kirocrew-research.json": "3dd954206ffa4dcdf8e66d60530398a287de4199680301b5044f945b31a2ca44",
            "kirocrew-security-conductor.json": "c12296f828b2b23821133645a1e07f9c58b311bef48635335a4188f9b96703bc",
            "kirocrew-team-lead.json": "4b30abecba4ca512c9c799cfff0bfe859fcf2da9e022b03d88f7d89b27475b56",
            "kirocrew-worker.json": "3c605ee35fb1a7bb8aeb1273aa9bc4692f679fa36183a08cf75e22d5d359f20d",
            "kirocrew.json": "1d5b47d9ae267af3e2c966525d696420fab55ab6eba08efda993dfd0828fed8c",
            "kirocrew.lock": "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855",
        },
        "state": "bcc47ab1e94f9acb9c8ff87c798cd6af3c92ed1c46690e064be78a8188330a5b",
        "unrefreshed": [],
    },
    "customized": {
        "events": "147b810e3332646566db6853666d0c0aa05dc25c8228adb3acb054db8a2d4d06",
        "files": {
            "kirocrew-conductor.json": "f65679acd0711a458addb4f6e01a6cb8bc73fcf53b139fbd6ce4a04afe5506fe",
            "kirocrew-dashboard-author.json": "194e669965a46fb03eac5ad4dfdcfc9f682f80f1292fa479785ab93cf45e511c",
            "kirocrew-dashboard-manager.json": "1839dfce0f7fbae4d5fc08a12f73bfba2ac365b56c86c692326473557217e38a",
            "kirocrew-guest.json": "f80d828a806d2b1db0ad3d6834b39b3bc4dc44597d513235b7e14e689a2cff92",
            "kirocrew-heartbeat.json": "fc8d646d52fcea34947739d561dfb0a4918d7373463cb34209deccde3f64b1fb",
            "kirocrew-knowledge.json": "233c8529fd60b101f8a381a943147701921932103147c4b8472579c92037a825",
            "kirocrew-ledger-conductor.json": "0e804ca0ea235789c671447ff11e96a4064afed3db945c2211b0d9f7a559977b",
            "kirocrew-lite.json": "c24c577f0102ce20ccdd15f28e045888356e3a36db3e5646d86f02f62ca38612",
            "kirocrew-mate-conductor.json": "699030421002f63c51b3efb334d4752706cd6c05dd46960b60b241901d68b8c4",
            "kirocrew-mate-worker.json": "b87c758aefd469a5aaaf8e1051aa8ca5f6efa491220195d2e96003678391f6fd",
            "kirocrew-pipeline-conductor.json": "bcd2ea7c0a4d31ee4a6a1f6ab8164316e5c82b331d9fdd1539971367c4f3be10",
            "kirocrew-research.json": "3dd954206ffa4dcdf8e66d60530398a287de4199680301b5044f945b31a2ca44",
            "kirocrew-security-conductor.json": "c12296f828b2b23821133645a1e07f9c58b311bef48635335a4188f9b96703bc",
            "kirocrew-team-lead.json": "4b30abecba4ca512c9c799cfff0bfe859fcf2da9e022b03d88f7d89b27475b56",
            "kirocrew-worker.json": "94ef325cbb35b6604ee322d1625f0fd1f485926699d6355f5d50b075a57c416b",
            "kirocrew.json": "ebf0d9c254709ba323e5da935872b9cbd1eb1454c684986fee6a234e30fa75a5",
            "kirocrew.lock": "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855",
        },
        "state": "0d04cced93b514fbe64c9c4dd1f62645012ef146e237edba25ba5a5d5fc9e3c6",
        "unrefreshed": [],
    },
    "forks": {
        "events": "3df8217b2b62a2c0b59480c2c3b7da5f3e3ef2c891b45e490b7f1e9204526252",
        "files": {
            "kirocrew-conductor.json": "0757e6cb0ac6493035fb0ae3b56d2b9ca7b4f1e0c4060b78322653e910d7353e",
            "kirocrew-dashboard-author.json": "8aee5dfc36146bc4a9f2e6b10eaa6a72354246b60bfe1ef0497129ca276eaf49",
            "kirocrew-dashboard-manager.json": "faba27b816509f80e255c09b4097c37870de7202472df51d9a843d41fab5d8b6",
            "kirocrew-guest.json": "f80d828a806d2b1db0ad3d6834b39b3bc4dc44597d513235b7e14e689a2cff92",
            "kirocrew-heartbeat.json": "fc8d646d52fcea34947739d561dfb0a4918d7373463cb34209deccde3f64b1fb",
            "kirocrew-knowledge.json": "233c8529fd60b101f8a381a943147701921932103147c4b8472579c92037a825",
            "kirocrew-ledger-conductor.json": "5bfd8690a4075852f0e9715636c3873e0183a33f521d11fa2fed0ad829d87390",
            "kirocrew-lite.json": "c24c577f0102ce20ccdd15f28e045888356e3a36db3e5646d86f02f62ca38612",
            "kirocrew-mate-conductor.json": "356e4e62be8d57267f0dc3b0f6b027b0238bb022f88a314d1d140bcb43847155",
            "kirocrew-mate-worker.json": "0e1c53cdb07b4134a5583dcf1192a19a681adfb600b132413aab1e8372301436",
            "kirocrew-pipeline-conductor.json": "5b4689bf8ca743fe2b5fc457e41034f462b0eba70df0663d497003f417f41e87",
            "kirocrew-research.json": "d4ffdd4f5f4da16c397574c3b32542c8d13344a35c5f5af9c1ef413ab398dac2",
            "kirocrew-security-conductor.json": "edf071853976e44a0a5db9c9dda03ebc6e7aad84a30a4705f244cf3189cde7b5",
            "kirocrew-team-lead.json": "bca02744add7734fee1eb04310b0b53ba7bcef7225660ea67530a462bea5d99f",
            "kirocrew-worker.json": "f4b7d492ddb7e9450ee8fa28e8c23566d87733926ea7f47c0de7cf4ddc5333e4",
            "kirocrew.json": "29b0082a9a2fa875ddbbc32de027dcb9a2ff5fb8d6bdbb090503ef644c20ed00",
            "kirocrew.lock": "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855",
            "my-crew.json": "a8fd14659eddb33be9c41215bb3f79890eaccff97392c5bcef560198918aedbf",
            "orphan-crew.json": "30c576d8c4eb514bdbb5139402df6588504cc92cfef8b580ec2e16bc98f74056",
        },
        "state": "3726939245f91b607a1b3fa4e41973e7a52f6b018969d923c6e77243c486084d",
        "unrefreshed": ["orphan-crew"],
    },
    "fresh": {
        "events": "93c96177077b06656eaa1c26e81098e451c2a5dcae0d1966b8194e339fec1011",
        "files": {
            "kirocrew-conductor.json": "0757e6cb0ac6493035fb0ae3b56d2b9ca7b4f1e0c4060b78322653e910d7353e",
            "kirocrew-dashboard-author.json": "8aee5dfc36146bc4a9f2e6b10eaa6a72354246b60bfe1ef0497129ca276eaf49",
            "kirocrew-dashboard-manager.json": "1839dfce0f7fbae4d5fc08a12f73bfba2ac365b56c86c692326473557217e38a",
            "kirocrew-guest.json": "f80d828a806d2b1db0ad3d6834b39b3bc4dc44597d513235b7e14e689a2cff92",
            "kirocrew-heartbeat.json": "fc8d646d52fcea34947739d561dfb0a4918d7373463cb34209deccde3f64b1fb",
            "kirocrew-knowledge.json": "233c8529fd60b101f8a381a943147701921932103147c4b8472579c92037a825",
            "kirocrew-ledger-conductor.json": "5bfd8690a4075852f0e9715636c3873e0183a33f521d11fa2fed0ad829d87390",
            "kirocrew-lite.json": "c24c577f0102ce20ccdd15f28e045888356e3a36db3e5646d86f02f62ca38612",
            "kirocrew-mate-conductor.json": "7cd94d16e591a8d060ff6ed988701cfacc6d1b1057d75ac3a3c4f3fc9c10a6bd",
            "kirocrew-mate-worker.json": "61da39e13a76396268db2d07a2b1f9ebce1c3971c289cf08eee47c37802a601d",
            "kirocrew-pipeline-conductor.json": "5b4689bf8ca743fe2b5fc457e41034f462b0eba70df0663d497003f417f41e87",
            "kirocrew-research.json": "2164681efac61d047b467101c1ad2e29baf71e325b09661841aac9f90fc89f62",
            "kirocrew-security-conductor.json": "edf071853976e44a0a5db9c9dda03ebc6e7aad84a30a4705f244cf3189cde7b5",
            "kirocrew-team-lead.json": "5338340dcccf0caf1707ab0fb66aa492bebe621f5c6c2f3dea1a6e24f5f73633",
            "kirocrew-worker.json": "143887381c30622ee23d38a3c097430477f4f81c8d0e24a8dada62581476abea",
            "kirocrew.json": "fe7ca63a9e2a76d7ee48f71d311d19f24c3f6f0e46d36a2d9f28c0cd31cb6d75",
            "kirocrew.lock": "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855",
        },
        "state": "bcc47ab1e94f9acb9c8ff87c798cd6af3c92ed1c46690e064be78a8188330a5b",
        "unrefreshed": [],
    },
    "governed": {
        "events": "6c44ed9c0f714945d679eecfadd23c8e4af3f93f3d4c59b53717e4a1fe2fad75",
        "files": {
            "kirocrew-conductor.json": "69c4c01e549a783b2f691de384ea63262f0ef23e5a6d1133a50f4ed52a7758f0",
            "kirocrew-dashboard-author.json": "194e669965a46fb03eac5ad4dfdcfc9f682f80f1292fa479785ab93cf45e511c",
            "kirocrew-dashboard-manager.json": "1839dfce0f7fbae4d5fc08a12f73bfba2ac365b56c86c692326473557217e38a",
            "kirocrew-guest.json": "f80d828a806d2b1db0ad3d6834b39b3bc4dc44597d513235b7e14e689a2cff92",
            "kirocrew-heartbeat.json": "fc8d646d52fcea34947739d561dfb0a4918d7373463cb34209deccde3f64b1fb",
            "kirocrew-knowledge.json": "233c8529fd60b101f8a381a943147701921932103147c4b8472579c92037a825",
            "kirocrew-ledger-conductor.json": "5cd7fae1f907d7bf7201c65096b55c63b989ef6cb8cc04df59bbf83a33302766",
            "kirocrew-lite.json": "c24c577f0102ce20ccdd15f28e045888356e3a36db3e5646d86f02f62ca38612",
            "kirocrew-mate-conductor.json": "24fe24475b7f566e3e56e2c46c736ccb762e07c3f966db81357b7c3f8d3cc14e",
            "kirocrew-mate-worker.json": "b1b80a3fbf41de6d607e0a0f5c385b66bfeccee6d7a59849a2a1d200c8314f8d",
            "kirocrew-pipeline-conductor.json": "bcd2ea7c0a4d31ee4a6a1f6ab8164316e5c82b331d9fdd1539971367c4f3be10",
            "kirocrew-research.json": "4634ebe96321ddac989e1ecfd70986829ca0946e2e7143eb397b91e9a592b769",
            "kirocrew-security-conductor.json": "c12296f828b2b23821133645a1e07f9c58b311bef48635335a4188f9b96703bc",
            "kirocrew-team-lead.json": "46f8b747e77162d0091e7b4f804d0841fa3ea38f6510ed35b8e1f5678784dcf3",
            "kirocrew-worker.json": "51315a6c6f5ac6912b3b5242d716347cc5678bdb77de57e19e83ae7a39b93e12",
            "kirocrew.json": "39d334c401c9505d8f681b086c63095d8ce2d5a045887f4519119826af1cb2c2",
            "kirocrew.lock": "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855",
        },
        "state": "0d04cced93b514fbe64c9c4dd1f62645012ef146e237edba25ba5a5d5fc9e3c6",
        "unrefreshed": [],
    },
    "object_hooks": {
        "events": "2bff45267202cae05b7f5135bcc175c70f4d55d934b72a01a8d8db31b3f3a364",
        "files": {
            "kirocrew-conductor.json": "d5f7ecf06e3def88c871f0e11d3f0dface0e166818b5f3e845fadc9b48e2bc0b",
            "kirocrew-dashboard-author.json": "e8e23929204e16f79f76a7ce4a8d072e6e427769abf05da7cf3fae0f5baa35bb",
            "kirocrew-dashboard-manager.json": "1839dfce0f7fbae4d5fc08a12f73bfba2ac365b56c86c692326473557217e38a",
            "kirocrew-guest.json": "f80d828a806d2b1db0ad3d6834b39b3bc4dc44597d513235b7e14e689a2cff92",
            "kirocrew-heartbeat.json": "fc8d646d52fcea34947739d561dfb0a4918d7373463cb34209deccde3f64b1fb",
            "kirocrew-knowledge.json": "233c8529fd60b101f8a381a943147701921932103147c4b8472579c92037a825",
            "kirocrew-ledger-conductor.json": "1fb6b210873618b5f6abaee9cc4d9076b120cc31301afebb6174c21cd98aada2",
            "kirocrew-lite.json": "c24c577f0102ce20ccdd15f28e045888356e3a36db3e5646d86f02f62ca38612",
            "kirocrew-mate-conductor.json": "d5dd3cdebad547efb960216430396b2a53c61a7ca605e46b0abafac4b136043e",
            "kirocrew-mate-worker.json": "e537c6d3ed409f09f6cc25a5e3bf89c07881840901c2dca744a2a58d5727b382",
            "kirocrew-pipeline-conductor.json": "59adc621ce5598768fb6ec354c6836ae84d49c61b8ebf67bb713eddfd36cb80e",
            "kirocrew-research.json": "9861d54d369bd70211ab7753280dea66c388038bedadadc8969567df877efb94",
            "kirocrew-security-conductor.json": "70a0fa0c4dbc057163ec63b4e4fae5e066fd9365068d2334122aa728d28aa5b1",
            "kirocrew-team-lead.json": "21e5ca79670a861acc7e589b25a4912a5552e860733949a7e62c5619b6a935a9",
            "kirocrew-worker.json": "cdbb6e812a7d7e7ae1025c244fc63a6d1b16a18660af3e5857d9005fb4c6a166",
            "kirocrew.json": "ed7f4f69e44c404bdc06462304bd29b953075be8cab7f811ca0b4f9c006fee2a",
            "kirocrew.lock": "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855",
        },
        "state": "bcc47ab1e94f9acb9c8ff87c798cd6af3c92ed1c46690e064be78a8188330a5b",
        "unrefreshed": [],
    },
    "registry_mode": {
        "events": "93c96177077b06656eaa1c26e81098e451c2a5dcae0d1966b8194e339fec1011",
        "files": {
            "kirocrew-conductor.json": "49f9fb4af7f5ca4702999a7e15f1cf31dd41ea50c53b3ee174838b387b95f5a4",
            "kirocrew-dashboard-author.json": "5da8c34ed50bb51060668577187f8c40d668b5d7561794dc33760313818cc24c",
            "kirocrew-dashboard-manager.json": "83f6808059c7811a0bbe2372c1241da3941ea47ea77fd99a7fe99ba7402f7122",
            "kirocrew-guest.json": "fcaaecb0023ee4dde10ac4b91acecc02183aa56cfa43b1478cdb103ac9bbc5aa",
            "kirocrew-heartbeat.json": "2f1c4d0ce3b359fb4cebb62b728f15dca2a72d9e69d72dd8bdc56dc30cfe94b5",
            "kirocrew-knowledge.json": "69dd6a07083e0060eb8dc1c8bcbbe6a080b4e57aeca4648ce0f421a5a07a1f49",
            "kirocrew-ledger-conductor.json": "eb9c672fdeec18e838b8fbdddd03533649bdcf402e96837b8acf679149b06a48",
            "kirocrew-lite.json": "c24c577f0102ce20ccdd15f28e045888356e3a36db3e5646d86f02f62ca38612",
            "kirocrew-mate-conductor.json": "fc10677cc636da2750fb3c572f6365c48a3aca1e7c558bc3205ea731838fdff0",
            "kirocrew-mate-worker.json": "30a65ceeb66b4bf821e60b1cdc000627687b53a071194977b2b7104886fa2c98",
            "kirocrew-pipeline-conductor.json": "818693f4bafaf191800858dd916c779857b53a89ec0425f04f8905d748f570cb",
            "kirocrew-research.json": "94d717179e489a77db57bc390f03845583163e511ac3d29609f6ff0c2b86e855",
            "kirocrew-security-conductor.json": "5fc7fa82d1858ea69dec5e61d9b3a48e1ca126965e1f1c0bebc53aeec9fd97e7",
            "kirocrew-team-lead.json": "ef3a3ed9f5971ea0cd03fd849310db61adcefbcf4cece3662dafe83c922c0d9f",
            "kirocrew-worker.json": "cb2a08612df66d69848aa2ccd83b2f917332c4b7d61a78acfb631b673c224fe0",
            "kirocrew.json": "d18621e075c5a36258f6d5dcb0c4927cb24a660c98ee4c40f553105b6a7c53d0",
            "kirocrew.lock": "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855",
        },
        "state": "bcc47ab1e94f9acb9c8ff87c798cd6af3c92ed1c46690e064be78a8188330a5b",
        "unrefreshed": [],
    },
    "user_hooks": {
        "events": "dd596928fdfe390df5f57e6684781d04f9f33a40e2b5bf168b714128c65906b4",
        "files": {
            "kirocrew-conductor.json": "2cbe6cb6f9aec8faee04742b4bceca742dafce5fd7849a2af32ce8e9492c8d2f",
            "kirocrew-dashboard-author.json": "89c1aad0eecd6a09624e12f912b5a05396b282e10465f2cd6dcd5bc593ad333e",
            "kirocrew-dashboard-manager.json": "1839dfce0f7fbae4d5fc08a12f73bfba2ac365b56c86c692326473557217e38a",
            "kirocrew-guest.json": "f80d828a806d2b1db0ad3d6834b39b3bc4dc44597d513235b7e14e689a2cff92",
            "kirocrew-heartbeat.json": "fc8d646d52fcea34947739d561dfb0a4918d7373463cb34209deccde3f64b1fb",
            "kirocrew-knowledge.json": "233c8529fd60b101f8a381a943147701921932103147c4b8472579c92037a825",
            "kirocrew-ledger-conductor.json": "053672b4c9247bc5a8080a964e2b1696f0379fc12b274db596f08bd2b066d5ea",
            "kirocrew-lite.json": "c24c577f0102ce20ccdd15f28e045888356e3a36db3e5646d86f02f62ca38612",
            "kirocrew-mate-conductor.json": "14f6df9a9c6dc9fbf19a3d7bc962bcc989ae7e8322578b1f737868ab4e7489de",
            "kirocrew-mate-worker.json": "ccc688febe3a148b2954e21f88bcdded45a12904be5606444adf07604880fa8f",
            "kirocrew-pipeline-conductor.json": "499795da1aa8aba996a80b6a4803ebdaaab897e4a22fde872664f4fb3e56e3ce",
            "kirocrew-research.json": "7fac6930c96c20ddf6b037456e6e5f7d0177c601f04348abcddfbc63187ce0fa",
            "kirocrew-security-conductor.json": "2ce388042d6ecf902ca3852978ab7ed236f48c1e33b43db04e62f002d6a4b3c7",
            "kirocrew-team-lead.json": "521413bce6028868f0afc82b5b19aac26b4c4d67e55122bcee496651f7795be7",
            "kirocrew-worker.json": "a6e78ee338c1ee90c1dad6b544e575b9875189bdcce789cec07109aba7ca2b32",
            "kirocrew.json": "402ea42063b45b4519c9800257b7e4608bd08b99aef50e80feed0af530b83fbd",
            "kirocrew.lock": "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855",
        },
        "state": "bcc47ab1e94f9acb9c8ff87c798cd6af3c92ed1c46690e064be78a8188330a5b",
        "unrefreshed": [],
    },
}


@pytest.mark.parametrize("scenario", sorted(SCENARIOS))
def test_every_written_spec_matches_the_pre_split_bytes(
    scenario: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    got = materialize(tmp_path, monkeypatch, scenario)
    if edition_locks.runtime_fabric_on():
        got = _less_the_fabrics_part(got)
    expected = GOLDEN[scenario]
    digests = got.digests()
    assert sorted(digests["files"]) == sorted(expected["files"]), "a spec file appeared or vanished"
    # The goldens are CI's bytes: a developer host resolves different binaries and
    # gates, so they cannot be regenerated locally. A mismatch therefore prints
    # every digest this run produced, so one CI round is enough to re-pin a
    # deliberate change.
    regen = f"this run's digests for {scenario!r}:\n" + json.dumps(
        digests, indent=1, sort_keys=True
    )
    for name, digest in expected["files"].items():
        assert (
            digests["files"][name] == digest
        ), f"{scenario}: {name} no longer matches the pre-split bytes:\n{_mask_prompt(got.files[name])}\n{regen}"
    assert digests["events"] == expected["events"], (
        f"{scenario}: the audit record sequence changed:\n"
        + json.dumps(got.events, indent=1, sort_keys=True)
        + f"\n{regen}"
    )
    assert (
        digests["state"] == expected["state"]
    ), f"{scenario}: the agent-state sidecar changed:\n{got.state}\n{regen}"
    assert digests["unrefreshed"] == expected["unrefreshed"], "the fork refresh verdict changed"


@pytest.mark.parametrize("scenario", sorted(SCENARIOS))
def test_with_the_fabric_on_each_spec_is_mains_less_the_fabrics_part(
    scenario: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, runtime_fabric_on: None
) -> None:
    """The check above with the runtime fabric on, so every lane runs it on too."""
    test_every_written_spec_matches_the_pre_split_bytes(scenario, tmp_path, monkeypatch)


#: Contract: the sentences that say what each built-in agent is for, and the specs that carry
#: each one. Matched with whitespace collapsed, so rewrapping a line passes; rewording one of
#: these sentences changes a role and updates this table in the same change.
_CHARTERS: dict[str, frozenset[str]] = {
    "You are `kirocrew-conductor`. You own a long-horizon goal": frozenset(
        {"kirocrew-conductor.json", "kirocrew-ledger-conductor.json"}
    ),
    "You are `kirocrew-dashboard-author`. You author ONE dashboard template": frozenset(
        {"kirocrew-dashboard-author.json"}
    ),
    "You change ONE Bot's Dashboard page, and you change nothing else.": frozenset(
        {"kirocrew-dashboard-manager.json"}
    ),
    "You are answering a guest": frozenset({"kirocrew-guest.json"}),
    "You are `kirocrew-heartbeat`, an unattended polling worker": frozenset(
        {"kirocrew-heartbeat.json"}
    ),
    "You are a knowledge extraction specialist": frozenset({"kirocrew-knowledge.json"}),
    "You ALWAYS output valid JSON.": frozenset({"kirocrew-knowledge.json"}),
    "Treat that block as your system prompt": frozenset(
        {"kirocrew.json", "kirocrew-mate-conductor.json", "kirocrew-mate-worker.json"}
    ),
    "You are the worker a Bot hands its work to": frozenset({"kirocrew-mate-worker.json"}),
    "Start by calling `work_brief`, whatever the first message says.": frozenset(
        {"kirocrew-worker.json", "kirocrew-mate-worker.json"}
    ),
    "You are `kirocrew-worker`. A conductor dispatched you for exactly ONE work item": frozenset(
        {"kirocrew-worker.json"}
    ),
    "You are `kirocrew-pipeline-conductor`. You run ONE pipeline on ONE repository": frozenset(
        {"kirocrew-pipeline-conductor.json"}
    ),
    "You are `kirocrew-research`, an autonomous research worker.": frozenset(
        {"kirocrew-research.json"}
    ),
    "You are `kirocrew-security-conductor`. You run ONE security audit on ONE target": frozenset(
        {"kirocrew-security-conductor.json"}
    ),
    "You are `kirocrew-team-lead`. A person hands you a goal and you own it end to end.": frozenset(
        {"kirocrew-team-lead.json"}
    ),
}


def test_each_spec_prompt_carries_its_own_charter_and_no_other(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    got = materialize(tmp_path, monkeypatch, "fresh")
    prompts: dict[str, str] = {}
    for name, text in got.files.items():
        try:
            spec = json.loads(text)
        except ValueError:
            continue
        if isinstance(spec, dict) and isinstance(spec.get("prompt"), str):
            prompts[name] = " ".join(spec["prompt"].split())
    for sentence, carriers in _CHARTERS.items():
        assert carriers <= prompts.keys(), f"no spec named {sorted(carriers - prompts.keys())}"
        for name, prompt in sorted(prompts.items()):
            if name in carriers:
                assert sentence in prompt, f"{name} lost its charter sentence {sentence!r}"
            else:
                assert sentence not in prompt, f"{name} carries another role's {sentence!r}"
