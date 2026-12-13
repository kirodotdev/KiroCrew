"""Native RC1 model presentation and capability consumers.

These are exact, guarded component seams, not DOM-injected controls. The
catalogue remains authoritative; an official harness never reads BYO rows.
"""
from __future__ import annotations
import json
import re

from .crew_dashboard_patch import DashboardPatchError

PROFILE_MARK = '/* kiro-byo:crew-profile-capabilities:v1 */'
EDITOR_LABEL_MARK = '/* kiro-byo:crew-editor-display:v1 */'
# undefined means native fallback; [] is an authoritative BYO no-control result.
LEVEL_RESOLVER = '''((model,backend,rows,resolved)=>{const list=Array.isArray(rows)?rows:[], map=resolved?.kiro_byo_model_efforts,hasRows=list.some(r=>Array.isArray(r?.kiro_byo_pin_effort_levels));if(backend&&backend!=="kiro-byo")return undefined;if(!backend&&!hasRows&&!map)return undefined;if(/^(?:kiro-byo-type:|byo:)[a-z0-9_-]+:[a-z0-9_-]+$/.test(model||""))return [];const levels=list.find(r=>(r?.name??r?.model_name)===model)?.kiro_byo_pin_effort_levels;if(Array.isArray(levels))return levels;if(hasRows)return [];if(resolved?.models_backend&&resolved.models_backend!=="kiro-byo")return [];return map&&Object.prototype.hasOwnProperty.call(map,model)&&Array.isArray(map[model])?map[model]:[]})'''

# Keep the label fallback exactly as the old picker: namespaced, title-cased
# Type ID only. Never transform arbitrary provider IDs or arbitrary text.
DISPLAY_RESOLVER = '''((v,f,m)=>{if(Object.prototype.hasOwnProperty.call(m,v))return m[v];const a=/^(?:kiro-byo-type:|byo:)([a-z0-9_-]+):([a-z0-9_-]+)$/.exec(v||"");return a?a[2].split(/[-_]+/).filter(Boolean).map(s=>s[0].toUpperCase()+s.slice(1)).join(" ")+" Type":f})'''


def display_table(names):
    table={key: val['short'] for key,val in names.items()}
    table.update({'byo:'+key[len('kiro-byo-type:'):]: value for key,value in list(table.items()) if key.startswith('kiro-byo-type:')})
    return json.dumps(table, ensure_ascii=True, sort_keys=True,separators=(',', ':'))


def display_expr(value, fallback, names):
    return f'{DISPLAY_RESOLVER}({value},{fallback},{display_table(names)})'


def _one(source, old, new):
    if source.count(old)!=1:
        raise DashboardPatchError('native Crew profile model contract missing or ambiguous: '+old[:100])
    return source.replace(old,new,1)


def _display_decl(names):
    return '_kiroByoDisplay=v=>'+display_expr('v','v',names)


def _replace_display_table(source,names):
    # Refresh only the generated declaration when optional mode packs change.
    pattern=re.compile(re.escape('_kiroByoDisplay=v=>'+DISPLAY_RESOLVER+'(v,v,')+r'\{[^{}]*\}\)')
    matches=list(pattern.finditer(source))
    if len(matches)!=1:
        raise DashboardPatchError('partial native model display declaration')
    m=matches[0]
    return source[:m.start()]+_display_decl(names)+source[m.end():]


# Match the compiled structure, not the minifier's local names. Stable field
# names, i18n keys, and equality of captured identifiers form the contract.
_ID = r'[A-Za-z_$][A-Za-z0-9_$]*'


def _unique(source, pattern, seam):
    matches = list(re.finditer(pattern, source))
    if len(matches) != 1:
        raise DashboardPatchError(f'native Crew {seam} contract missing or ambiguous ({len(matches)} matches)')
    return matches[0]


def _capture(name):
    return f'(?P<{name}>{_ID})'


