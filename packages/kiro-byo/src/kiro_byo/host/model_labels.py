"""Display-only model name bridge for source-compatible KiroCrew dashboards.

Supported host versions are recorded as ``verified_versions`` in
``integration/kiro_crew/current/compatibility.json``; do not treat a version
string in this file as a support policy.
Uses Crew's model row, composer chip, SettingsSelect and SettingsMultiSelect
DOM seams. Only BYO-owned chat dropdowns hide native Auto/Jev options;
settings keep their native Auto default. Display-only labels never change
model wire IDs or dropdown click handlers. The separate effort readout
adapter edits only a recognizable native editor expression; the installer
backs up and verifies that asset in the same transaction.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

from .crew_dashboard_patch import (
    DashboardAssetPatch,
    DashboardPatchError,
    host_text,
    localize_host_css,
    type_label_map,
)
from .ui_timing import script as _client_latency_script
from . import crew_model_ui_contract as model_ui

MARKER = 'kiro-byo:crew11-type-labels:v1'
START = '<!-- ' + MARKER + ' -->'
END = '<!-- /' + MARKER + ' -->'
PREFIX = 'kiro-byo-type:'


def display_labels() -> dict[str, dict[str, str]]:
    result: dict[str, dict[str, str]] = {}
    for wire, names in type_label_map().items():
        if not wire.startswith(PREFIX):
            continue
        mode = wire[len(PREFIX):].split(':', 1)[0]
        # Prefer the product name from the pack, not its machine identifier.
        full = str(names.get('full') or '')
        mode_name = full.split(' — ', 1)[0].strip() or mode.capitalize()
        short = str(names.get('type') or '').strip()
        if not short:
            continue
        compact = short[:-5].strip() if short.lower().endswith(' type') else short
        result[wire] = {'short': short, 'full': f'{mode_name} · {compact}',
                        'group': str(names.get('group') or host_text('host.mode_group_manual'))}
    return result


def gaia_picker_descriptions(*, timing_asset: Path | None = None) -> dict[str, dict[str, str]]:
    """Read menu-only localization from the App, not strategy-pack data."""
    from ..i18n import LOCALES, locale_messages
    root = timing_asset.parent.parent / 'locales' if timing_asset is not None else None
    return {
        locale: {form: messages[f'mode.gaia.{form}.picker_description']
                 for form in ('v1', 'v2', 'sv', 'ssv')}
        for locale in LOCALES
        for messages in [json.loads((root / f'{locale}.json').read_text(encoding='utf-8'))
                         if root is not None and (root / f'{locale}.json').is_file()
                         else locale_messages(locale)]
    }


def _script(labels: dict[str, dict[str, str]], *, timing_asset: Path | None = None) -> str:
    from importlib.resources import files

    # Load the resource from the App being installed, not a stale Gateway copy.
    # The source JS remains literal; labels/groups/timing are substituted just
    # as before, without changing model IDs or the Crew patch transaction.
    if timing_asset is None:
        assets = files('kiro_byo').joinpath('assets')
        groups = assets.joinpath('crew11_provider_groups.js').read_text(encoding='utf-8')
        template = assets.joinpath('crew11_model_labels.js').read_text(encoding='utf-8')
    else:
        groups = timing_asset.with_name('crew11_provider_groups.js').read_text(encoding='utf-8')
        template = timing_asset.with_name('crew11_model_labels.js').read_text(encoding='utf-8')
    # Source-controlled policy files are data, not trusted HTML/JS.
    data = json.dumps(labels, ensure_ascii=False, sort_keys=True).replace('<', '\\u003c').replace('>', '\\u003e').replace('&', '\\u0026')
    picker_data = json.dumps(gaia_picker_descriptions(timing_asset=timing_asset), ensure_ascii=False, sort_keys=True).replace('<', '\\u003c').replace('>', '\\u003e').replace('&', '\\u0026')
    substitutions = {'__LABELS__': data, '__GAIA_PICKER_DESCRIPTIONS__': picker_data, '__PROVIDER_GROUPS__': groups,
                     '__CLIENT_LATENCY__': _client_latency_script(app_asset=timing_asset)}
    if any(template.count(marker) != 1 for marker in substitutions):
        raise DashboardPatchError('invalid model labels template slots')
    rendered = re.sub('|'.join(map(re.escape, substitutions)),
                      lambda match: substitutions[match.group()], template)
    return '  <script id="kiro-byo-crew11-model-labels">\n' + rendered + '  </script>\n'


def block(labels: dict[str, dict[str, str]] | None = None, *, timing_asset: Path | None = None) -> str:
    return ('  ' + START + '\n' +
            _script(display_labels() if labels is None else labels, timing_asset=timing_asset) +
            localize_host_css('''  <style id="kiro-byo-crew11-picker-groups">
    .kiro-byo-provider-group {
      display: flex; align-items: center; gap: 8px;
      flex: 0 0 auto; box-sizing: border-box; width: 100%; padding: 8px 16px;
      color: inherit; border: 0; background: transparent;
      font-family: inherit; font-size: 15px; font-weight: 600; line-height: 20px;
      text-align: left; cursor: pointer;
    }
    .kiro-byo-provider-group > span:first-child {
      min-width: 0; overflow: hidden; white-space: nowrap; text-overflow: ellipsis;
    }
    .kiro-byo-provider-line {
      flex: 1 1 auto; min-width: 8px;
      border-top: 1px solid var(--border, #697181);
    }
    /* Fixed-size centered slot: arrow centre never shifts with direction.
       SVG avoids the off-centre "v" rendered by some Windows fonts. */
    .kiro-byo-provider-chevron {
      display: grid; place-items: center; box-sizing: border-box;
      flex: 0 0 20px; width: 20px; height: 20px;
      margin: 0 0 0 3px; padding: 0; pointer-events: none;
    }
    .kiro-byo-provider-chevron svg {
      display: block; flex: none; width: 14px; height: 14px;
      overflow: visible; transform-origin: 50% 50%;
      transform: rotate(0deg); /* expanded: down */
      transition: transform 140ms ease;
    }
    .kiro-byo-provider-group[aria-expanded="false"] .kiro-byo-provider-chevron svg {
      transform: rotate(-90deg); /* collapsed: right; same centre */
    }
    @media (prefers-reduced-motion: reduce) {
      .kiro-byo-provider-chevron svg { transition: none; }
    }
    .kiro-byo-provider-group[data-kiro-byo-provider-first="1"] {
      position: relative; margin-top: 34px;
    }
    /* Two section titles deliberately share the same typography and x origin.
       The first provider header gets the same inset as the Type title anchor. */
    .kiro-byo-provider-group[data-kiro-byo-provider-first="1"]::before {
      content: "具体模型·按提供方选择";
      position: absolute; left: var(--kiro-byo-heading-inset, 0px);
      right: 0; top: -22px; display: block;
      pointer-events: none; text-align: left;
      font-family: var(--kiro-byo-section-font-family, inherit);
      font-size: 11px; font-weight: 600;
      line-height: 16px; color: var(--muted, #777);
    }
    .kiro-byo-provider-group:hover, .kiro-byo-provider-group:focus-visible {
      color: inherit; background: var(--bg-hover, transparent);
    }
    button[data-kiro-byo-provider-collapsed="1"] { display: none !important; }
    button[data-kiro-byo-crew11-model-first="1"][data-kiro-byo-provider-key] {
      margin-top: 0;
    }
    button[data-kiro-byo-crew11-model-first="1"][data-kiro-byo-provider-key]::before {
      content: none;
    }
    button[data-kiro-byo-crew11-auto="1"] { display: none !important; }
    button[role="option"] [data-kiro-byo-type-wire-caption="1"] { display: none !important; }
    button[role="option"] [data-kiro-byo-model-wire-caption="1"] { display: none !important; }
    button[data-kiro-byo-crew11-type-first="1"],
    button[data-kiro-byo-crew11-model-first="1"] { position: relative; }
    button[data-kiro-byo-crew11-type-first="1"] { margin-top: 16px; }
    button[data-kiro-byo-crew11-model-first="1"] { margin-top: 28px; }
    button[data-kiro-byo-crew11-type-first="1"]::before,
    button[data-kiro-byo-crew11-model-first="1"]::before {
      content: attr(data-kiro-byo-crew11-group-label);
      position: absolute; left: 0; right: 0; display: block;
      pointer-events: none; text-align: left;
      font-size: 11px; font-weight: 600; line-height: 16px; color: var(--muted, #777);
    }
    button[data-kiro-byo-crew11-type-first="1"]::before { top: -17px; }
    button[data-kiro-byo-crew11-model-first="1"]::before {
      content: "提供方";
      top: -23px; padding-top: 4px;
      border-top: 1px dashed var(--border-strong, var(--border, #bbb));
    }
  </style>
''') + '  ' + END + '\n')


def _bundle_contract(dist: Path) -> None:
    if not dist.is_dir() or not (dist / 'index.html').is_file():
        raise DashboardPatchError('Crew 0.11 dashboard index.html is missing')
    has_row = False
    has_chip = False
    has_setting_field = False
    has_selectable_row = False
    has_mate_model = False
    for asset in sorted(dist.rglob('*.js')):
        if not asset.is_file():
            continue
        source = asset.read_text(encoding='utf-8', errors='ignore')
        has_row |= 'data-model-id' in source
        has_chip |= 'composer-model-chip' in source
        has_setting_field |= 'data-setting-label' in source
        has_selectable_row |= 'data-multi-select-option' in source
        has_mate_model |= 'agents.model' in source
        if has_row and has_chip and has_setting_field and has_selectable_row and has_mate_model:
            break
    if not (has_row and has_chip and has_setting_field and has_selectable_row and has_mate_model):
        raise DashboardPatchError('Crew 0.11 model UI contract unavailable (data-model-id / composer-model-chip / data-setting-label / data-multi-select-option / agents.model)')


# RC1 useCrewEditor reads capability and levels from a harness-wide answer.
# Only the jointly identified pair is eligible; never replace the shared
# name heuristic globally (it is correct for native official providers).
_JS_ID = r"[A-Za-z_$][\w$]*"
# The two declarations need not be adjacent: production chunking/minification
# can split them or qualify the native helper with a module namespace.
_BOT_CAP = re.compile(
    rf"(?P<cap>{_JS_ID})\s*(?P<sep>[=:])\s*(?P<resolved>{_JS_ID})\?\.effort_supported\s*\?\?\s*(?P<fn>{_JS_ID}(?:\.{_JS_ID})*|\(\s*0\s*,\s*{_JS_ID}(?:\.{_JS_ID})*\s*\))\(\s*(?P<model>{_JS_ID})\s*\)"
)
_BOT_LEVELS = re.compile(
    rf"(?P<levels>{_JS_ID})\s*(?P<sep>[=:])\s*(?P<resolved>{_JS_ID})\?\.effort_levels(?:\?\.length\s*\?\s*(?P=resolved)\.effort_levels\s*:\s*(?:void\s*0|undefined|null)|\s*\?\?\s*(?:void\s*0|undefined|null))"
)
_BOT_EFFORT_MARKER = "/* kiro-byo:bot-model-effort:v1 */"
_BOT_EFFORT_V2 = "/* kiro-byo:bot-model-effort:v2 */"
_BOT_EFFORT_V3 = "/* kiro-byo:bot-model-effort:v3 */"
_BOT_CATALOG_MARKER = "/* kiro-byo:catalog-effort-metadata:v1 */"
_BOT_QUERY_MARKER = "/* kiro-byo:catalog-effort-refresh:v1 */"


def _patch_catalogue_metadata(source: str) -> str:
    """Retain BYO's metadata at Crew's actual API-to-ModelInfo boundary."""
    if _BOT_CATALOG_MARKER in source:
        if source.count(_BOT_CATALOG_MARKER) != 1:
            raise DashboardPatchError("duplicate BYO catalog metadata marker")
        return source
    if not all(key in source for key in ('contextWindow','rateMultiplier','hidden_by_account','model_name','displayName')):
        return source
    pattern = re.compile(rf"(?P<name>name\s*:\s*(?P<row>{_JS_ID})\.model_name\s*,)(?=\s*[A-Za-z_$])")
    matches = [m for m in pattern.finditer(source)
               if all(re.search(rf"\b{k}\s*:", source[max(0,m.start()-400):m.end()+500])
                      for k in ('displayName','contextWindow','rateMultiplier'))]
    if len(matches) != 1:
        return source
    match = matches[0]
    row = match['row']
    return source[:match.end()] + _BOT_CATALOG_MARKER + f"kiro_byo_effort_levels:{row}.kiro_byo_effort_levels,kiro_byo_pin_effort_levels:{row}.kiro_byo_pin_effort_levels," + source[match.end():]


def _patch_catalogue_refresh(source: str) -> str:
    """Use Crew's own query observer to refresh BYO capabilities without reloads."""
    if _BOT_QUERY_MARKER in source:
        return source
    if not all(key in source for key in ('placeholderData','refetchInterval','available-models')):
        return source
    matches = list(re.finditer(rf"refetchInterval\s*:\s*(?P<fn>{_JS_ID})(?=\s*[,}}])", source))
    matches = [m for m in matches if 'available-models' in source[max(0,m.start()-2500):m.start()]
               and 'queryFn' in source[max(0,m.start()-2500):m.start()]
               and 'placeholderData' in source[max(0,m.start()-2500):m.start()]]
    if len(matches) != 1:
        return source
    m = matches[0]
    replacement = f"refetchInterval:{_BOT_QUERY_MARKER}(_kiroByoQuery=>Array.isArray(_kiroByoQuery.state.data)&&_kiroByoQuery.state.data.some(_kiroByoRow=>Array.isArray(_kiroByoRow.kiro_byo_pin_effort_levels))?10000:{m['fn']}(_kiroByoQuery))"
    return source[:m.start()]+replacement+source[m.end():]


