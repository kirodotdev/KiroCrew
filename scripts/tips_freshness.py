#!/usr/bin/env python3
"""tips_freshness.py -- find tips that name a UI thing that is gone or moved.

A tip is English text in ``src/kiro_crew/data/tips_curated.json`` or
``tips_exploratory.json``. It names things a user must find: a bold UI label,
a ``Settings > A > B`` path, a ``kirocrew ...`` command, a config key, a
button route, a shortcut action. Nothing used to tie those names to the code,
so a rename left the tip lying. Two commands close the gap.

``check`` fails when a name in any tip does not resolve at HEAD, and applies each
bank's own rules: card tips (``tips_curated.json``) are action-first with an optional
route button; thinking-row tips (``tips_exploratory.json``) are one line of at most 160
characters with no button and no spelled chord. It is data driven: the references come from the tip text itself, so a new tip is covered
without a code edit. ``test/test_tips_freshness.py`` runs it on every PR.

``release-report --since <tag>`` compares the UI strings, the settings registry
and the routes at that tag with HEAD, and lists every tip that names something
which was renamed, moved or removed in between, with a suggested fix. Run it
when you cut a release (``docs/build/release.md``, "Tip bank").

Not checked, a person reads these: whether the words around a name are still true; the
chord text of a shortcut (``⌘K``); a command's arguments (only the command words are
resolved); that a ``?tab=`` / ``?view=`` value or a Settings page belongs to the page it
is attached to (it only has to be used by the dashboard); where a redirect lands.

Stdlib only. The ``check`` command also imports ``kiro_crew`` (config keys) and
runs ``python -m kiro_crew <command> --help`` (CLI commands).
"""

from __future__ import annotations

import argparse
import functools
import json
import os
import re
import subprocess
import sys
import tempfile
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import parse_qs, urlparse

ROOT = Path(__file__).resolve().parents[1]
BANK_FILES = {
    "curated": "src/kiro_crew/data/tips_curated.json",
    "exploratory": "src/kiro_crew/data/tips_exploratory.json",
}
CONTEXT_FILE = "src/kiro_crew/data/tips_context.json"
CATALOG_FILES = ("website/src/i18n/locales/en.json", "website/src/i18n/locales/en.manual.json")
REGISTRY_FILE = "website/src/components/commandPalette/settingsRegistry.gen.ts"
APP_FILE = "website/src/App.tsx"
SHORTCUT_FILES = ("website/src/lib/shortcutRegistry.ts", "website/src/hooks/useTipShortcutCaps.ts")

# Optional tags on a bank entry. Absent means the default. The public loaders skip an
# entry tagged "internal"; nothing else reads them yet.
TIP_AUDIENCES = ("internal", "external", "all")
TIP_SURFACES = ("crew", "universal")
DEFAULT_AUDIENCE = "all"
DEFAULT_SURFACE = "crew"

# Tabs whose label is not at settings.tabs.<tab>.label (see settingsTabLabel.ts).
_IRREGULAR_TAB_NAMES = ("privacy", "session-environments")
_IRREGULAR_TAB_KEYS = ("privacyDisclosure.settingsLabel", "sessionEnvironments.title")
# Catch-all routes match any path, so they say nothing about a tip's button.
_CATCH_ALL_ROUTES = ("*", "/:builtinApp/*")

Reader = Callable[[str], "str | None"]
Ref = tuple[str, object]  # (kind, value)


@dataclass(frozen=True)
class Finding:
    tip_id: str
    bank: str
    problem: str
    fix: str = ""

    def line(self) -> str:
        tail = f" -> {self.fix}" if self.fix else ""
        return f"- `{self.tip_id}` ({self.bank}): {self.problem}{tail}"


# --------------------------------------------------------------------------- reading


def worktree_reader(root: Path = ROOT) -> Reader:
    def read(rel: str) -> str | None:
        try:
            return (root / rel).read_text(encoding="utf-8")
        except OSError:
            return None

    return read


def git_reader(ref: str, root: Path = ROOT) -> Reader:
    def read(rel: str) -> str | None:
        done = subprocess.run(
            ["git", "show", f"{ref}:{rel}"],
            cwd=root,
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        )
        return done.stdout if done.returncode == 0 else None

    return read


