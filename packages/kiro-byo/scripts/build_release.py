#!/usr/bin/env python3
"""Build Core-only App and current-source archives without retired code or plugin payloads."""
from __future__ import annotations
import argparse, hashlib, json, re, runpy, tomllib, zipfile
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
APP_ROOT={'app.json','BUILD_INFO.json','VERSION','INSTALL.txt','install_crew.py',
          'configure.ps1','manage.ps1','manage_cardinal_modules.py','cardinal_module_manifest.json','Recover-Crew-Startup.ps1','Recover-Crew-Startup.cmd'}
# Runtime is source-patch only; exclude legacy EXE launch/build utilities.
APP_DIRS={'assets','backend','config','src','ui','integration','docs'}
APP_DOCS={'CARDINAL_CLASSIFICATION_110.md','ACCOUNT_MODULE_110.md','RESOURCE_PROVIDER_ACCOUNT_0112.md','ARCHITECTURE.md','INSTALLATION.md','LOCALIZATION.md','PLUGIN_API.md','WINDOWS.md'}
EXCLUDE_PARTS={'__pycache__','.pytest_cache','.mypy_cache','.ruff_cache','.git','.venv','node_modules','dist','build','target'}
# A git checkout (and a linked worktree) exposes .git/.gitignore as files.
# They are VCS metadata, not release payload: skip them instead of treating
# them as private artifacts, while still failing closed on other dotfiles.
VCS_FILES={'.git','.gitignore','.gitattributes','.gitmodules'}
EXCLUDE_SUFFIX={'.pyc','.pyo','.zip','.whl'}
MUTABLE={'config/providers.json','config/native_tools.json','config/acp_agents.json','config/account_authorizations.json','config/tool_providers.json','config/tool_layer/providers.json'}
PRIVATE_NAMES={'providers.json','native_tools.json','acp_agents.json','account_authorizations.json','tool_providers.json'}
PRIVATE_SUFFIXES={'.so','.dylib','.dll','.rlib','.a','.lib','.pdb','.exe','.log','.bak','.tmp','.pem','.key','.pfx','.p12'}
# Source retains release research, regressions and build/verification material.
DEV_ONLY={'assets/icon-source.svg','assets/logo_bw_text.png','config/architecture_budget.json'}
RUNTIME_ROOT={'app.json','VERSION','configure.ps1','manage.ps1','install_crew.py','manage_cardinal_modules.py','cardinal_module_manifest.json'}

def all_files():
    files=[]
    packaging = runpy.run_path(str(Path(__file__).resolve().with_name("package_clean_source.py")))
    for p in packaging['iter_files'](ROOT, ignore=EXCLUDE_PARTS, skip_top={'data'}):
        rel=p.relative_to(ROOT)
        packaging['reject_native_experiment'](rel)
        if not p.is_file() or rel.name.casefold() in VCS_FILES: continue
        key=rel.as_posix()
        if p.suffix.lower() in EXCLUDE_SUFFIX or key in MUTABLE or key.startswith('data/'): continue
        if rel.parts[0] == 'config' and (len(rel.parts) != 2 or rel.name not in packaging['PUBLIC_CONFIG_FILES']):
            raise ValueError(f'unreviewed non-example configuration in Core release: {rel}')
        # Keep accidental credentials, local backups and debug logs out of both
        # archives, including Windows case variants of mutable config names.
        if (any(part.startswith('.') for part in rel.parts)
                or any(part.casefold() in PRIVATE_NAMES for part in rel.parts)
                or p.suffix.lower() in PRIVATE_SUFFIXES):
            raise ValueError(f'private or unreviewed artifact in Core release: {rel}')
        if key in {'src/kiro_byo/policy_packs/tiga.json', 'src/kiro_byo/policy_packs/dyna.json', 'src/kiro_byo/policy_packs/gaia.json',
                   'src/kiro_byo/policy_packs/policy_pack_hashes.json'}: raise RuntimeError('optional strategy leaked into Core source')
        if 'gaia_private' in rel.parts: raise RuntimeError('private RSI source leaked into Core')
        if 'integration' in rel.parts and (not key.startswith('integration/kiro_crew/current/') or p.suffix not in {'.json','.py'}): raise RuntimeError('unexpected host integration resource')
        files.append(rel)
    register = packaging["register_case_path"]
    case_paths = {}
    for path in files:
        register(case_paths, path.as_posix())
    return sorted(files, key=lambda p:p.as_posix())