def patch_profile(source,names):
    if 'crew-profile-setting-' not in source or 'profile_worker_effort' not in source:
        return source
    if PROFILE_MARK in source:
        if source.count(PROFILE_MARK)!=1 or LEVEL_RESOLVER not in source:
            raise DashboardPatchError('partial native profile capability adapter')
        return _replace_display_table(source,names)
    if '_kiroByo' in source:
        raise DashboardPatchError('native profile helper name collision')
    # Capture the query, resolved profile, and both effort declarations before
    # changing anything. All replacements are uniquely checked; no fallback
    # that could silently lose capabilities or attach to another component.
    q = _unique(source, r','+_capture('catalog')+'='+_capture('hook')+r'\(\{enabled:!0\}\),\{data:'+_ID+r',error:'+_ID+r'\}', 'profile catalog query')
    h = _unique(source, _capture('effective')+'='+_capture('resolved')+r'\?\.kas_pin_harnesses\?\.includes\('+_capture('backend')+r'\)\?'+r'(?P=resolved)\.kas_pin_landing\|\|`kas`:(?P=backend),'+_capture('query')+'='+_ID+r'\(\{queryKey:\[`available-models`,`harness`,(?P=effective)\],queryFn:\(\)=>'+_ID+r'\.harnessModels\((?P=effective)\),enabled:!!(?P=effective)\}\)', 'profile harness query')
    v=h.groupdict(); effective,resolved,backend,query=(v[k] for k in ('effective','resolved','backend','query'))
    own = _unique(source, _capture('own')+'='+_capture('model')+r'\|\|'+_ID+r'\(`pages\.membersPage\.profile_worker_own_model_fallback`', 'profile own model')
    dm=own['model']; d = _unique(source, r','+_capture('cap')+'='+_capture('supports')+r'\('+re.escape(dm)+r'\),\{data:', 'profile primary effort')
    cap,supports=d['cap'],d['supports']
    w = _unique(source, _capture('cap')+'='+re.escape(supports)+r'\('+_capture('model')+r'\)\|\|!!'+_capture('current')+','+_capture('fallback')+'=', 'profile worker effort')
    wc,wm,current,fallback=(w[k] for k in ('cap','model','current','fallback'))
    guard=_unique(source,r'\.\.\.'+re.escape(cap)+r'\|\|'+_capture('get')+r'\(`reasoning_effort`\)\?\[','profile primary effort guard')
    primary=_unique(source,r'options:'+_capture('options')+r'\.map\(e=>\(\{value:e,label:e===``\?'+_ID+r'\(`pages\.kiroCrewAgentsPage\.inherited`\):'+_ID+r'\(e\)', 'profile primary effort options')
    worker=_unique(source,r'options:'+re.escape(primary['options'])+r'\.map\(e=>\(\{value:e,label:e===``\?'+re.escape(fallback)+r':'+_ID+r'\(e\)\}\)\)', 'profile worker effort options')
    label=_unique(source,_ID+r'=e=>e===`auto`\?'+_ID+r'\(`pages\.kiroCrewAgentsPage\.inherited`\):e,','profile primary model label')
    wl=_unique(source,_ID+r'=e=>e==='+_ID+r'\?'+_ID+r'\(`pages\.membersPage\.profile_worker_same_as`,\{name:'+_capture('name')+r'\}\):e==='+_ID+r'\?'+_ID+r'\(`pages\.membersPage\.profile_worker_auto`\):e,','profile worker model label')
    hint=_unique(source,r'profile_model_inherited_hint`,\{model:'+re.escape(resolved)+r'\.model\}\):void 0','profile inherited label')
    whint=_unique(source,r'\{name:'+re.escape(wl['name'])+r',model:'+_capture('worker')+r',own:'+re.escape(own['own'])+r'\}','profile worker hint')
    km=_unique(source,r'profile_harness_keeps_model`,\{model:'+_capture('model')+r'\}','profile keep model')
    kw=_unique(source,r'profile_harness_keeps_worker`,\{model:'+_capture('model')+r'\}','profile keep worker')
    if not q.start()<d.start()<h.start()<w.start():
        raise DashboardPatchError('native profile hook ordering changed')
    hook=q['hook']; catalog=q['catalog']; opts=primary['options']
    # Preserve native hook order relative to the harness query, moving the
    # catalogue call only after its backend has been resolved, unconditionally.
    query_new=h.group().replace(',enabled:!!'+effective+'})', ',enabled:!!'+effective+',refetchInterval:'+effective+'===`kiro-byo`?10000:!1})')
    split=query_new.index(','+query+'=')
    query_new=(query_new[:split]+','+PROFILE_MARK+
       f'_kiroByoBackend={backend}?{effective}:({resolved}?.acp_backend?{resolved}?.inherited_harness:({resolved}?.models_backend||{resolved}?.inherited_harness||{resolved}?.harness)),{catalog}={hook}({{enabled:!0,backend:_kiroByoBackend}})'+query_new[split:]+','+
       '_kiroByoLevelsFor=model=>'+LEVEL_RESOLVER+f'(model,_kiroByoBackend,{backend}?{query}.data:{catalog}.data,{resolved}),'+_display_decl(names)+','+
       f'_kiroByoDmLevels=_kiroByoLevelsFor({dm}),{cap}=_kiroByoDmLevels===undefined?{supports}({dm}):_kiroByoDmLevels.length>0')
    pairs=[(q.group(),q.group()[q.group().index(',{data:'):]),
      (d.group(),',{data:'),(h.group(),query_new),
      (w.group(),f'_kiroByoWorkerLevels=_kiroByoLevelsFor({wm}),{wc}=_kiroByoWorkerLevels===undefined?({supports}({wm})||!!{current}):_kiroByoWorkerLevels.length>0,{fallback}='),
      (guard.group(),f'...(_kiroByoDmLevels===undefined?({cap}||{guard["get"]}(`reasoning_effort`)):{cap})?['),
      (primary.group(),primary.group().replace('options:'+opts,'options:(_kiroByoDmLevels===undefined?'+opts+':[``,..._kiroByoDmLevels])',1)),
      (worker.group(),worker.group().replace('options:'+opts,'options:(_kiroByoWorkerLevels===undefined?'+opts+':[``,..._kiroByoWorkerLevels])',1)),
      (label.group(),label.group()[:-3]+':_kiroByoDisplay(e),'),
      (wl.group(),wl.group()[:-3]+':_kiroByoDisplay(e),'),
      (hint.group(),hint.group().replace('model:'+resolved+'.model','model:_kiroByoDisplay('+resolved+'.model)')),
      (own.group(),own.group().replace('='+dm+'||','=_kiroByoDisplay('+dm+')||',1)),
      (whint.group(),whint.group().replace('model:'+whint['worker'],'model:_kiroByoDisplay('+whint['worker']+')')),
      (km.group(),km.group().replace('model:'+km['model'],'model:_kiroByoDisplay('+km['model']+')')),
      (kw.group(),kw.group().replace('model:'+kw['model'],'model:_kiroByoDisplay('+kw['model']+')'))]
    for old,new in pairs: source=_one(source,old,new)
    return source


