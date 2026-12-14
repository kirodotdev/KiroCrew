"""The two on-disk forms of an agent spec, and the one parser for both.

kiro-cli reads an agent from ``~/.kiro/agents/<name>.json``. The v3 engine (KAS,
and Kiro IDE) also reads ``<name>.md``: YAML frontmatter carrying the same fields
as the JSON object, with the markdown body as the agent's system prompt. Both are
the same spec in a different serialization, so every scan of an agents directory
goes through this module rather than a bare ``glob("*.json")`` -- a scan that
sees only one form lists an agent kiro-cli would run, or projects onto KAS an
agent that is not there.

This is a leaf module on purpose: it imports nothing from ``kiro_crew`` except
the leaves :mod:`kiro_crew.user_json` and :mod:`kiro_crew.yaml_safe`, so the config loader, the MCP gateway rewriter and the discovery cache can all reach it
without an import cycle. It parses bytes it is handed and never opens a file --
the hardened read (size cap, sensitive-symlink refusal) stays with the caller.

``<name>.json`` beside ``<name>.md`` is one agent authored twice -- the JSON twin
is the workaround users kept while only JSON was read -- and the JSON wins:
the iterator drops the shadowed markdown file, so every consumer sees one
agent, and the roster warns so the author knows which file is live. Two
files of the SAME form declaring one name stay an ambiguity for the callers
that already refuse it.

A markdown spec is one file, so the body IS the prompt. When the body has
content it is the prompt even if the frontmatter also declares ``prompt``; a
frontmatter ``prompt`` is honoured only for a body-less file, so a spec that
points at a ``file://`` prompt still resolves. The frontmatter must be a
mapping; ``---`` opens it at byte 0 (after an optional UTF-8 BOM, which a
Windows editor adds and which would otherwise turn the whole document into
prose) and a line that is exactly ``---`` closes it, so a ``---junk`` line is
body text and configuration never leaks into the prompt.
"""

from __future__ import annotations

import codecs
import hashlib
import json
import math
import os
import re
from pathlib import Path
from typing import Any

import yaml  # type: ignore[import-untyped]

from kiro_crew.user_json import loads_user_json, loads_user_jsonc
from kiro_crew.yaml_safe import NoAliasSafeLoader

#: Suffixes an agents directory entry may carry, lower-case. ``.json`` is the
#: kiro-cli form; ``.md`` is the markdown form.
JSON_SUFFIX = ".json"
MARKDOWN_SUFFIX = ".md"
AGENT_SPEC_SUFFIXES: tuple[str, ...] = (JSON_SUFFIX, MARKDOWN_SUFFIX)
NATIVE_SKILL_ALIAS_PREFIX = "kirocrew-skill-view-"
#: Prefix of the launch copy a palette-opened app agent runs under on kiro-cli
#: (:mod:`kiro_crew.apps.agent_launch`). Reserved like the skill-view prefix: a
#: checkout may not claim it, and no roster offers it.
APP_AGENT_LAUNCH_PREFIX = "kirocrew-app-launch-"

#: The ``kirocrew-skill-view-*`` alias count at or above which the projection
#: stops minting new views and falls back to the authored agent, and which the
#: doctor's backlog warning flags. It lives here, in the leaf that owns the
#: alias prefix, so the ACP projection and the doctor (via ``cli_doctor``) share
#: one number without the doctor importing the ACP layer -- the agent-SDK import
#: boundary (``.github/agent-sdk-boundary-baseline.txt``) is shrink-only, and the
#: doctor is a baselined consumer. See
#: :data:`kiro_crew.acp.skill_projection.SKILL_VIEW_PROJECTION_CEILING`.
#:
#: Every view is a row in the Kiro IDE's agent drop-down (it lists the same
#: directory), so the number is sized to keep that list short, not only to keep
#: kiro-cli's start cheap: a view is pruned as soon as its session ends, so the
#: steady state is the live sessions' views, and this is the backstop above it.
#: Measured before it was set: a heavily used host with 34 authored agents held
#: 35 views (global agents share one view across workspaces; only a project
#: agent, or a workspace with its own inheritance setting, mints more). Past the
#: ceiling a spawn falls back to the authored agent, so it is set well above
#: that -- a host that trips it has several workspaces' worth of distinct views
#: live at once, or a leak the doctor names.
#:
#: This is the FLOOR of the ceiling: :func:`skill_view_ceiling` raises it to
#: :data:`SKILL_VIEW_CEILING_PER_AGENT` views per authored agent, because one
#: view per agent is the steady state, so a fixed number below that trips on a
#: host with many agents before anything has leaked.
SKILL_VIEW_PROJECTION_CEILING = 128