def app_files(files):
    return [
        p for p in files if (len(p.parts) == 1 and p.name in APP_ROOT)
        or (p.parts[0] in APP_DIRS and p.as_posix() not in DEV_ONLY
            and (p.parts[0] != 'docs' or (len(p.parts) == 2 and p.name in APP_DOCS)))
    ]

def digest(files):
    h=hashlib.sha256()
    for p in app_files(files):
        key=p.as_posix()
        if not (key in RUNTIME_ROOT or p.parts[0] in APP_DIRS): continue
        h.update(key.encode());h.update(b'\0');h.update((ROOT/p).read_bytes());h.update(b'\0')
    return h.hexdigest()

def build_zip(dst, files):
    with zipfile.ZipFile(dst,'w',zipfile.ZIP_DEFLATED,compresslevel=9) as z:
        info=zipfile.ZipInfo('Kiro BYO/'); info.external_attr=0o40755<<16; z.writestr(info,b'')
        for path in files:
            info=zipfile.ZipInfo('Kiro BYO/'+path.as_posix(),date_time=(2026,11,15,0,0,0))
            info.create_system=3;info.external_attr=0o100644<<16
            z.writestr(info,(ROOT/path).read_bytes(),compress_type=zipfile.ZIP_DEFLATED,compresslevel=9)

def main():
    parser=argparse.ArgumentParser();parser.add_argument('--output-dir',type=Path,default=ROOT/'dist');parser.add_argument('--skip-wheel',action='store_true')
    args=parser.parse_args()
    version=(ROOT/'VERSION').read_text(encoding='utf-8').strip()
    if not re.fullmatch(r'0\.[0-9]+\.[0-9]+',version):
        raise SystemExit('invalid candidate VERSION')
    app_meta=json.loads((ROOT/'app.json').read_text(encoding='utf-8'))
    project_meta=tomllib.loads((ROOT/'pyproject.toml').read_text(encoding='utf-8'))
    if app_meta.get('version')!=version or project_meta['project']['version']!=version:
        raise SystemExit('App/Python package version mismatch; refusing release')
    for name in ('README.md', 'INSTALL.txt', 'docs/INSTALLATION.md'):
        text=(ROOT/name).read_text(encoding='utf-8')
        references=re.findall(r'Kiro_BYO_(0\.[0-9]+\.[0-9]+)-release\.zip',text)
        if not references or any(v!=version for v in references) or version not in text.splitlines()[0]:
            raise SystemExit(f'Current install documentation version mismatch: {name}')
    # Check the committed developer source/output stamp without requiring a compiler.
    runpy.run_path(str(ROOT/'scripts/verify_ui_typescript.py'))['check_stamp'](ROOT)
    module_states = runpy.run_path(str(ROOT/'manage_cardinal_modules.py'))['status'](ROOT)
    if any(state == 'invalid' for state in module_states.values()):
        raise SystemExit('Cardinal module payload does not match the trusted build inventory')
    architecture = runpy.run_path(str(ROOT/'scripts/verify_layers.py'))['verify'](ROOT)
    if not architecture['passed']:
        raise SystemExit('Cardinal architecture gate failed: ' + '; '.join(architecture['issues']))
    files=all_files();app=app_files(files);h=digest(app)
    info=json.loads((ROOT/'BUILD_INFO.json').read_text()); info.update({'runtime_sha256':h,'build_id':version+'+'+h[:16], 'version':version, 'release_approved':False, 'cardinal_modules':module_states, 'cardinal_groups':architecture['groups'], 'cardinal_source_ownership':architecture['source_ownership']})
    (ROOT/'BUILD_INFO.json').write_text(json.dumps(info,ensure_ascii=False,indent=2,sort_keys=True)+'\n',encoding='utf-8', newline='\n')
    files=all_files();app=app_files(files)
    if digest(files)!=digest(app): raise SystemExit('Core Source/App runtime mismatch')
    dest=args.output_dir.resolve(); dest.mkdir(parents=True,exist_ok=True)
    a=dest/f'Kiro_BYO_{version}-release.zip';s=dest/f'Kiro_BYO_{version}-source.zip'
    build_zip(a,app);build_zip(s,files)
    print(json.dumps({'app':str(a),'source':str(s),'app_files':len(app),'source_files':len(files),'runtime_sha256':h}))
if __name__=='__main__': main()