def _editor_field(source: str, prop: str, local: str) -> bool:
    named = rf"[{{,]\s*{prop}\s*:\s*{re.escape(local)}\s*[,}}]"
    shorthand = rf"[{{,]\s*{prop}\s*[,}}]" if prop == local else r"(?!)"
    return bool(re.search(named + '|' + shorthand, source))


def _pin_query(source: str, resolved: str, before: int) -> str | None:
    # Native editor uses a second useAvailableModelsQuery observer for the
    # backend whose catalogue judges the pin. Identify that query by BOTH
    # backend binding and its subsequent model-options map (not a global list).
    prefix = source[max(0,before-160000):before]
    pattern = re.compile(rf"(?P<q>{_JS_ID})\s*=\s*(?:{_JS_ID}(?:\.{_JS_ID})*|\(\s*0\s*,\s*{_JS_ID}(?:\.{_JS_ID})*\s*\))\(\s*\{{[^{{}}]{{0,300}}?backend\s*:\s*{re.escape(resolved)}\?\.models_backend[^{{}}]{{0,300}}?\}}\s*\)")
    matches = [m for m in pattern.finditer(prefix) if re.search(rf"{re.escape(m['q'])}(?:\.|\?\.)data[^;]{{0,400}}?\.map\(",prefix[m.end():m.end()+4000])]
    return matches[0]['q'] if len(matches)==1 else None