def norm(text: str) -> str:
    """A label as compared: no placeholders, collapsed spaces, no end punctuation, case-folded."""
    text = re.sub(r"\{\{[^}]*\}\}", "", text)
    return re.sub(r"\s+", " ", text).strip(" .…:?!+").casefold()


def _flatten(node: object, prefix: str, out: dict[str, str]) -> None:
    if isinstance(node, dict):
        for key, value in node.items():
            _flatten(value, f"{prefix}.{key}" if prefix else key, out)
    elif isinstance(node, str):
        out[prefix] = node


def _json(text: str | None) -> dict:
    try:
        data = json.loads(text) if text else {}
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


@dataclass
class Snapshot:
    """What the dashboard calls things at one commit."""

    catalog: dict[str, str] = field(default_factory=dict)  # English string by dotted key
    registry: list[dict] = field(default_factory=list)  # settings registry entries
    routes: dict[str, str] = field(default_factory=dict)  # route pattern -> page | redirect
    shortcuts: frozenset[str] = frozenset()
    banks: dict[str, list[dict]] = field(default_factory=dict)
    context: dict = field(default_factory=dict)

    @property
    def has_website(self) -> bool:
        return bool(self.catalog and self.registry and self.routes)

    @functools.cached_property
    def known(self) -> frozenset[str]:
        """Every label a user can see: catalog strings and registry labels, plus the
        part before ' (' so 'Split View' matches 'Split View (Session Grid)'."""
        out: set[str] = set()
        for text in [*self.catalog.values(), *(e.get("label", "") for e in self.registry)]:
            n = norm(text)
            out.add(n)
            if " (" in n:
                out.add(n.split(" (")[0])
        return frozenset(out)

    @functools.cached_property
    def tab_keys(self) -> dict[str, str]:
        """Settings tab key (as the registry names it) -> catalog key of its display name."""
        out = {}
        for key in self.catalog:
            m = re.fullmatch(r"settings\.tabs\.([A-Za-z0-9]+)\.label", key)
            if m:
                out[re.sub(r"[A-Z]", lambda c: "-" + c.group().lower(), m.group(1))] = key
        out.update(zip(_IRREGULAR_TAB_NAMES, _IRREGULAR_TAB_KEYS))
        return {tab: key for tab, key in out.items() if key in self.catalog}

    @functools.cached_property
    def tab_labels(self) -> dict[str, str]:
        """Settings tab key (as the registry names it) -> display name."""
        return {tab: self.catalog[key] for tab, key in self.tab_keys.items()}

    def registry_tabs(self, label: str) -> set[str]:
        """The settings tabs holding a control called *label* (exact, or before ' (')."""
        n = norm(label)
        return {
            e["tab"]
            for e in self.registry
            if e.get("label") and n in (norm(e["label"]), norm(e["label"]).split(" (")[0])
        }

    def entry(self, anchor: str) -> dict | None:
        """The registry entry a ``highlight=`` anchor names (``key:<configKey>`` or an id)."""
        if anchor.startswith("key:"):
            return next((e for e in self.registry if e.get("configKey") == anchor[4:]), None)
        return next((e for e in self.registry if e.get("id") == anchor), None)

    def route_kind(self, path: str) -> str | None:
        """'page', 'redirect' or None for a dashboard path."""
        for pattern, kind in self.routes.items():
            if pattern in _CATCH_ALL_ROUTES:
                continue
            rx = re.escape(pattern).replace(r"/\*", "(?:/.*)?").replace(r"\*", ".*")
            rx = re.sub(r"/(?:\\:|:)[A-Za-z]+\\\?", "(?:/[^/]+)?", rx)
            rx = re.sub(r"(?:\\:|:)[A-Za-z]+", "[^/]+", rx)
            if re.fullmatch(rx, path):
                return kind
        return None

    def is_page(self, tab: str, label: str) -> bool:
        """True when *label* names a page of the tab ("Chat > Model" for the `models`
        page), which is not a control and has no registry row of its own."""
        pages = {s.replace("-", " ").rstrip("s") for s in self.settings_subs(tab)}
        return norm(label).rstrip("s") in pages

    def settings_subs(self, tab: str) -> set[str]:
        return {(e.get("params") or {}).get("sub") for e in self.registry if e["tab"] == tab} - {
            None
        }