#: How many views per authored agent the ceiling allows: the agent's current
#: view plus room for one more generation while an edit's old view drains.
SKILL_VIEW_CEILING_PER_AGENT = 2

# A bound on the authored-agent scan, so one huge directory cannot stall a spawn.
_AUTHORED_AGENT_SCAN_LIMIT = 65536


def count_authored_agent_files(directory: Path) -> int:
    """How many authored agent specs (either form, not skill views) *directory* holds.

    One bounded ``os.scandir`` over regular files by name only, so the
    projection and the doctor size the ceiling from the same number. A
    ``.json``/``.md`` pair with one stem is one agent. An unreadable directory
    counts zero, which leaves the ceiling at its floor.
    """
    stems: set[str] = set()
    seen = 0
    try:
        with os.scandir(directory) as entries:
            for entry in entries:
                seen += 1
                if seen > _AUTHORED_AGENT_SCAN_LIMIT:
                    break
                name = entry.name
                if (
                    is_agent_spec_name(name)
                    and not is_native_skill_alias_name(name)
                    and entry.is_file(follow_symlinks=False)
                ):
                    stems.add(spec_stem(name).casefold())
    except OSError:
        return 0
    return len(stems)


def skill_view_ceiling(authored_agents: int, floor: int = SKILL_VIEW_PROJECTION_CEILING) -> int:
    """The skill-view count at which projection falls back to authored agents.

    *floor* when a host has few agents, otherwise
    :data:`SKILL_VIEW_CEILING_PER_AGENT` views per authored agent.
    """
    return max(floor, SKILL_VIEW_CEILING_PER_AGENT * max(authored_agents, 0))


_FRONTMATTER_CLOSE_RE = re.compile(r"^---[ \t]*\r?$", re.MULTILINE)


class _FrontmatterLoader(NoAliasSafeLoader):
    """``SafeLoader`` that yields a JSON-shaped TREE and nothing else.

    The parsed frontmatter is re-serialized as JSON on every consuming path
    (the KAS projection, the dashboard roster, the rewriter's overlay), so a
    document JSON cannot carry is not a quirk but a crash there. Two features of
    YAML have no JSON form and are removed at the loader rather than detected
    afterwards:

    * **Aliases** (``*name``) are refused at compose time by the shared base,
      with a refusal that names the alias and says what to write instead; an
      ``&name`` anchor nothing references parses as its plain value. An alias
      is a shared reference, and a shared reference is what makes a document a graph: a self-reference recurses forever, and a chain of
      shared containers expands exponentially when it is serialized -- which
      every consumer does. Without aliases the loaded value is a tree whose
      size is bounded by the file's, so the validation below is one linear
      walk with no identity tracking. An agent spec has no use for an alias
      that a repeated literal does not serve.
    * **Timestamps**: PyYAML's 1.1 resolver turns an unquoted ISO date
      (``args: [YYYY-MM-DD]``) into ``datetime.date``; kiro-cli's own YAML
      reader has no date type and reads the same scalar as the string the
      author typed, so the timestamp constructor is replaced to do the same.

    Anything else that is not JSON (an explicit ``!!binary`` / ``!!set``, a
    non-string key, an infinity) is rejected by :func:`_require_json_shape`
    after loading rather than mapped, since there is no faithful mapping.
    """

    def alias_problem(self, anchor: str) -> str:
        return (
            f"aliases (*{anchor}) are not supported in agent frontmatter; "
            "repeat the value instead"
        )


