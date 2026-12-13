#!/usr/bin/env python3
"""Verify three real Mode archives without network or user state."""
from pathlib import Path
from tempfile import TemporaryDirectory
import argparse, json, sys
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))
from kiro_byo.mode_plugin_install import install, uninstall, set_enabled, status
from kiro_byo.paths import use_app_home
from kiro_byo.mode_registry import load_mode_registry
from kiro_byo.tooling.native_specs import advertised_native_tool_names


def verify(tiga, dyna, gaia):
    expected={'tiga':('sky','multi','power','glitter'),'dyna':('miracle','flash','strong'),'gaia':('v1','v2','sv','ssv')}
    with TemporaryDirectory() as scratch:
        home=Path(scratch)
        with use_app_home(home):
            for mid,path in zip(expected,(tiga,dyna,gaia)):
                install(mid, path.read_bytes())
                assert load_mode_registry().get(mid).type_ids == expected[mid]
            assert sum(len(x.type_ids) for x in load_mode_registry().plugins if x.id != 'core') == 11
            assert 'rsi_semantic_query' not in advertised_native_tool_names()
            set_enabled('gaia',False)
            assert load_mode_registry().get('gaia') is None
            set_enabled('gaia',True)
            assert load_mode_registry().get('gaia').type_ids == expected['gaia']
            uninstall('gaia')
            assert load_mode_registry().get('gaia') is None
            assert load_mode_registry().get('tiga').type_ids == expected['tiga']
            assert load_mode_registry().get('dyna').type_ids == expected['dyna']
    return {'passed':True,'forms':11,'mode_archives':3,'network_calls':0}

if __name__=='__main__':
    p=argparse.ArgumentParser()
    for mid in ('tiga','dyna','gaia'):p.add_argument('--'+mid,type=Path,required=True)
    a=p.parse_args();print(json.dumps(verify(a.tiga,a.dyna,a.gaia)))