def load_snapshot(read: Reader) -> Snapshot:
    catalog: dict[str, str] = {}
    for rel in CATALOG_FILES:  # en.manual.json wins a collision, as in enCatalog.ts
        _flatten(_json(read(rel)), "", catalog)
    registry: list[dict] = []
    src = read(REGISTRY_FILE)
    if src and "[\n  {" in src:
        try:
            registry = json.loads(src[src.index("[\n  {") : src.rindex("]") + 1])
        except ValueError:
            registry = []
    routes: dict[str, str] = {}
    declarations: list[str] = []
    for line in (read(APP_FILE) or "").splitlines():
        if "<Route" in line:
            declarations.append(line.strip())
        elif (
            declarations
            and declarations[-1].count("\n") < 5
            and not declarations[-1].endswith("/>")
        ):
            declarations[-1] += "\n" + line.strip()  # a declaration wrapped onto the next line
    for text in declarations:
        m = re.search(r'<Route\s[^>]*?\bpath="([^"]+)"', text)
        if m:
            routes[m.group(1)] = "redirect" if re.search(r"Navigate|Redirect", text) else "page"
    shortcut_src = "\n".join(read(rel) or "" for rel in SHORTCUT_FILES)
    aliases = re.search(r"TIP_SHORTCUT_ALIASES[^=]*=\s*\[([^\]]*)\]", shortcut_src)
    shortcuts = frozenset(re.findall(r"\bid: '([a-z0-9-]+)'", shortcut_src)) | frozenset(
        re.findall(r"'([a-z0-9-]+)'", aliases.group(1) if aliases else "")
    )
    banks = {name: list(_json(read(rel)).get("tips") or []) for name, rel in BANK_FILES.items()}
    context = _json(read(CONTEXT_FILE)).get("tips") or {}
    return Snapshot(catalog, registry, routes, shortcuts, banks, context)


# ------------------------------------------------------------------------- extraction

_SPAN = re.compile(r"\*\*(.+?)\*\*|`([^`]+)`")
_SEP = re.compile(r"\s*[›>]\s*")
_CHORD = re.compile(r"[⌘⌥⇧⌃▾]|^(?:Ctrl|Alt|Shift|Cmd|Option)\b")
_KEY = re.compile(r"[a-z][a-z0-9_]*(?:\.[a-z0-9_]+)+")
_FILE_EXT = {"json", "md", "py", "ts", "tsx", "txt", "toml", "yml", "yaml", "sh", "log"}
_TEXT_FIELDS = ("title", "body", "why", "cta_prompt")
# "Type **X** in chat", "ask Crew: **X**": the bold span is what the user types.
_TYPED = re.compile(r"(?:\b[Tt]ype|\b[Aa]sk Crew:?|\b[Ss]ay)\s*$")


def _is_config_key(token: str) -> bool:
    return bool(_KEY.fullmatch(token)) and token.rsplit(".", 1)[1] not in _FILE_EXT


def extract_refs(tip: dict) -> list[Ref]:
    """Every checkable name in one tip: UI labels, paths, commands, keys, routes."""
    refs: list[Ref] = []
    for name in _TEXT_FIELDS:
        for m in _SPAN.finditer(str(tip.get(name) or "")):
            bold, code = m.groups()
            span = (bold or code).strip()
            typed = bool(_TYPED.search(str(tip.get(name))[: m.start()]))
            if span.startswith("kirocrew "):
                words = []
                for tok in span.split()[1:]:
                    if not re.fullmatch(r"[a-z][a-z-]*", tok):
                        break
                    words.append(tok)
                refs.append(("cli", " ".join(words)))
                refs.extend(("config_key", t) for t in span.split() if _is_config_key(t))
            elif code:
                if re.fullmatch(r"/[a-z][a-z-]*", span):
                    refs.append(("slash", span))
                elif _is_config_key(span):
                    refs.append(("config_key", span))
            elif typed or _CHORD.search(span) or not re.search(r"[A-Za-z]", span):
                continue  # text to type, a keystroke or a bare symbol
            elif "›" in span or ">" in span:
                refs.append(("path", tuple(_SEP.split(span.split("→")[0].strip()))))
            elif not span.endswith((".", "?", "!")) and "://" not in span:
                refs.append(("label", span))  # sentence-like bold is a lead-in or a prompt
    action = tip.get("action")
    if isinstance(action, dict) and isinstance(action.get("route"), str):
        refs.append(("route", action["route"]))
    if isinstance(tip.get("shortcut"), str):
        refs.append(("shortcut", tip["shortcut"]))
    return refs