def _construct_timestamp_as_text(loader: yaml.SafeLoader, node: yaml.Node) -> str:
    return loader.construct_scalar(node)  # type: ignore[arg-type]


_FrontmatterLoader.add_constructor("tag:yaml.org,2002:timestamp", _construct_timestamp_as_text)


def _require_json_shape(value: Any, where: str) -> None:
    """Raise ``ValueError`` unless *value* is a finite JSON document.

    JSON values only: ``dict`` with ``str`` keys, ``list``, ``str``, ``bool``,
    ``int``, finite ``float``, ``None``. The loader admits no aliases, so *value*
    is a tree and one pass over it is linear in the file size; a depth the
    interpreter cannot recurse is caught by the caller. *where* names the
    offending key path in the error, since the author has to find it in a file
    whose other fields all parsed.
    """
    if value is None or isinstance(value, (str, bool, int)):
        return
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError(f"frontmatter value at {where} is not a finite number")
        return
    if isinstance(value, dict):
        for key, item in value.items():
            if not isinstance(key, str):
                raise ValueError(f"frontmatter key {key!r} at {where} is not a string; quote it")
            _require_json_shape(item, f"{where}.{key}")
        return
    if isinstance(value, list):
        for index, item in enumerate(value):
            _require_json_shape(item, f"{where}[{index}]")
        return
    raise ValueError(
        f"frontmatter value at {where} is a YAML {type(value).__name__}, which has no JSON form"
    )


def spec_suffix(name: str | Path) -> str | None:
    """The spec suffix of *name* (``.json`` / ``.md``), or ``None`` for neither.

    Case-insensitive: a case-insensitive filesystem serves ``Foo.JSON`` to a
    ``glob("*.json")`` consumer, so the check here must match what a scan sees.
    """
    # Anything path-like with a ``.name`` is accepted, not only ``Path``: the
    # hardened reader is handed duck-typed paths on some platforms' probe gates.
    lowered = (name if isinstance(name, str) else name.name).lower()
    for suffix in AGENT_SPEC_SUFFIXES:
        if lowered.endswith(suffix):
            return suffix
    return None


def is_agent_spec_name(name: str) -> bool:
    """Whether a directory entry name is an agent spec of either form."""
    return spec_suffix(name) is not None


def is_native_skill_alias_name(name: str) -> bool:
    """Whether a directory entry name is a managed skill-view alias.

    The one predicate behind every walk that leaves the aliases out: the roster
    (:func:`iter_agent_spec_files`) and the stat-only fingerprints the discovery
    caches revalidate on (``agent_discovery._iter_spec_entries``). An alias is a
    projection of a spec the roster already lists, so a fingerprint that counted
    it would move on writes the roster cannot see and would cost one ``stat``
    per alias per call. The prefix holds no dot, so the test on the full name is
    the test on the stem.
    """
    return name.startswith(NATIVE_SKILL_ALIAS_PREFIX)


def is_app_agent_launch_name(name: str) -> bool:
    """Whether *name* (an agent name or a directory entry name) is an app launch copy.

    Unlike a skill-view alias, a launch copy stays in the directory walks: it is
    the spec kiro-cli runs, so every reader that resolves the running agent by
    name must find it. Only the rosters leave it out
    (``agent_discovery.is_internal_agent_spec``).
    """
    return name.startswith(APP_AGENT_LAUNCH_PREFIX)


def is_markdown_spec(path: str | Path) -> bool:
    """Whether *path* is the markdown form."""
    return spec_suffix(path) == MARKDOWN_SUFFIX


def spec_stem(name: str) -> str:
    """The filename with its spec suffix removed; *name* unchanged otherwise."""
    suffix = spec_suffix(name)
    return name[: -len(suffix)] if suffix else name