def _undo_v1(source: str) -> str:
    # Only reverse the exact two expressions emitted by the previous BYO
    # version. Never reconstruct unrelated host code from loose matches.
    if _BOT_EFFORT_MARKER not in source:
        return source
    marker = re.escape(_BOT_EFFORT_MARKER)
    pattern = re.compile(rf"(?P<cap>{_JS_ID})={marker}(?P<r>{_JS_ID})\?\.kiro_byo_model_efforts\?")
    m = pattern.search(source)
    if not m:
        return source
    r = m['r']; mapping=f"{r}?.kiro_byo_model_efforts"
    row_start = re.escape(f"(Object.prototype.hasOwnProperty.call({mapping},")
    tail = re.compile(row_start+rf"(?P<model>{_JS_ID})\)\?"+re.escape(mapping)+rf"\[(?P=model)\]:\[\]\)\.length>0:\("+re.escape(r)+rf"\?\.effort_supported\?\?(?P<fn>{_JS_ID})\((?P=model)\)\)")
    t = tail.match(source,m.end())
    if not t:
        return source
    row=f"(Object.prototype.hasOwnProperty.call({mapping},{t['model']})?{mapping}[{t['model']}]:[])"
    levels_pattern=re.compile(rf"(?P<levels>{_JS_ID})="+re.escape(f"{mapping}?{row}:({r}?.effort_levels?.length?{r}.effort_levels:void 0)"))
    l=levels_pattern.search(source,t.end(),t.end()+1000)
    if not l:
        return source
    return source[:m.start()]+f"{m['cap']}={r}?.effort_supported??{t['fn']}({t['model']})"+source[t.end():l.start()]+f"{l['levels']}={r}?.effort_levels?.length?{r}.effort_levels:void 0"+source[l.end():]