# ---------------------------------------------------------------------------- checks


def _check_path(snap: Snapshot, segs: tuple[str, ...]) -> str | None:
    """A ``Settings > Tab > ... > Control`` or ``Page > Section`` path."""
    labels = segs
    if norm(segs[0]) == "settings" and len(segs) > 1:
        tab = next((k for k, v in snap.tab_labels.items() if norm(v) == norm(segs[1])), None)
        if tab is None:
            return f"Settings tab {segs[1]!r} does not exist"
        labels = segs[2:]
        owners = snap.registry_tabs(segs[-1]) if labels else set()
        if owners and tab not in owners and not snap.is_page(tab, segs[-1]):
            where = ", ".join(sorted(snap.tab_labels.get(t, t) for t in owners))
            return f"{segs[-1]!r} is not under Settings > {segs[1]}; it is under Settings > {where}"
        if owners:
            labels = labels[:-1]
    bad = next((s for s in labels if norm(s) not in snap.known), None)
    return f"{bad!r} is not a label in the dashboard" if bad else None


def _check_route(snap: Snapshot, route: str, corpus: str | None) -> str | None:
    parsed = urlparse(route)
    kind = snap.route_kind(parsed.path)
    if kind is None:
        return f"route {parsed.path!r} is not a dashboard route"
    query = parse_qs(parsed.query)
    parts = parsed.path.strip("/").split("/")
    if parts[0] == "settings":
        if (
            len(parts) > 1
            and parts[1] not in snap.tab_keys
            and parts[1] not in {e["tab"] for e in snap.registry}
        ):
            return f"Settings tab {parts[1]!r} in route {route!r} does not exist"
        sub = parts[2] if len(parts) > 2 else None
        if (
            sub
            and sub not in snap.settings_subs(parts[1])
            and corpus is not None
            and f"'{sub}'" not in corpus
        ):
            return f"Settings page {sub!r} in route {route!r} does not exist"
    elif corpus is not None:
        for name in ("tab", "view"):
            for value in query.get(name, []):
                if f"'{value}'" not in corpus and f'"{value}"' not in corpus:
                    return f"{name}={value!r} in route {route!r} is not used by the dashboard"
    return None


@functools.lru_cache(maxsize=4)
def _config_keys() -> frozenset[str]:
    sys.path.insert(0, str(ROOT / "src"))
    from kiro_crew.config import KiroCrewConfig
    from kiro_crew.dashboard.handlers.core_config_schema import _EDITABLE_CONFIG

    keys = set(_EDITABLE_CONFIG)

    def walk(node: object, prefix: str) -> None:
        if isinstance(node, dict):
            for k, v in node.items():
                walk(v, f"{prefix}.{k}" if prefix else k)
        else:
            keys.add(prefix)

    walk(KiroCrewConfig().to_dict(), "")
    return frozenset(keys)


_CLI_PROBE = """
import contextlib, io, json, sys
from kiro_crew import cli

out = {}
for words in json.loads(sys.argv[1]):
    sys.argv = ["kirocrew", *words.split(), "--help"]
    with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
        try:
            cli.main()
            code = 0
        except SystemExit as exc:
            code = exc.code or 0
    out[words] = code == 0
print(json.dumps(out))
"""
_CLI_KNOWN: dict[str, bool] = {}


