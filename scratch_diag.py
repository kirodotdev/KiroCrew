import os, subprocess, sys, tempfile, pathlib
tmp = pathlib.Path(tempfile.mkdtemp())
(tmp/"nested.py").write_text(
"from kiro_crew.cron_script import Skip\n"
"def run(ctx):\n"
"    try:\n"
"        ctx.call_tool('srv', 'get', {})\n"
"    except Exception as exc:\n"
"        print('kind=' + str(getattr(exc, 'kind', None)), type(exc).__name__, str(exc)[:600])\n"
"        raise Skip()\n")
child = (
"import argparse, sys\n"
"from unittest.mock import patch\n"
"from kiro_crew.cli_commands import _cron_preview\n"
"script = sys.argv[1]\n"
"srv = ([sys.executable, '-c', 'pass'], {})\n"
"args = argparse.Namespace(script=script + ':run', message='m', env=[])\n"
"found = (script, 'run')\n"
"with patch('kiro_crew.cron_script.resolve_script_path', return_value=found):\n"
"    with patch('kiro_crew.cron_script_mcp._resolve_mcp_server', return_value=srv):\n"
"        _cron_preview(args)\n")
home = tmp/"user"; home.mkdir()
env = {**os.environ, "HOME": str(home), "KIRO_HOME": str(home/".kiro"), "KIROCREW_HOME": str(home/".kiro"/"crew")}
for outer in (True, False):
    pre = ["/usr/bin/sandbox-exec","-p","(version 1)(allow default)"] if outer else []
    r = subprocess.run(pre+[sys.executable,"-I","-B","-c",child,str(tmp/"nested.py")],capture_output=True,text=True,env=env,cwd=tmp,timeout=120)
    print("=== outer", outer, "rc", r.returncode); print("STDOUT:", r.stdout); print("STDERR:", r.stderr)
