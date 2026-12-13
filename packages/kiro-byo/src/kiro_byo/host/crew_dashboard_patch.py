"""Dashboard integration for KiroCrew's shared model catalogue.

Supported host versions are recorded as ``verified_versions`` in
``integration/kiro_crew/current/compatibility.json``; do not treat a version
string in this file as a support policy.

KiroCrew deliberately gives every model picker one React-Query catalogue.  The
Kiro BYO integration must therefore never vary ``/api/models`` by page or force
a page reload just to rebuild that cache.  BYO exposes one stable catalogue
shape while it is the active harness: Mode-owned Type sentinels followed by the
concrete provider models.  Chat may use the Type entries as routing selections;
non-Chat surfaces keep KiroCrew's native SPA lifecycle and the DOM guard hides
those virtual rows there. Scheduled-task editors opened over Chat also count as
non-Chat surfaces even when the route remains /chat. Some Insider editors lack
role=dialog, so detection must inspect scheduling form controls locally.

The integration intentionally does **not** patch KiroCrew's compiled
``withJevRoute`` helper. Vite/Rollup is free to inline, split, lower or rename
that helper differently between release builds, so treating a minified callable
shape as a compatibility contract is brittle.  Instead we rely on KiroCrew's
authored ``data-model-id`` DOM contract plus its existing slot-model API.

No Kiro BYO code calls ``window.location.reload`` and no route transition changes
the model fetcher.  This keeps Chat, Settings, Agents and the rest of the
dashboard SPA-native on Windows, macOS and Linux.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

TYPE_PREFIX = "kiro-byo-type:"

# Legacy markers/functions are retained for deterministic migration tests and to
# recognize old Kiro BYO bundles, but production discovery no longer depends on
# their minified expression shapes.
AUTO_MARKER = "/*kiro-byo:no-native-auto*/"
JEV_MARKER = "/*kiro-byo:no-jev-route*/"

HTML_GUARD_MARKER = "kiro-byo:model-picker-guard"
HTML_GUARD_ID = "kiro-byo-model-picker-guard"


class DashboardPatchError(RuntimeError):
    pass


@dataclass(frozen=True)
class DashboardAssetPatch:
    path: Path
    original: str
    patched: str
    changed: bool


# --- Host UI localization --------------------------------------------------
# Small shared resolver for the few strings this host layer owns. It is
# deliberately independent of the full i18n catalogue so importing or installing
# the dashboard patch can never fail because a locale resource or key is
# missing. Locale is the persisted BYO UI preference written by the Crew
# settings surface; ``app_home()`` keeps the lookup inside the app-data
# directory selected by the installer (including ``use_app_home`` contexts).
# When no usable preference exists the UI falls back to English.
_HOST_TEXT_FALLBACKS: dict[str, tuple[str, str]] = {
    "host.provider_group": ("Providers", "提供方"),
    "host.provider_heading": ("Models by provider", "「具体模型·按提供方选择」"),
    "host.mode_group_auto": (
        "Mode · default {name}, switchable",
        "形态 · 默认 {name}，可手动切换",
    ),
    "host.mode_group_manual": ("Mode · switchable", "形态 · 可手动切换"),
}


def _configured_ui_locale() -> str:
    """Return the normalized persisted UI locale, or ``auto`` when unknown."""
    try:
        import json

        from ..i18n import normalize_ui_language
        from ..paths import app_home

        raw = json.loads(
            (app_home() / "config" / "providers.json").read_text(encoding="utf-8-sig")
        )
        preferences = raw.get("preferences") if isinstance(raw, dict) else None
        value = preferences.get("ui_language") if isinstance(preferences, dict) else None
        return normalize_ui_language(value)
    except Exception:  # missing file, unsupported locale, malformed JSON
        return "auto"


@lru_cache(maxsize=8)
def _locale_strings(locale: str) -> dict[str, str]:
    """Load one locale table; malformed/missing resources degrade to ``{}``."""
    try:
        import json

        path = Path(__file__).resolve().parents[1] / "locales" / f"{locale}.json"
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError, RecursionError):
        return {}
    if not isinstance(raw, dict):
        return {}
    return {
        key: value
        for key, value in raw.items()
        if isinstance(key, str) and isinstance(value, str)
    }


def _css_string(value: str) -> str:
    """Return *value* as a double-quoted CSS/JS string literal."""
    import json

    # ``\/`` is a valid CSS escape and keeps ``</style>`` from closing the
    # surrounding element even if a locale resource is malformed.
    return json.dumps(value, ensure_ascii=False).replace("</", "<\\/")


def host_text(key: str, **values: object) -> str:
    """Resolve one host string: locale JSON -> English -> legacy Chinese.

    Placeholders such as ``{name}`` are replaced literally so stray braces in a
    translation can never raise. Unknown keys degrade to their own name rather
    than failing an installation.
    """
    english, legacy = _HOST_TEXT_FALLBACKS.get(key, (key, key))
    locale = _configured_ui_locale()
    template = ""
    if locale and locale != "auto":
        template = _locale_strings(locale).get(key, "")
    if not template:
        template = english or legacy
    if not template:
        template = legacy
    for name, value in values.items():
        template = template.replace("{" + name + "}", str(value))
    return template


def localize_host_css(style: str) -> str:
    """Localize the fixed CSS ``content`` captions owned by this host layer."""
    for key in ("host.provider_heading", "host.provider_group"):
        legacy = _HOST_TEXT_FALLBACKS[key][1]
        style = style.replace(
            f'content: "{legacy}";',
            f"content: {_css_string(host_text(key))};",
        )
    return style


# --- Legacy minified-JS patch helpers -------------------------------------
# Kept only so an old patched asset can still be reasoned about in tests and
# recovery tooling. New installs use the HTML/CSS guard below.
_AUTO_RETURN_RE = re.compile(
    r"return\s*\[\s*\{\s*\.\.\.(?P<live>[A-Za-z_$][\w$]*)\s*,\s*"
    r"name\s*:\s*['\"]auto['\"]\s*,\s*description\s*:\s*['\"]['\"]\s*\}\s*,\s*"
    r"\.\.\.(?P<rest>[A-Za-z_$][\w$]*)\s*\]"
)
_JEV_DIRECT_RE = re.compile(
    r"return\s*\[\s*\{\s*name\s*:\s*['\"]auto:jev['\"]\s*,\s*"
    r"description\s*:\s*(?P<desc>[A-Za-z_$][\w$]*)\s*\}\s*,\s*"
    r"\.\.\.(?P<models>[A-Za-z_$][\w$]*)\s*\]"
)
_JEV_CONST_RE = re.compile(r"(?P<const>[A-Za-z_$][\w$]*)\s*=\s*['\"]auto:jev['\"]")


def _type_test(array_name: str) -> str:
    return (
        f'{array_name}.some(_kb=>typeof _kb.name==="string"&&'
        f'_kb.name.startsWith("{TYPE_PREFIX}"))'
    )


def _patch_auto(text: str) -> tuple[str, bool]:
    if AUTO_MARKER in text:
        return text, False
    matches = list(_AUTO_RETURN_RE.finditer(text))
    if len(matches) != 1:
        raise DashboardPatchError(
            f"expected exactly one KiroCrew withAutoFirst return expression, found {len(matches)}"
        )
    match = matches[0]
    live = match.group("live")
    rest = match.group("rest")
    replacement = (
        f"return {_type_test(rest)}?{rest}:"
        f'[{{...{live},name:"auto",description:""}},...{rest}]{AUTO_MARKER}'
    )
    return text[: match.start()] + replacement + text[match.end() :], True


def _patch_jev(text: str) -> tuple[str, bool]:
    if JEV_MARKER in text:
        return text, False

    direct = list(_JEV_DIRECT_RE.finditer(text))
    if len(direct) == 1:
        match = direct[0]
        desc = match.group("desc")
        models = match.group("models")
        replacement = (
            f"return {_type_test(models)}?{models}:"
            f'[{{name:"auto:jev",description:{desc}}},...{models}]{JEV_MARKER}'
        )
        return text[: match.start()] + replacement + text[match.end() :], True
    if len(direct) > 1:
        raise DashboardPatchError(
            f"ambiguous Auto(Jev) inline expression: found {len(direct)} candidates"
        )

    consts = [m.group("const") for m in _JEV_CONST_RE.finditer(text)]
    for const in dict.fromkeys(consts):
        pattern = re.compile(
            r"return\s*\[\s*\{\s*name\s*:\s*"
            + re.escape(const)
            + r"\s*,\s*description\s*:\s*(?P<desc>[A-Za-z_$][\w$]*)\s*\}\s*,\s*"
            r"\.\.\.(?P<models>[A-Za-z_$][\w$]*)\s*\]"
        )
        matches = list(pattern.finditer(text))
        if len(matches) == 1:
            match = matches[0]
            desc = match.group("desc")
            models = match.group("models")
            replacement = (
                f"return {_type_test(models)}?{models}:"
                f'[{{name:{const},description:{desc}}},...{models}]{JEV_MARKER}'
            )
            return text[: match.start()] + replacement + text[match.end() :], True
        if len(matches) > 1:
            raise DashboardPatchError(
                f"ambiguous Auto(Jev) expression for compiled constant {const}: "
                f"found {len(matches)} candidates"
            )

    raise DashboardPatchError("KiroCrew Auto(Jev) route expression was not found")


def patch_bundle_text(text: str) -> str:
    """Legacy helper retained for old-bundle recovery/unit tests."""
    text, _ = _patch_auto(text)
    text, _ = _patch_jev(text)
    return text


# --- Production HTML guard -------------------------------------------------
# The selectors intentionally operate on one ModelDropdownList container.  The
# presence of a BYO Type row is therefore the backend discriminator; switching
# back to Kiro's official backend makes the rule inert without another patch.
_GUARD_STYLE = f'''\n  <style id="{HTML_GUARD_ID}">\n    /* {HTML_GUARD_MARKER} */
    /* A chat catalogue can remain in React Query briefly after SPA navigation.
       Scheduled-task editors may also portal over the still-live Chat route.
       Neither location allows Type sentinels. The stale marker covers cached
       model ids rendered as plain text instead of data-model-id. */
    html:not(.kiro-byo-chat-surface) [data-model-id^="{TYPE_PREFIX}"],
    html:not(.kiro-byo-chat-surface) [data-kiro-byo-stale-type-row="1"],
    html.kiro-byo-task-editor-open [data-model-id^="{TYPE_PREFIX}"],
    html.kiro-byo-task-editor-open [data-kiro-byo-stale-type-row="1"],
    html.kiro-byo-task-editor-open [data-kiro-byo-task-type-row="1"],
    html:not(.kiro-byo-chat-surface) [data-kiro-byo-task-type-row="1"],
    html:not(.kiro-byo-chat-surface) [role="option"]:has([data-model-id^="{TYPE_PREFIX}"]),
    html.kiro-byo-task-editor-open [role="option"]:has([data-model-id^="{TYPE_PREFIX}"]) {{
      display: none !important;
    }}
    html.kiro-byo-chat-surface:not(.kiro-byo-task-editor-open) div:has(> button [data-model-id^="{TYPE_PREFIX}"]) > button:has([data-model-id="auto"]),
    html.kiro-byo-chat-surface:not(.kiro-byo-task-editor-open) div:has(> button [data-model-id^="{TYPE_PREFIX}"]) > button:has([data-model-id="auto:jev"]),
    html.kiro-byo-chat-surface:not(.kiro-byo-task-editor-open) [data-kiro-byo-native-auto="1"] {{
      display: none !important;
    }}
    /* Keep the picker width/scrollbar allocation stable while Crew refreshes
       per-selection capability/context metadata. */
    html.kiro-byo-chat-surface:not(.kiro-byo-task-editor-open) [role="listbox"]:has([data-model-id^="{TYPE_PREFIX}"]),
    html.kiro-byo-chat-surface:not(.kiro-byo-task-editor-open) div:has(> button [data-model-id^="{TYPE_PREFIX}"]) {{
      scrollbar-gutter: stable;
    }}
    /* Mode-owned Types are dynamic. The injected script annotates each Type\n       row from its namespaced wire id, so this CSS never needs to know whether\n       the active Mode is Tiga, Dyna, Gaia, or a user-supplied pack. */\n    html.kiro-byo-chat-surface:not(.kiro-byo-task-editor-open) [data-model-id^="{TYPE_PREFIX}"] {{\n      font-size: 0 !important;\n    }}\n    html.kiro-byo-chat-surface:not(.kiro-byo-task-editor-open) [data-model-id^="{TYPE_PREFIX}"]::after {{\n      content: attr(data-kiro-byo-type-label);\n      font-size: 13px;\n    }}\n    /* Keep group captions outside the option's painted box. Crew paints the
       selected/hover background on the button itself, so captions rendered in
       the button content get highlighted together with the first row. Put the
       captions in the button's margin instead. */
    html.kiro-byo-chat-surface:not(.kiro-byo-task-editor-open) button[role="option"][data-kiro-byo-type-first="1"],
    html.kiro-byo-chat-surface:not(.kiro-byo-task-editor-open) button[role="option"][data-kiro-byo-model-first="1"] {{
      position: relative;
    }}
    html.kiro-byo-chat-surface:not(.kiro-byo-task-editor-open) button[role="option"][data-kiro-byo-type-first="1"] {{
      margin-top: 24px;
    }}
    html.kiro-byo-chat-surface:not(.kiro-byo-task-editor-open) button[role="option"][data-kiro-byo-model-first="1"] {{
      margin-top: 34px;
    }}
    html.kiro-byo-chat-surface:not(.kiro-byo-task-editor-open) button[role="option"][data-kiro-byo-type-first="1"]::before,
    html.kiro-byo-chat-surface:not(.kiro-byo-task-editor-open) button[role="option"][data-kiro-byo-model-first="1"]::before {{
      position: absolute;
      box-sizing: border-box;
      left: 0;
      right: 0;
      display: block;
      pointer-events: none;
      font-family: inherit;
      font-size: 11px;
      font-weight: 600;
      line-height: 16px;
      color: var(--muted);
      text-align: left;
    }}
    html.kiro-byo-chat-surface:not(.kiro-byo-task-editor-open) button[role="option"][data-kiro-byo-type-first="1"]::before {{
      content: attr(data-kiro-byo-group-label);
      top: -20px;
    }}
    html.kiro-byo-chat-surface:not(.kiro-byo-task-editor-open) button[role="option"][data-kiro-byo-model-first="1"]::before {{
      content: "提供方";
      top: -30px;
      border-top: 1px dashed var(--border-strong, var(--border));
      padding-top: 8px;
    }}
    /* KiroCrew caches selection capabilities by slot, not by the selected model.
       During a concrete-model -> Type switch the previous model's effort=true
       answer can remain visible until the refetch settles. The selected picker
       row is authoritative for presentation, so fail closed for Type rows only.
       Concrete models remain entirely under Crew's native effort UI. */
    html.kiro-byo-chat-surface:not(.kiro-byo-task-editor-open) [data-kiro-byo-type-active="1"] [data-kiro-byo-effort-block="1"] {{
      display: none !important;
    }}
  </style>\n'''


# Crew also prints the raw model wire id outside the picker list: the composer
# model chip / status bar and the "pin <model> to <agent>" row. The script
# rewrites only the visible text of Kiro BYO Type ids. Selection identity stays
# namespaced on the wire as ``kiro-byo-type:<mode>:<type>``.
GUARD_END = "<!-- kiro-byo-guard-end -->"
LABEL_SEPARATOR = " — "


def _type_names(display_name: str, type_id: str) -> tuple[str, str]:
    """Return ``(short_name, picker_label)`` for one Mode-local Type.

    The compact status chip intentionally stays ``<Mode> — <Type>`` while
    picker rows and Type-specific actions use the explicit ``<Type> Type``
    product label. Packs may provide any display name; when ``Type`` is
    omitted we add it only to the picker/action label.
    """
    name = (display_name or "").strip() or type_id[:1].upper() + type_id[1:]
    if name.lower().endswith(" type"):
        short = name[:-5].strip()
        picker = name
    else:
        short = name
        picker = f"{name} Type"
    return short or type_id, picker


def type_label_map() -> dict[str, dict[str, str]]:
    """Return metadata keyed by the fully namespaced Type wire id.

    Mode-local Type ids may overlap freely (for example both Dyna and Gaia may
    define ``power``) because the key contains the owning Mode. Installed pack
    metadata provides exact product labels; the browser script also has a
    deterministic title-cased fallback for packs added after installation.
    """
    try:
        from ..policy_packs import load_policy_packs
        from ..protocol import type_selection_id

        packs = load_policy_packs()
    except Exception:  # pragma: no cover - label map is cosmetic only
        return {}
    labels: dict[str, dict[str, str]] = {}
    for pack in packs:
        if not getattr(pack, "enabled", True):
            continue  # never decorate an unavailable mode as an executable Type
        mode = (pack.short_name or pack.display_name or pack.id).strip()
        default_policy_id = str(getattr(pack, "default_policy", "") or "").strip()
        default_policy = next((row for row in pack.policies if row.id == default_policy_id), None)
        if default_policy is not None:
            _, default_name = _type_names(default_policy.display_name, default_policy.id)
            group_label = host_text("host.mode_group_auto", name=default_name)
        else:  # parser normally prevents this; cosmetic fallback remains safe.
            group_label = host_text("host.mode_group_manual")
        if default_policy is not None:
            labels[type_selection_id(pack.id, "auto")] = {"full": f"{mode}{LABEL_SEPARATOR}{default_name}", "type": default_name, "group": group_label}
        for policy in pack.policies:
            type_name, picker_label = _type_names(policy.display_name, policy.id)
            wire = type_selection_id(pack.id, policy.id)
            labels[wire] = {
                "full": f"{mode}{LABEL_SEPARATOR}{type_name}",
                "type": picker_label,
                "group": group_label,
            }
    return dict(sorted(labels.items()))


def _label_script(labels: dict[str, dict[str, str]]) -> str:
    import json
    from importlib.resources import files

    # This legacy guard remains available for old Crew Dashboard adapters.
    # Keep its execution semantics byte-for-byte identical: script placement,
    # model wire IDs, and the original JSON escaping are all contract-sensitive.
    table = json.dumps(labels, ensure_ascii=False, sort_keys=True).replace("</", "<\\/")
    try:
        template = files("kiro_byo").joinpath("assets", "crew_dashboard_model_labels.js").read_text(encoding="utf-8")
    except (OSError, UnicodeError) as exc:
        raise DashboardPatchError(f"BYO Dashboard guard resource unavailable: {exc}") from exc
    script = (template.replace("__BYO_GUARD_PREFIX__", TYPE_PREFIX)
              .replace("__BYO_GUARD_LABELS__", table)
              .replace("__BYO_GUARD_SEPARATOR__", LABEL_SEPARATOR))
    return '  <script id="kiro-byo-model-label">\n' + script + '  </script>\n'



def guard_block(labels: dict[str, dict[str, str]] | None = None) -> str:
    """The complete BYO-owned chat-only Type picker presentation block."""
    if labels is None:
        labels = type_label_map()
    return localize_host_css(_GUARD_STYLE) + _label_script(labels) + f"  {GUARD_END}\n"




def _bundle_has_model_id_contract(dist: Path) -> bool:
    """Prove the installed dashboard still exposes ModelDropdownList ids.

    ``data-model-id`` is authored source/DOM contract and survives minification;
    unlike helper-function syntax, its spelling is not affected by variable
    mangling or object-spread lowering.  Multiple chunks may contain the literal
    (source maps/preloads/code splitting), so existence rather than uniqueness is
    the correct invariant.
    """
    for path in sorted(dist.rglob("*.js")):
        if not path.is_file():
            continue
        try:
            # Avoid loading multi-megabyte chunks twice in the common case.
            with path.open("r", encoding="utf-8", errors="ignore") as handle:
                while True:
                    chunk = handle.read(1024 * 1024)
                    if not chunk:
                        break
                    if "data-model-id" in chunk:
                        return True
        except OSError:
            continue
    return False


def _inject_guard(index_text: str, labels: dict[str, dict[str, str]] | None = None) -> tuple[str, bool]:
    wanted = guard_block(labels)
    if HTML_GUARD_MARKER in index_text:
        # Upgrade an older guard in place so style changes reach existing
        # installs; the block is Kiro BYO-owned and delimited by its id (and,
        # since the label script, by an explicit end marker).
        start = r"\n?[ \t]*<style id=\"" + re.escape(HTML_GUARD_ID) + r"\">"
        block = re.compile(start + r".*?" + re.escape(GUARD_END) + r"\n?", flags=re.DOTALL)
        found = list(block.finditer(index_text))
        if not found:
            legacy = re.compile(start + r".*?</style>\n?", flags=re.DOTALL)
            found = list(legacy.finditer(index_text))
        if len(found) != 1:
            raise DashboardPatchError(
                f"expected one Kiro BYO picker guard block, found {len(found)}"
            )
        current = found[0]
        if current.group(0) == wanted:
            return index_text, False
        upgraded = index_text[: current.start()] + wanted + index_text[current.end():]
        return upgraded, True

    # index.html is a build artifact but its shell structure is deliberately
    # stable. Requiring a single </head> prevents us from guessing on malformed
    # or radically changed dashboard packaging.
    matches = list(re.finditer(r"</head\s*>", index_text, flags=re.IGNORECASE))
    if len(matches) != 1:
        raise DashboardPatchError(
            f"expected one dashboard </head> insertion point, found {len(matches)}"
        )
    match = matches[0]
    patched = index_text[: match.start()] + wanted + index_text[match.start() :]
    return patched, True


def _stabilize_guard(
    index_text: str,
    *,
    labels: dict[str, dict[str, str]] | None = None,
    max_passes: int = 4,
) -> tuple[str, bool]:
    """Return an inspector-stable dashboard guard rewrite.

    ``_inject_guard`` is intended to be idempotent, but the integration manager
    must not assume that one historical guard generation always upgrades to the
    current generation in one textual step.  Converge in memory and prove that
    applying the same current guard again is a no-op before any dashboard bytes
    are committed.
    """
    if labels is None:
        labels = type_label_map()
    original = index_text
    current = index_text
    for pass_index in range(max_passes + 1):
        patched, changed = _inject_guard(current, labels)
        if not changed:
            return current, current != original
        if pass_index >= max_passes:
            break
        if patched == current:
            raise DashboardPatchError(
                "dashboard guard rewrite made no progress while still reporting changed"
            )
        current = patched
    raise DashboardPatchError(
        f"dashboard guard did not converge after {max_passes} passes"
    )


def discover_dashboard_patches(crew_package: Path) -> list[DashboardAssetPatch]:
    """Return the stable dashboard rewrite needed for BYO picker semantics.

    KiroCrew ships ``website/dist`` as ``kiro_crew/static/dist``.  We patch only
    that shell's ``index.html`` after proving the compiled picker still carries
    its ``data-model-id`` DOM contract.  This avoids all dependency on
    content-hashed asset names or minified helper shapes.
    """
    dist = crew_package / "static" / "dist"
    if not dist.is_dir():
        raise DashboardPatchError("KiroCrew dashboard dist directory is missing")

    index = dist / "index.html"
    if not index.is_file():
        raise DashboardPatchError("KiroCrew dashboard index.html is missing")

    if not _bundle_has_model_id_contract(dist):
        raise DashboardPatchError(
            "KiroCrew dashboard model-row contract changed: data-model-id was not found"
        )

    try:
        original = index.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as exc:
        raise DashboardPatchError(f"cannot read KiroCrew dashboard index.html: {exc}") from exc

    patched, changed = _stabilize_guard(original, labels=type_label_map())
    return [DashboardAssetPatch(index, original, patched, changed)]
