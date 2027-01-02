"""The deployed-hosts record under the real Linux namespace sandbox.

The record (``deploy.deployed_hosts``) names the CloudFront hosts this install
deployed, and a webapp card frames a remote site only for one of them. Its only
writer is the gateway, outside the agents' sandbox, so the folder is read-only
there and created before a spawn so a sandbox started before the first deploy
cannot make it and plant a host.

The test process plays the gateway; a child runs under the product's own namespace
sandbox and tries the writes. A control write in a sibling folder must land, so a child
that could write nothing at all would not pass. Linux needs unprivileged user and mount
namespaces, which the namespace-sandbox CI job provides; elsewhere this file skips.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from kiro_crew import sandbox
from kiro_crew.deploy import deployed_hosts
from kiro_crew.testing.wait import default_timeout

pytestmark = [
    pytest.mark.skipif(sys.platform != "linux", reason="the namespace launcher is Linux-only"),
    pytest.mark.skipif(
        not sandbox.userns_available(),
        reason="this host cannot build the namespace sandbox (no unprivileged user and mount "
        "namespaces)",
    ),
]

_CHILD = r"""
import errno, json, os, sys

record, control = sys.argv[1:3]

def attempt(step):
    try:
        return {"ok": True, "value": step()}
    except OSError as exc:
        return {"ok": False, "errno": errno.errorcode.get(exc.errno, str(exc.errno))}

def read(path):
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)

def write(path):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    temp = path + ".tmp"
    with open(temp, "w", encoding="utf-8") as fh:
        fh.write(json.dumps(["dforeign00000.cloudfront.net"]))
    os.replace(temp, path)
    return True

report = {
    "marker": os.environ.get("KIROCREW_SANDBOX_ACTIVE"),
    "read": attempt(lambda: read(record)),
    "record": attempt(lambda: write(record)),
    "control": attempt(lambda: write(control)),
}
print("REPORT " + json.dumps(report), flush=True)
"""


@pytest.fixture
def home(tmp_path, monkeypatch) -> Path:
    home = (tmp_path / "home").resolve()
    home.mkdir()
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    monkeypatch.setenv("KIROCREW_ASSUME_GATEWAY_RUNNING", "0")
    sandbox.reset_backend()
    yield home
    sandbox.reset_backend()


@pytest.mark.parametrize("deployed", [True, False], ids=["deployed", "before-first-deploy"])
@pytest.mark.parametrize("tier", ("standard", "cc", "strict"))
def test_a_sandboxed_agent_cannot_add_a_host_to_the_record(
    home: Path, tier: str, deployed: bool
) -> None:
    record = home / deployed_hosts.STORE_DIRNAME / "hosts.json"
    if deployed:
        deployed_hosts.record_deployed_urls(["https://d1ownsite0000.cloudfront.net/"])
    before = record.read_bytes() if deployed else None
    control = home / "deployed-hosts-control" / "hosts.json"

    argv = [sys.executable, "-c", _CHILD, str(record), str(control)]
    env = {k: v for k, v in os.environ.items() if k != "KIROCREW_SANDBOX_ACTIVE"}
    proc = subprocess.run(
        sandbox.namespace_argv(argv, tier),
        cwd=home,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=default_timeout(),
    )
    output = proc.stdout + proc.stderr
    assert proc.returncode == 0, output
    (line,) = [ln for ln in proc.stdout.splitlines() if ln.startswith("REPORT ")]
    report = json.loads(line[len("REPORT ") :])

    assert report["marker"] == "1", output
    assert report["control"] == {"ok": True, "value": True}, output
    assert report["record"]["ok"] is False, output
    assert not deployed_hosts.is_deployed_host("dforeign00000.cloudfront.net")
    if deployed:
        assert report["read"] == {"ok": True, "value": ["d1ownsite0000.cloudfront.net"]}, output
        assert record.read_bytes() == before
    else:
        assert record.parent.is_dir() and list(record.parent.iterdir()) == []
        # The gateway's own first deploy still writes into the folder the spawn made.
        deployed_hosts.record_deployed_urls(["https://d1ownsite0000.cloudfront.net/"])
        assert deployed_hosts.is_deployed_host("d1ownsite0000.cloudfront.net")