def _undo_v2(source: str) -> str:
    """Reverse only our exact generated pair, preserving unrelated host bytes."""
    pos = source.find(_BOT_EFFORT_V2)
    if pos < 0:
        return source
    start = pos + len(_BOT_EFFORT_V2)
    split = source.find("!==undefined?", start, start + 20000)
    if split < 0 or source[start:start+1] != "(":
        return source
    choice = source[start+1:split]
    prefix = choice + ".length>0:("
    rhs = split + len("!==undefined?")
    if not source.startswith(prefix, rhs):
        return source
    rhs += len(prefix)
    # A temporary assignment gives the native capability pattern its usual shape.
    native = _BOT_CAP.match("c=" + source[rhs:rhs+2000])
    if native is None:
        return source
    end = rhs + native.end() - 2
    if source[end:end+2] != "))":
        return source
    needle = "=" + choice + "??("
    candidates = [m.start() for m in re.finditer(re.escape(needle), source,
                    ) if abs(m.start()-pos) < 24000 and not pos <= m.start() <= end]
    if len(candidates) != 1:
        return source
    second = candidates[0]
    lev_start = second + len(needle)
    lev = _BOT_LEVELS.match("l=" + source[lev_start:lev_start+2000])
    if lev is None or lev['resolved'] != native['resolved']:
        return source
    lev_end = lev_start + lev.end() - 2
    if source[lev_end:lev_end+1] != ")":
        return source
    for a,b,text in sorted([(pos,end+2,source[rhs:end]),
                             (second+1,lev_end+1,source[lev_start:lev_end])],reverse=True):
        source=source[:a]+text+source[b:]
    return source


