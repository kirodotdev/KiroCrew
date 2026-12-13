"""No runtime compiler dependency; pin developer output by source fingerprint."""
from pathlib import Path
import runpy
import shutil

import pytest

CORE=Path(__file__).resolve().parents[1]
TOOL=runpy.run_path(str(CORE/'scripts/verify_ui_typescript.py'))


def test_checked_in_typescript_source_and_output_fingerprints():
    TOOL['check_stamp'](CORE)


@pytest.mark.parametrize('name',TOOL['MODULES'])
@pytest.mark.parametrize('field',[0,1,2])
def test_stale_typescript_source_or_output_rejected(tmp_path,name,field):
    for module in TOOL['MODULES']:
        for rel in TOOL['module_paths'](module):
            dest=tmp_path/rel
            dest.parent.mkdir(parents=True,exist_ok=True)
            shutil.copyfile(CORE/rel,dest)
    with (tmp_path/TOOL['module_paths'](name)[field]).open('ab') as f: f.write(b'\nchanged')
    with pytest.raises(ValueError): TOOL['check_stamp'](tmp_path)


def test_development_ts_and_manifest_not_shipped_in_app():
    builder=runpy.run_path(str(CORE/'scripts/build_release.py'))
    paths={p.as_posix() for p in builder['app_files'](builder['all_files']())}
    for name in TOOL['MODULES']:
        source,output,stamp=TOOL['module_paths'](name)
        assert output in paths
        assert source not in paths and stamp not in paths