def patch_editor_labels(source,names):
    if 'next-model-uses-line' not in source or 'model_runs_instead' not in source:
        return source
    if EDITOR_LABEL_MARK in source:
        if source.count(EDITOR_LABEL_MARK)!=1:
            raise DashboardPatchError('duplicate native editor label adapter')
        return _replace_display_table(source,names)
    if '_kiroByoDisplay' in source:
        raise DashboardPatchError('native editor label helper name collision')
    full=_unique(source,r'\{harness:'+_capture('harness')+',picked:'+_capture('picked')+r'\?\.model,model:'+_capture('model')+r'\.model\}', 'editor model label')
    harness,picked,model=(full[k] for k in ('harness','picked','model'))
    pairs=[(full.group(),f'{{harness:{harness},picked:_kiroByoDisplay({picked}?.model),model:_kiroByoDisplay({model}.model)}}'),
           (f'{{harness:{harness},picked:{picked}?.model}}',f'{{harness:{harness},picked:_kiroByoDisplay({picked}?.model)}}'),
           (f'model_uses`,{{model:{model}.model}}',f'model_uses`,{{model:_kiroByoDisplay({model}.model)}}')]
    for old,new in pairs: source=_one(source,old,new)
    return EDITOR_LABEL_MARK+'const '+_display_decl(names)+';'+source