def _patch_bot_editor_effort(source: str) -> str:
    """Use the exact selected model's pin-catalogue metadata, not model names.

    The resolved-model map is a compatibility fallback only. Native official
    models continue using their original logic. Refuse ambiguous transforms.
    """
    if source.count(_BOT_EFFORT_V3) + source.count(_BOT_EFFORT_V2) + source.count(_BOT_EFFORT_MARKER) > 1:
        raise DashboardPatchError("duplicate BYO Bot effort marker")
    if _BOT_EFFORT_V3 in source:
        return source
    original = source
    source = _undo_v2(_undo_v1(source))
    if _BOT_EFFORT_MARKER in source or _BOT_EFFORT_V2 in source:
        return original
    if not all(a in source for a in ("effortCapable", "effortLevels")):
        return original
    matches = []
    for cap in _BOT_CAP.finditer(source):
        for levels in _BOT_LEVELS.finditer(source):
            if levels['resolved'] != cap['resolved'] or abs(levels.start()-cap.start()) > 24000:
                continue
            tail = source[min(cap.end(),levels.end()):max(cap.end(),levels.end())+160000]
            def field(match, prop, key):
                if match['sep'] == ':':
                    return match[key] == prop and bool(re.search(r"[,{]\s*$", source[max(0,match.start()-24):match.start()]))
                return _editor_field(tail, prop, match[key])
            if cap['sep'] == ':' and levels['sep'] == ':' and abs(levels.start()-cap.start()) > 3000:
                continue
            if field(cap,"effortCapable","cap") and field(levels,"effortLevels","levels"):
                matches.append((cap,levels))
    if len(matches) != 1:
        return original
    cap, levels = matches[0]
    r, model = cap['resolved'], cap['model']
    mapping = f"{r}?.kiro_byo_model_efforts"
    fallback = f"({mapping}?(Object.prototype.hasOwnProperty.call({mapping},{model})?{mapping}[{model}]:[]):undefined)"
    q = _pin_query(source,r, min(cap.start(),levels.start()))
    # [] is authoritative (including Type). A removed/changed model is not
    # allowed to inherit the previous model's capability. A degraded list
    # may use the server's resolved-model projection, never a guessed level.
    if q:
        row = f"({q}.data||[]).find(_kiroByoRow=>(_kiroByoRow.name??_kiroByoRow.model_name)==={model})?.kiro_byo_pin_effort_levels"
        authoritative = f"({q}.data||[]).some(_kiroByoRow=>Array.isArray(_kiroByoRow.kiro_byo_pin_effort_levels))"
        choice = f"(Array.isArray({row})?{row}:({authoritative}?[]:{fallback}))"
    else:
        choice = fallback
    # An explicit non-BYO catalogue is authoritative even if React Query is
    # temporarily showing placeholder rows from a previous BYO backend.
    choice = f"({r}?.models_backend&&{r}.models_backend!==\"kiro-byo\"?undefined:{choice})"
    cap_rhs = source[cap.end('sep'):cap.end()]
    level_rhs = source[levels.end('sep'):levels.end()]
    replacements = [
        (cap.start(),cap.end(),f"{cap['cap']}{cap['sep']}{_BOT_EFFORT_V3}((_kiroByoLevels=>_kiroByoLevels===undefined?({cap_rhs}):_kiroByoLevels.length>0)({choice}))"),
        (levels.start(),levels.end(),f"{levels['levels']}{levels['sep']}{choice}??({level_rhs})"),
    ]
    for start,end,replacement in sorted(replacements,reverse=True):
        source = source[:start]+replacement+source[end:]
    return source