def _has_json_twin(directory: Path, md: Path, json_stems: set[str]) -> bool:
    """Whether ``<md.stem>.json`` names an existing entry beside *md*.

    The stem set answers the exact-case twin. The filesystem answers the rest:
    on a case-insensitive filesystem (Windows, macOS by default) ``Foo.json``
    and ``foo.md`` are twins too -- their ``<stem>.json`` overlays would be ONE
    file there, so the second overlay written would hand one agent the other's
    MCP servers -- and the only authority on which names collide is the
    filesystem itself, asked for the name this file's overlay would take. On a
    case-sensitive filesystem the probe misses and the two stay distinct
    agents, which is what their distinct overlay files are.
    """
    if md.stem in json_stems:
        return True
    return (directory / f"{md.stem}{JSON_SUFFIX}").exists()


def _split_spec_files(directory: Path, *, strict: bool = False) -> tuple[list[Path], list[Path]]:
    """``(live, shadowed)``: every spec file, with ``<stem>.md`` beside ``<stem>.json`` set aside."""
    if strict:
        json_files, md_files = _listed_spec_files(directory)
    else:
        json_files = list(directory.glob(f"*{JSON_SUFFIX}"))
        md_files = list(directory.glob(f"*{MARKDOWN_SUFFIX}"))
    json_stems = {p.stem for p in json_files}
    live = list(json_files)
    shadowed: list[Path] = []
    for path in md_files:
        (shadowed if _has_json_twin(directory, path, json_stems) else live).append(path)
    return live, shadowed


def _listed_spec_files(directory: Path) -> tuple[list[Path], list[Path]]:
    """The ``*.json`` and ``*.md`` entries of *directory* from one ``os.scandir`` pass.

    Selects the names ``Path.glob`` would (case-insensitively on Windows, as its
    platform default does), but lets an ``OSError`` from the listing propagate:
    ``Path.glob`` swallows it and yields nothing, the same answer as an empty
    directory.
    """
    with os.scandir(directory) as entries:
        names = [entry.name for entry in entries]
    json_files = [directory / n for n in names if os.path.normcase(n).endswith(JSON_SUFFIX)]
    md_files = [directory / n for n in names if os.path.normcase(n).endswith(MARKDOWN_SUFFIX)]
    return json_files, md_files


def iter_agent_spec_files(directory: Path, *, ordered: bool = True) -> list[Path]:
    """Every live spec file in *directory*, both forms.

    A ``<stem>.md`` whose ``<stem>.json`` twin exists is NOT returned: the JSON
    wins (see the module docstring), and :func:`shadowed_markdown_specs` names
    the files this dropped. The directory is listed with ``Path.glob``, which
    yields nothing when the listing itself fails; :func:`iter_agent_spec_files_strict`
    raises that ``OSError`` instead. *ordered* sorts by full
    name so the order is stable across platforms; ``ordered=False`` keeps the
    directory's native order, JSON entries first, for the first-match resolvers
    that scan on the event loop and stop at the first hit.
    """
    live, _shadowed = _split_spec_files(directory)
    live = [path for path in live if not is_native_skill_alias_name(path.name)]
    return sorted(live) if ordered else live


def iter_agent_spec_files_strict(directory: Path) -> list[Path]:
    """:func:`iter_agent_spec_files`, sorted, raising the ``OSError`` of a failed listing.

    For a caller that must not read a listing that failed as an empty directory.
    """
    live, _shadowed = _split_spec_files(directory, strict=True)
    return sorted(path for path in live if not is_native_skill_alias_name(path.name))


def shadowed_markdown_specs(directory: Path) -> list[Path]:
    """The ``<stem>.md`` files a ``<stem>.json`` twin hides, sorted; ``[]`` on a walk error."""
    try:
        _live, shadowed = _split_spec_files(directory)
    except OSError:
        return []
    return sorted(shadowed)


def agent_spec_candidates(directory: Path, name: str) -> list[Path]:
    """The direct-filename paths ``<name>.json`` and ``<name>.md``, existing or not.

    JSON first, so a caller that takes the first existing candidate applies the
    JSON-wins rule for a twin without restating it.
    """
    return [directory / f"{name}{suffix}" for suffix in AGENT_SPEC_SUFFIXES]


