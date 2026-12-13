#!/usr/bin/env python3
"""Compare the actual previous Core source with this Core on identical local data.
Not an end-to-end benchmark, network benchmark, or RSS measurement.
"""
import argparse,json,os,statistics,subprocess,sys,tempfile,time,tracemalloc,zipfile
from pathlib import Path

def worker():
    from kiro_byo.state_io import _append_bounded_jsonl
    from kiro_byo.acp.acp_server import AcpServer
    from kiro_byo.config import KiroByoConfig,ProviderSpec,ModelSpec
    from test_0103_utility_identity import session
    def measure(fn):
        samples=[]
        for _ in range(3):
            start=time.perf_counter();fn();samples.append((time.perf_counter()-start)*1000)
        tracemalloc.start();fn();_,peak=tracemalloc.get_traced_memory();tracemalloc.stop()
        return {'median_ms':round(statistics.median(samples),3),'peak_python_bytes':peak}
    def ledger():
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/'events.jsonl';row={'event':'benchmark','payload':'x'*1024}
            p.write_bytes((json.dumps(row)+'\n').encode()*1800)
            _append_bounded_jsonl(p,row,3000)
            for _ in range(100):_append_bounded_jsonl(p,row,3000)
            assert len(p.read_bytes().splitlines())==1901
    providers=tuple(ProviderSpec(f'p{i}',f'Provider {i}','openai-compatible','https://example.invalid/v1','',tuple(ModelSpec(f'p{i}',f'Provider {i}',f'm{j}',f'Shared {j}') for j in range(200))) for i in range(5))
    def catalog():
        cfg=KiroByoConfig(providers,mode_pack='core');s=session();s.model=cfg.public_models[-1][0]
        data=AcpServer._session_models_payload(s,cfg)
        assert len(data['availableModels'])==1000
    print(json.dumps({'ledger_100_appends':measure(ledger),'catalog_1000_models':measure(catalog)}))

def main():
    parser=argparse.ArgumentParser();parser.add_argument('baseline',type=Path);parser.add_argument('output',type=Path);args=parser.parse_args()
    root=Path(__file__).resolve().parents[1]
    with tempfile.TemporaryDirectory() as d:
        with zipfile.ZipFile(args.baseline) as z:
            for name in z.namelist():
                if name.startswith(('Core/src/','Core/tests/')) and not name.endswith('/'):
                    z.extract(name,d)
        def run(src):
            return json.loads(subprocess.check_output([sys.executable,__file__,'--worker'],env={**os.environ,'PYTHONPATH':os.pathsep.join(map(str,[src/'src',src/'tests']))},text=True,cwd=src,timeout=120))
        before=run(Path(d)/'Core');after=run(root)
    result={'baseline':args.baseline.name,'python':sys.version.split()[0],'before':before,'after':after,'speedup':{k:round(before[k]['median_ms']/after[k]['median_ms'],2) for k in before},'scope':'local synthetic hot paths; not whole process RSS, network or native Crew'}
    args.output.write_text(json.dumps(result,indent=2)+'\n');print(json.dumps(result,indent=2))
if __name__=='__main__':
    if sys.argv[1:]==['--worker']:worker()
    else:main()