# Only the native turn metadata display expression is adapted. The stored model
# ID, routing and message body never pass through this conversion.
_TURN_LABEL_MARK = '/* kiro-byo:turn-model-display:v1 */'
_TURN_LABEL = re.compile(r'("data-testid"\s*:\s*[`\"\']turn-model[`\"\']\s*,\s*children\s*:\s*\[)([\w$]+\(([\w$]+\.model)\))(?=\s*,)')
_TURN_PATCH = re.compile(re.escape(_TURN_LABEL_MARK + model_ui.DISPLAY_RESOLVER + '(') + r'([\w$]+\.model),([\w$]+\(\1\)),(\{[^{}]*\})\)')

def _patch_turn_model_display(source: str, names=None) -> str:
    names = display_labels() if names is None else names
    def expr(raw, fallback):
        return _TURN_LABEL_MARK + model_ui.display_expr(raw, fallback, names)
    if _TURN_LABEL_MARK in source:
        matches = list(_TURN_PATCH.finditer(source))
        if len(matches) != 1 or source.count(_TURN_LABEL_MARK) != 1:
            raise DashboardPatchError('partial or ambiguous native turn model display patch')
        m=matches[0]
        return source[:m.start()] + expr(m[1],m[2]) + source[m.end():]
    matches=list(_TURN_LABEL.finditer(source))
    if not matches:
        return source
    if len(matches)!=1:
        raise DashboardPatchError('ambiguous native turn model display seam')
    m=matches[0]
    return source[:m.start(2)] + expr(m[3],m[2]) + source[m.end(2):]