def opens_frontmatter_fence(text: str) -> bool:
    """Whether *text* opens with a frontmatter fence: BOM aside, a ``---`` line.

    The rule that separates a markdown SPEC from a plain markdown document (a
    README, a shared prompt fragment) in an agents directory. It is only the
    OPENING test: a document whose fence opens and never closes announced
    itself as a spec, and :func:`split_markdown_spec` still refuses to split it.
    """
    if text.startswith("\ufeff"):
        text = text[1:]
    return text.startswith(("---\n", "---\r\n"))


def markdown_head_is_fenceless(head: bytes, *, complete: bool) -> bool:
    """Whether the first bytes of a markdown file PROVE it has no opening fence.

    *head* is the file's first bytes and *complete* says whether they are the
    whole file. ``True`` only when the head decodes as the UTF-8 that
    :func:`parse_agent_spec_bytes` reads every spec as and the decoded text
    does not open with a fence (:func:`opens_frontmatter_fence`). Everything
    else is ``False``, because a caller asks this to decide whether a file its
    strict reader refused may be SKIPPED as not-a-spec, and a head that cannot
    be judged is unknown, not ignorable:

    * bytes that are not UTF-8 -- a UTF-16 or UTF-32 BOM (``0xFF``/``0xFE`` are
      never UTF-8 bytes), a Latin-1 byte, a file that ends inside a multibyte
      sequence: the parser could not decode it either, so nothing here can say
      what fence test it would have applied;
    * a NUL character, which no markdown document carries.

    A multibyte character cut at the end of an incomplete head is held back,
    not raised: the head is decoded with ``final=complete``.
    """
    try:
        text = codecs.getincrementaldecoder("utf-8")().decode(head, final=complete)
    except UnicodeDecodeError:
        return False
    if "\x00" in text:
        return False
    return not opens_frontmatter_fence(text)


def split_markdown_spec(text: str) -> tuple[str, str] | None:
    """Split a markdown spec into ``(frontmatter_yaml, body)``.

    ``None`` when the document does not open with a frontmatter fence -- a plain
    markdown file dropped into the agents directory is not a spec and must not
    be listed as one. A fence with no closing line is also ``None``: the whole
    file would otherwise parse as YAML and a prompt would be mistaken for config.
    """
    if not opens_frontmatter_fence(text):
        return None
    if text.startswith("\ufeff"):
        text = text[1:]
    first_newline = text.index("\n")
    close = _FRONTMATTER_CLOSE_RE.search(text, first_newline + 1)
    if close is None:
        return None
    frontmatter = text[first_newline + 1 : close.start()]
    body = text[close.end() :]
    if body.startswith("\r\n"):
        body = body[2:]
    elif body.startswith("\n"):
        body = body[1:]
    return frontmatter, body


def _load_frontmatter(text: str) -> Any:
    """Parse ONE YAML document with :class:`_FrontmatterLoader`.

    Driving the loader instance is what ``yaml.load`` does with an explicit
    ``Loader=``, so the parse is identical -- but the SafeLoader subclass is the
    only construction path here, with no ``yaml.load`` call whose safety a
    reader (or a scanner keyed on the call name) has to infer from the
    ``Loader=`` argument. The repo's ``test_yaml_safe_loading`` guard pins that.
    """
    loader = _FrontmatterLoader(text)
    try:
        return loader.get_single_data()
    finally:
        loader.dispose()