def cli_resolve(commands: set[str]) -> None:
    """Ask the real argparse tree, in ONE child process, which commands exist."""
    todo = sorted(c for c in commands if c not in _CLI_KNOWN)
    if not todo:
        return
    env = {**os.environ, "PYTHONPATH": str(ROOT / "src"), "PYTHONDONTWRITEBYTECODE": "1"}
    try:
        with tempfile.TemporaryDirectory() as scratch:  # the child writes nothing into the checkout
            done = subprocess.run(
                [sys.executable, "-c", _CLI_PROBE, json.dumps(todo)],
                capture_output=True,
                text=True,
                encoding="utf-8",
                check=False,
                timeout=60,
                env=env,
                cwd=scratch,
            )
        answers = json.loads(done.stdout.strip().splitlines()[-1])
    except (subprocess.TimeoutExpired, ValueError, IndexError):
        answers = {c: False for c in todo}  # unprovable: report it rather than pass it
    _CLI_KNOWN.update({c: bool(answers.get(c)) for c in todo})


def _cli_ok(words: str) -> bool:
    cli_resolve({words})
    return _CLI_KNOWN[words]


def website_corpus(root: Path = ROOT) -> str:
    """The dashboard's non-test sources, for 'is this literal used anywhere'."""
    files = [p for ext in ("ts", "tsx") for p in (root / "website/src").rglob(f"*.{ext}")]
    return "\n".join(
        p.read_text(encoding="utf-8", errors="replace")
        for p in sorted(files)
        if ".test." not in p.name and "/test/" not in "/" + p.relative_to(root).as_posix()
    )


def check_ref(snap: Snapshot, ref: Ref, corpus: str | None) -> str | None:
    """Why *ref* does not resolve at this snapshot, or None when it does."""
    kind, value = ref
    if kind == "config_key":
        return None if value in _config_keys() else f"config key {value!r} does not exist"
    if kind == "cli":
        return (
            None
            if not value or _cli_ok(str(value))
            else f"command `kirocrew {value}` does not exist"
        )
    if not snap.has_website:
        return None  # a packaged install carries no website/ tree
    if kind == "label":
        return (
            None
            if norm(str(value)) in snap.known
            else f"UI label {value!r} is not in the dashboard"
        )
    if kind == "path":
        return _check_path(snap, value)  # type: ignore[arg-type]
    if kind == "route":
        return _check_route(snap, str(value), corpus)
    if kind == "shortcut":
        return None if value in snap.shortcuts else f"shortcut action {value!r} does not exist"
    if kind == "slash" and corpus is not None:
        return (
            None
            if f"'{value}'" in corpus or f'"{value}"' in corpus
            else f"slash command {value} does not exist"
        )
    return None


# Each bank has its own review rules. Thinking-row tips (exploratory) are one line beside
# "Thinking...", carry no button and never spell a chord; card tips (curated) are
# action-first and may carry a route button. See each file's `_comment`.
_ID = re.compile(r"[a-z0-9][a-z0-9-]{0,63}")
_TAGS = ("audience", "surface")
_CARD_FIELDS = {
    "id",
    "feature",
    "title",
    "body",
    "why",
    "doc",
    "doc_link",
    "cta_prompt",
    "action",
    "source",
}
_THINKING_FIELDS = {"id", "body", "requires", "source", "shortcut"}
_CHORD_TEXT = re.compile(r"[⌘⌥⇧⌃]|\b(?:Ctrl|Alt|Shift|Cmd|Option)\s*\+")


def check_card_rules(tip: dict) -> list[str]:
    """Card (tips_curated.json) rules; the loader drops what fails the first two."""
    out = []
    if not _ID.fullmatch(str(tip.get("id"))):
        out.append("id must be lowercase letters, digits and hyphens")
    for name in ("title", "body"):
        if not str(tip.get(name) or "").strip():
            out.append(f"{name} must not be empty")
    if "source" in tip and not str(tip["source"]).startswith("https://"):
        out.append("'source' must be an https URL")
    sys.path.insert(0, str(ROOT / "src"))
    from kiro_crew.tips import _TIP_FIELD_LIMITS

    for name, limit in _TIP_FIELD_LIMITS.items():  # the loader cuts an over-long field silently
        if len(str(tip.get(name) or "")) > limit:
            out.append(f"{name} is over {limit} characters and the loader would cut it")
    if tip.get("doc"):
        out.append("'doc' is the dismissal identity; a learn-more link goes in 'doc_link'")
    if extra := set(tip) - _CARD_FIELDS - set(_TAGS):
        out.append(f"fields a card tip ignores: {sorted(extra)}")
    action = tip.get("action")
    if action is not None:
        sys.path.insert(0, str(ROOT / "src"))
        from kiro_crew.tips import _sanitize_tip_action

        if _sanitize_tip_action(action) != action:
            out.append("'action' must be {kind: 'route', label, route} with an internal route")
    return out