def discover_dashboard_patches(crew_package: Path, *, timing_asset: Path | None = None) -> list[DashboardAssetPatch]:
    dist = crew_package / 'static' / 'dist'
    _bundle_contract(dist)
    index = dist / 'index.html'
    original = index.read_text(encoding='utf-8')
    try:
        replacement = block(timing_asset=timing_asset)
    except OSError as exc:
        raise DashboardPatchError(
            'Kiro BYO dashboard resource missing or unreadable: crew11_ui_timing.js / crew11_provider_groups.js / crew11_model_labels.js; '
            'check that the current App bundle contains src/kiro_byo/assets/crew11_ui_timing.js '
            'before updating the Crew integration'
        ) from exc
    if START in original or END in original:
        if original.count(START) != 1 or original.count(END) != 1:
            raise DashboardPatchError('Crew 0.11 BYO label guard markers are incomplete or duplicated')
        start = original.index(START)
        # Previous markers are BYO-owned and already uniqueness-checked. A
        # minified index may have no newline before the marker.
        if original[max(0, start - 2):start] == '  ':
            start -= 2
        end = original.index(END) + len(END)
        if original[end:end + 1] == '\n':
            end += 1
        patched = original[:start] + replacement + original[end:]

    else:
        import re
        heads = list(re.finditer(r'</head\s*>', original, re.IGNORECASE))
        if len(heads) != 1:
            raise DashboardPatchError('Crew 0.11 dashboard requires one </head>')
        pos = heads[0].start()
        patched = original[:pos] + replacement + original[pos:]
    from . import crew_asset_delivery as delivery
    patches = []
    revised_assets = {}
    names = display_labels()
    editor_candidates = []
    editor_patched = []
    catalog_patched = []
    refresh_patched = []
    for asset in sorted(dist.rglob('*.js')):
        source = asset.read_text(encoding='utf-8')
        if all(a in source for a in ('effortCapable', 'effortLevels')):
            editor_candidates.append(asset.name)
        updated = _patch_turn_model_display(_patch_catalogue_refresh(_patch_catalogue_metadata(_patch_bot_editor_effort(source))), names)
        updated = model_ui.patch_profile(updated,names)
        updated = model_ui.patch_editor_labels(updated,names)
        if _BOT_EFFORT_V3 in updated:
            editor_patched.append(asset.name)
        if _BOT_CATALOG_MARKER in updated:
            catalog_patched.append(asset.name)
        if _BOT_QUERY_MARKER in updated:
            refresh_patched.append(asset.name)
        if updated != source or any(marker in source for marker in (_BOT_EFFORT_MARKER,_BOT_EFFORT_V2,_BOT_EFFORT_V3,_BOT_CATALOG_MARKER,_BOT_QUERY_MARKER,_TURN_LABEL_MARK,model_ui.PROFILE_MARK,model_ui.EDITOR_LABEL_MARK)):
            if asset.is_symlink() or not asset.resolve().is_relative_to(dist.resolve()):
                raise DashboardPatchError('redirected BYO dashboard module: ' + asset.name)
            patches.append(DashboardAssetPatch(asset, source, updated, updated != source))
            if any(marker in updated for marker in delivery.ASSET_MARKERS):
                revised_assets['/' + asset.relative_to(dist).as_posix()] = updated
                if any(asset.with_name(asset.name + ext).exists() for ext in ('.br', '.gz')):
                    owner = crew_package / delivery.OWNER[len(delivery.PREFIX):]
                    if not owner.is_file():
                        raise DashboardPatchError('precompressed BYO module without supported static delivery owner: ' + asset.name)
    try:
        patched = delivery.revise_import_map(patched, revised_assets)
    except delivery.PatchError as exc:
        raise DashboardPatchError(str(exc)) from exc
    patches.insert(0, DashboardAssetPatch(index, original, patched, original != patched))
    if not editor_patched:
        import warnings
        warnings.warn('Kiro BYO Bot effort adapter NOT installed: no matching native editor expression; candidate chunks: ' + ', '.join(editor_candidates), RuntimeWarning, stacklevel=2)
    if not catalog_patched or not refresh_patched:
        import warnings
        warnings.warn('Kiro BYO shared catalog adapter incomplete: metadata=' + str(bool(catalog_patched)) + ', refresh=' + str(bool(refresh_patched)), RuntimeWarning, stacklevel=2)
    return patches