def parse_markdown_spec(text: str) -> dict[str, Any]:
    """Parse a markdown spec into the same dict shape a JSON spec loads to.

    Raises ``ValueError`` -- the same class ``json.loads`` raises for a bad
    JSON spec -- when the fence is missing or unclosed, the frontmatter is not
    valid YAML, is valid YAML that is not a mapping, or holds a value JSON
    cannot carry (see :class:`_FrontmatterLoader`). The safe loader only: the
    agents directory is user-writable and shared with other tools.
    """
    parts = split_markdown_spec(text)
    if parts is None:
        raise ValueError("markdown agent spec has no closed '---' frontmatter fence")
    frontmatter, body = parts
    try:
        loaded = _load_frontmatter(frontmatter) if frontmatter.strip() else {}
    except yaml.YAMLError as exc:
        raise ValueError(f"markdown agent spec frontmatter is not valid YAML: {exc}") from exc
    except RecursionError as exc:
        # The shared loader refuses nesting past its cap as a YAMLError above, so
        # the composer stays far from the stack limit; this stays the last line.
        raise ValueError("markdown agent spec frontmatter is nested too deeply") from exc
    if loaded is None:
        loaded = {}
    if not isinstance(loaded, dict):
        raise ValueError("markdown agent spec frontmatter is not a mapping")
    try:
        _require_json_shape(loaded, "frontmatter")
    except RecursionError as exc:
        raise ValueError("markdown agent spec frontmatter is nested too deeply") from exc
    except ValueError as exc:
        raise ValueError(f"markdown agent spec {exc}") from exc
    spec: dict[str, Any] = dict(loaded)
    tools = spec.get("tools")
    if isinstance(tools, str) and tools.strip() != "*":
        # The v3 loader accepts ``tools: read, write`` as a comma-separated
        # string as well as a YAML list; the JSON shape is the list, so the
        # string is normalized here and every consumer sees one shape. An
        # empty string means no tools, which the JSON form spells by omission.
        entries = [t.strip() for t in tools.split(",") if t.strip()]
        if entries:
            spec["tools"] = entries
        else:
            spec.pop("tools")
    if body.strip():
        # Leading blank lines are the gap authors leave after the fence, not
        # prompt text; trailing whitespace is kept as written.
        spec["prompt"] = body.lstrip("\r\n")
    return spec


def parse_agent_spec_text(text: str, path: str | Path, *, as_written: bool = False) -> Any:
    """Parse *text* as the spec form *path*'s suffix names.

    Returns whatever the document holds -- callers reject a non-dict exactly as
    they did for JSON -- and raises ``ValueError`` for either form's syntax
    errors, so one ``except ValueError`` covers both. A path with neither
    suffix is parsed as JSON, the historical behaviour of every caller.

    *as_written* skips the ``excludedTools`` reading below, for a checker that
    reports the shape the file holds (``kirocrew agent validate``).
    """
    spec = parse_markdown_spec(text) if is_markdown_spec(path) else loads_user_json(text)
    if not as_written and isinstance(spec, dict) and isinstance(spec.get("excludedTools"), str):
        # A hand-written ``"excludedTools": "@server"`` is a deny list in the wrong
        # shape. Every reader takes a non-list as "nothing excluded", so it would
        # silently grant what the operator meant to withhold. Read it as the
        # comma-separated list the markdown ``tools`` string already is. The key
        # stays even when empty: kiro-cli tells the v3 format by the key alone.
        # It is still a mistake: validate reports it, and kiro-cli reads the file.
        spec["excludedTools"] = [t.strip() for t in spec["excludedTools"].split(",") if t.strip()]
    return spec


def parse_agent_spec_bytes(raw: bytes, path: str | Path, *, as_written: bool = False) -> Any:
    """:func:`parse_agent_spec_text` over UTF-8 bytes; ``UnicodeDecodeError`` propagates."""
    return parse_agent_spec_text(raw.decode("utf-8"), path, as_written=as_written)


# MCP env keys whose VALUE a launcher re-stamps on every launch (a per-launch
# nonce, not a credential the agent's grants depend on), so a changed value is no
# change. Every other env value counts: a rotated credential is a different grant.
# Extended, never narrowed, by ``KIROCREW_SKILL_VIEW_VOLATILE_ENV`` (comma-separated
# key names), for a launcher this list does not know yet. Lives here, beside the
# spec parser, because both the ACP skill views and the worker-spec freshness gate
# hash ``mcpServers`` and must leave out the same keys -- the gate cannot import
# the ACP layer to ask. So a key listed here must be one the launcher writes into
# every agent spec it manages, the worker's included, or the worker keeps an old value.
_VOLATILE_ENV_KEYS_DEFAULT = frozenset({"AIM_CREDS_AGENT_INJECTION"})
_VOLATILE_ENV_VAR = "KIROCREW_SKILL_VIEW_VOLATILE_ENV"