def check_thinking_rules(tip: dict) -> list[str]:
    """Thinking-row (tips_exploratory.json) rules the loader tests do not pin. The loader's
    own checks (id, 160 characters, `requires`, `source`, id clash with a card tip) are
    pinned in test_tips_exploratory.py; a drafted tip also passes `_clean` before it is added."""
    out = []
    if "action" in tip:
        out.append("a thinking-row tip has no button; drop 'action'")
    if extra := set(tip) - _THINKING_FIELDS - set(_TAGS) - {"action"}:
        out.append(f"fields a thinking-row tip ignores: {sorted(extra)}")
    if _CHORD_TEXT.search(str(tip.get("body"))):
        out.append("never spell a chord; name the action in 'shortcut' and the dashboard draws it")
    return out


def check_tags(tip: dict) -> list[str]:
    out = []
    for name, allowed in (("audience", TIP_AUDIENCES), ("surface", TIP_SURFACES)):
        if name in tip and tip[name] not in allowed:
            out.append(f"{name} {tip[name]!r} must be one of {', '.join(allowed)}")
    return out


def check_head(read: Reader | None = None, corpus: str | None = None) -> list[Finding]:
    """Every tip reference that does not resolve at HEAD, and every bank-rule breach."""
    snap = load_snapshot(read or worktree_reader())
    if corpus is None and snap.has_website:
        corpus = website_corpus()
    cli_resolve(
        {
            str(v)
            for tips in snap.banks.values()
            for tip in tips
            for kind, v in extract_refs(tip)
            if kind == "cli" and v
        }
    )
    findings: list[Finding] = []
    for bank, tips in snap.banks.items():
        for tip in tips:
            tip_id = str(tip.get("id"))
            rules = check_thinking_rules(tip) if bank == "exploratory" else check_card_rules(tip)
            rules += check_tags(tip)
            findings += [Finding(tip_id, bank, p) for p in rules]
            for ref in extract_refs(tip):
                problem = check_ref(snap, ref, corpus)
                if problem:
                    findings.append(Finding(tip_id, bank, problem))
    return findings


# ------------------------------------------------------------------------ release diff


def _renamed(old: Snapshot, new: Snapshot, label: str) -> tuple[str, str] | None:
    """(what changed, fix) when every catalog string that read *label* at the old
    snapshot now reads otherwise; None when the label still stands."""
    n = norm(label)
    keys = [k for k, v in old.catalog.items() if norm(v) == n]
    if n in new.known or not keys or any(norm(new.catalog.get(k, "")) == n for k in keys):
        return None
    now = sorted({new.catalog[k] for k in keys if k in new.catalog})
    if now:
        return f"label {label!r} was renamed to {now[0]!r}", f"say {now[0]!r}"
    return f"label {label!r} was removed", "reword the tip or drop it"


def _entry_change(old: Snapshot, new: Snapshot, anchor: str) -> tuple[str, str] | None:
    a, b = old.entry(anchor), new.entry(anchor)
    if a is None:
        return None
    if b is None:
        return (
            f"button target {anchor!r} was removed from Settings",
            "point the button elsewhere or drop it",
        )
    sub = lambda e: (e.get("params") or {}).get("sub")  # noqa: E731
    moved = [
        f"{f} {a.get(f)!r} -> {b.get(f)!r}"
        for f in ("tab", "label", "configKey")
        if a.get(f) != b.get(f)
    ]
    if sub(a) != sub(b):
        moved.append(f"page {sub(a)!r} -> {sub(b)!r}")
    if not moved:
        return None
    return (
        f"button target {anchor!r} changed: {'; '.join(moved)}",
        "update the button route and the tip text together",
    )