def dashboard_effort_report(crew_package: Path) -> dict:
    """Inspect actual installed assets, not the App version or planned patch.

    This is static integration evidence only. It deliberately does not claim
    that a browser loaded the asset, a pin was saved, or ACP used the effort.
    Only source-relative paths are recorded; no config, model data or tokens.
    """
    from .crew_pin_effort_patch import OWNERS, PREFIX as SOURCE_PREFIX, MARK as PIN_MARK
    dist = crew_package / 'static' / 'dist'
    report = {'scope': 'installed_source_only', 'editor_candidates': [],
              'editor_v3': [], 'editor_legacy': [], 'catalog_metadata': [],
              'catalog_refresh': [], 'turn_model_display': [], 'profile_capabilities': [], 'editor_display': [], 'profile_candidates': [], 'turn_candidates': [], 'editor_display_candidates': [], 'pin_storage': [], 'read_errors': []}
    for path in sorted(dist.rglob('*.js')) if dist.is_dir() else []:
        rel = path.relative_to(crew_package).as_posix()
        try:
            if path.is_symlink() or not path.resolve().is_relative_to(crew_package.resolve()):
                report['read_errors'].append(rel)
                continue
            source = path.read_text(encoding='utf-8')
        except (OSError, UnicodeError):
            report['read_errors'].append(rel)
            continue
        if 'effortCapable' in source and 'effortLevels' in source:
            report['editor_candidates'].append(rel)
        if 'crew-profile-setting-' in source and 'profile_worker_effort' in source:
            report['profile_candidates'].append(rel)
        if '"data-testid":`turn-model`' in source:
            report['turn_candidates'].append(rel)
        if 'next-model-uses-line' in source:
            report['editor_display_candidates'].append(rel)
        for key, markers in (
            ('editor_v3', (_BOT_EFFORT_V3,)),
            ('editor_legacy', (_BOT_EFFORT_MARKER, _BOT_EFFORT_V2)),
            ('catalog_metadata', (_BOT_CATALOG_MARKER,)),
            ('catalog_refresh', (_BOT_QUERY_MARKER,)),
            ('turn_model_display', (_TURN_LABEL_MARK,)),
            ('profile_capabilities', (model_ui.PROFILE_MARK,)),
            ('editor_display', (model_ui.EDITOR_LABEL_MARK,)),
        ):
            if any(marker in source for marker in markers):
                report[key].append(rel)
    for owner in OWNERS:
        rel = owner[len(SOURCE_PREFIX):]
        path = crew_package / rel
        if path.is_file() and not path.is_symlink() and path.resolve().is_relative_to(crew_package.resolve()):
            try:
                if PIN_MARK in path.read_text(encoding='utf-8-sig'):
                    report['pin_storage'].append(rel)
            except (OSError, UnicodeError):
                report['read_errors'].append(rel)
    from . import crew_asset_delivery as delivery
    patched_modules = sorted(set(report['editor_v3'] + report['editor_legacy'] + report['catalog_metadata'] + report['catalog_refresh'] + report['turn_model_display'] + report['profile_capabilities'] + report['editor_display']))
    report['compressed_siblings'] = [rel + suffix for rel in patched_modules for suffix in ('.br', '.gz')
                                     if (crew_package / (rel + suffix)).is_file()]
    report['identity_delivery'] = delivery.installed_delivery(crew_package)
    report['versioned_modules'] = []
    try:
        index_source = (dist / 'index.html').read_text(encoding='utf-8')
        matches = list(delivery._MAP.finditer(index_source))
        imports = json.loads(matches[0][2]).get('imports', {}) if len(matches) == 1 else {}
        for rel in patched_modules:
            url = '/' + (crew_package / rel).relative_to(dist).as_posix()
            current = (crew_package / rel).read_text(encoding='utf-8')
            if imports.get(url) == url + delivery._REVISION + delivery.asset_revision(current):
                report['versioned_modules'].append(rel)
    except (OSError, UnicodeError, ValueError, AttributeError, TypeError):
        pass
    report['missing'] = [key for key in ('editor_v3', 'catalog_metadata', 'catalog_refresh') if not report[key]]
    for candidate, installed in (('profile_candidates','profile_capabilities'),('turn_candidates','turn_model_display'),('editor_display_candidates','editor_display')):
        if set(report[candidate]) - set(report[installed]):
            report['missing'].append(installed)
    if report['compressed_siblings'] and not report['identity_delivery']:
        report['missing'].append('static_asset_delivery')
    if report['compressed_siblings'] and report['versioned_modules'] != patched_modules:
        report['missing'].append('static_asset_revision')
    if len(report['pin_storage']) != len(OWNERS):
        report['missing'].append('pin_storage')
    if report['editor_legacy']:
        report['missing'].append('legacy_editor_upgrade')
    if report['read_errors']:
        report['missing'].append('asset_read')
    report['static_complete'] = not report['missing']
    report['runtime_verified'] = False
    return report