def volatile_env_keys() -> frozenset[str]:
    """The MCP env keys whose values identity digests and fingerprints ignore (see above)."""
    extra = os.environ.get(_VOLATILE_ENV_VAR, "")
    return _VOLATILE_ENV_KEYS_DEFAULT | {k.strip() for k in extra.split(",") if k.strip()}


#: What a volatile env value hashes as. A fixed marker rather than omission, so the
#: key's presence is still part of the fingerprint while its per-launch value is not.
_VOLATILE_VALUE_SENTINEL = "<volatile>"


def without_volatile_mcp_entry_env(entry: Any, volatile: frozenset[str] | None = None) -> Any:
    """One ``mcpServers`` entry with its per-launch env nonce VALUES replaced.

    The per-entry half of :func:`without_volatile_mcp_env`, for a hash of one
    declared server (the MCP declaration watch's launch digest,
    ``mcp_gateway.folder_use._launch_digest``). The same list and the same marker,
    so the two cannot disagree about what a changed value is. An entry that is not
    a dict, has no ``env`` dict or holds no listed key is returned as it is.
    *volatile* is :func:`volatile_env_keys` when omitted; a caller hashing many
    entries passes one read.
    """
    env = entry.get("env") if isinstance(entry, dict) else None
    if not isinstance(env, dict):
        return entry
    if volatile is None:
        volatile = volatile_env_keys()
    if not any(str(key) in volatile for key in env):
        return entry
    return {
        **entry,
        "env": {
            key: (_VOLATILE_VALUE_SENTINEL if str(key) in volatile else value)
            for key, value in env.items()
        },
    }


def without_volatile_mcp_env(document: dict[str, Any]) -> dict[str, Any]:
    """*document* with per-launch MCP env nonce VALUES replaced, so they cannot move a hash.

    A launcher may re-stamp a nonce into an ``mcpServers`` entry's ``env`` on every
    session launch (``AIM_CREDS_AGENT_INJECTION`` is written into every agent spec the
    launcher manages). A nonce is not a grant: the ACP skill views already leave those
    keys out of their identity digests through :func:`volatile_env_keys`, and a hash
    taken through this follows the same list.

    Only the VALUE is normalized; the key stays in the hash, so a document that drops
    the key altogether still hashes differently. Every other env value still counts: a
    rotated credential is a different grant.
    """
    servers = document.get("mcpServers")
    if not isinstance(servers, dict):
        return document
    volatile = volatile_env_keys()
    stripped = {
        name: without_volatile_mcp_entry_env(entry, volatile) for name, entry in servers.items()
    }
    return {**document, "mcpServers": stripped}


def mcp_file_digest(raw: bytes) -> bytes:
    """SHA-256 of one MCP config file, with the value of a per-launch env nonce left out.

    What tells whether a file the agent specs are built from was edited: the default
    agent's session start and the MCP declaration watch compare it with an earlier
    answer and rebuild the specs when it differs. Hashing the nonce made every launch
    read as an edit, so the specs were rebuilt after each one. Only that value is left
    out (:func:`without_volatile_mcp_env`): the key itself, every other ``env`` value
    and the rest of the file still count. A file that holds no such key, or that does
    not parse, is hashed as its bytes.
    """
    try:
        data = loads_user_jsonc(raw.decode("utf-8"))
    except (ValueError, RecursionError):
        return hashlib.sha256(raw).digest()
    if not isinstance(data, dict):
        return hashlib.sha256(raw).digest()
    stable = without_volatile_mcp_env(data)
    if stable == data:
        return hashlib.sha256(raw).digest()
    # Key order is kept, so a reordered file still reads as changed.
    return hashlib.sha256(json.dumps(stable, separators=(",", ":")).encode("ascii")).digest()
