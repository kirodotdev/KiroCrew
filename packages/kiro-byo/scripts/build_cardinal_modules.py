#!/usr/bin/env python3
"""Developer-only: create matching reviewed module ZIPs and Core inventory."""
from pathlib import Path
import argparse
import hashlib
import json
import zipfile

ROOT = Path(__file__).resolve().parents[1]
MODULES = {'byom': 'BYOM.zip', 'tool_layer': 'Tool_Module.zip', 'format_module': 'Format_Module.zip'}


def build(output: Path):
    output.mkdir(parents=True, exist_ok=True)
    inventory = {}
    for name, filename in MODULES.items():
        source = ROOT / 'src/kiro_byo/cardinal_modules' / name
        paths = sorted(p for p in source.iterdir() if p.is_file() and p.suffix == '.py')
        if not paths or not (source / '__init__.py').is_file():
            raise ValueError(f'complete {name} source is required')
        content = {p.name: p.read_bytes() for p in paths}
        manifest = {'format':'kiro-byo-cardinal-module', 'api':1, 'id':name,
                    'core_version':(ROOT/'VERSION').read_text().strip(),
                    'files':{p: hashlib.sha256(data).hexdigest() for p,data in content.items()}}
        inventory[name] = manifest
        with zipfile.ZipFile(output / filename, 'w', zipfile.ZIP_DEFLATED, compresslevel=9) as z:
            for path, data in [('manifest.json', json.dumps(manifest, sort_keys=True, indent=2).encode()),
                               *((f'payload/{p}', data) for p,data in content.items())]:
                info = zipfile.ZipInfo(path, (2026,11,15,0,0,0))
                info.create_system = 3
                info.external_attr = 0o100644 << 16
                z.writestr(info, data, compress_type=zipfile.ZIP_DEFLATED, compresslevel=9)
    (ROOT/'cardinal_module_manifest.json').write_text(json.dumps(inventory, sort_keys=True, indent=2)+'\n', encoding='utf-8', newline='\n')
    return inventory


if __name__ == '__main__':
    p=argparse.ArgumentParser(); p.add_argument('--output-dir',type=Path,required=True)
    print(json.dumps(build(p.parse_args().output_dir),indent=2))