def _ref_changes(old: Snapshot, new: Snapshot, ref: Ref) -> list[tuple[str, str]]:
    kind, value = ref
    out: list[tuple[str, str] | None] = []
    if kind in ("label", "path"):
        out += [_renamed(old, new, str(x)) for x in (value if kind == "path" else [value])]  # type: ignore[union-attr]
    if kind == "path" and len(value) > 2 and norm(value[0]) == "settings":  # type: ignore[arg-type,index]
        tab = next((k for k, v in new.tab_labels.items() if norm(v) == norm(value[1])), None)  # type: ignore[index]
        was, now = old.registry_tabs(value[-1]), new.registry_tabs(value[-1])  # type: ignore[index]
        if tab in was and now and tab not in now:
            where = " or ".join(f"Settings > {new.tab_labels.get(t, t)} > {value[-1]}" for t in sorted(now))  # type: ignore[index]
            out.append((f"control {value[-1]!r} moved out of Settings > {value[1]}", f"write {where}"))  # type: ignore[index]
    if kind == "route":
        parsed = urlparse(str(value))
        a, b = old.route_kind(parsed.path), new.route_kind(parsed.path)
        if a and a != b:
            out.append(
                (
                    f"route {parsed.path!r} was a {a}, now {b or 'gone'}",
                    "point the button at the new page",
                )
            )
        out += [_entry_change(old, new, x) for x in parse_qs(parsed.query).get("highlight", [])]
    if kind == "shortcut" and value in old.shortcuts and value not in new.shortcuts:
        out.append((f"shortcut action {value!r} was removed", "drop the shortcut field"))
    return [c for c in out if c]


def release_findings(old: Snapshot, new: Snapshot) -> list[Finding]:
    """Tips (as written at HEAD) that name something renamed, moved or removed since *old*."""
    old_tips = {t.get("id"): t for tips in old.banks.values() for t in tips}
    out: list[Finding] = []
    for bank, tips in new.banks.items():
        for tip in tips:
            changes = [c for ref in extract_refs(tip) for c in _ref_changes(old, new, ref)]
            before = old_tips.get(tip.get("id"))
            route = (tip.get("action") or {}).get("route")
            if before and (before.get("action") or {}).get("route") != route:
                changes.append(
                    ("button target changed in the bank", "check the text matches the new button")
                )
            if changes:
                fixes = list(dict.fromkeys(f for _, f in changes))
                out.append(
                    Finding(
                        str(tip.get("id")), bank, "; ".join(p for p, _ in changes), "; ".join(fixes)
                    )
                )
    return out


def release_report(since: str, root: Path = ROOT) -> str:
    old = load_snapshot(git_reader(since, root))
    new = load_snapshot(worktree_reader(root))
    if not old.has_website:
        raise SystemExit(f"tips_freshness: no website sources at {since!r} (is the tag fetched?)")
    findings = release_findings(old, new)
    total = sum(len(t) for t in new.banks.values())
    lines = [
        f"## Tip bank changes since {since}",
        "",
        f"{len(findings)} of {total} tips name something that changed.",
    ]
    lines += ["", *[f.line() for f in findings]] if findings else ["", "Nothing to review."]
    return "\n".join(lines) + "\n"


def latest_release_tag(root: Path = ROOT) -> str:
    done = subprocess.run(
        ["git", "tag", "--list", "v[0-9]*.[0-9]*.[0-9]*", "--sort=-v:refname"],
        cwd=root,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    tags = [t for t in done.stdout.split() if "-" not in t]
    if not tags:
        raise SystemExit("tips_freshness: no release tag found; run `git fetch --tags`")
    return tags[0]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("check", help="fail when a tip names something that does not exist")
    rep = sub.add_parser("release-report", help="list tips naming something changed since a tag")
    rep.add_argument("--since", help="release tag to compare with (default: latest stable tag)")
    rep.add_argument("--out", help="write the markdown here instead of stdout")
    args = parser.parse_args(argv)
    if args.cmd == "check":
        findings = check_head()
        print("\n".join(f.line() for f in findings) or "tips_freshness: ok")
        return 1 if findings else 0
    text = release_report(args.since or latest_release_tag())
    if args.out:
        Path(args.out).write_text(text, encoding="utf-8")
    else:
        sys.stdout.write(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
