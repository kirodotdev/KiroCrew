"""The Runners page's deploy templates: shipped files, filled in for this server.

Spec: ``docs/system-specs/modules/kirocrew-server.md`` section 7, deploy templates.
"""

from __future__ import annotations

import re
import shutil
import subprocess
import sys
from pathlib import Path
from unittest.mock import MagicMock

import pytest
import yaml
from kirocrew_server_pool_helpers import pool_of, world
from yaml_helpers import load_with

from kiro_crew.acp.client_claude_session import CLAUDE_ACP_TESTED_VERSION
from kiro_crew.acp.harness.claude import CLAUDE_ACP_NPM_PKG
from kiro_crew.kirocrew_server.pools import cloud_sandboxes
from kiro_crew.kirocrew_server.pools import deploy_templates as dt

SERVER = "https://crews.acme.test"
IMAGE = "registry.acme.test/runner:1.10"


def _catalog(pool_id: str = "p-abcdefgh") -> dict[str, dict]:
    return {t["id"]: t for t in dt.catalog(SERVER, pool_id=pool_id, image=IMAGE)}


def test_every_target_ships_its_files_and_names_this_servers_values() -> None:
    targets = _catalog()
    assert set(targets) == {t.id for t in dt.TARGETS}
    for target in targets.values():
        if target["tool"] not in ("docker", "kirocrew"):
            assert target["files"], target["id"]
        for f in target["files"]:
            text = f["content"]
            assert dt.EXAMPLE_SERVER not in text and dt.EXAMPLE_IMAGE not in text, f["path"]
            assert dt.EXAMPLE_POOL not in text, f["path"]
        joined = "".join(f["content"] for f in target["files"]) + target["command"]
        # A sandbox is told the server's address when it starts, not when it is built.
        assert (SERVER in joined) == (target["kind"] != "sandbox"), target["id"]
        # A token never goes into a file: only the command carries its placeholder.
        needed = [dt.TOKEN_PLACEHOLDERS[k] for k in target["tokens"]]
        assert all(p in target["command"] for p in needed), target["id"]
        assert not any(p in f["content"] for f in target["files"] for p in needed)
        assert not re.search(r"pc(reg|s_pool|s_scale)_[a-z0-9]{6,}", joined)


def test_a_sandbox_template_builds_with_a_script_that_names_no_service() -> None:
    target = _catalog()["sandbox-e2b"]
    files = {f["path"]: f["content"] for f in target["files"]}
    script = files["build_template.py"]
    assert "FROM " in files["e2b.Dockerfile"]
    # The portal swaps these two for the address of a service of one's own.
    assert "E2B_API_URL=https://api.e2b.app E2B_DOMAIN=e2b.app\n" in target["command"]
    assert "python build_template.py" in target["command"]
    assert "e2b.app" not in script


def test_the_build_script_copies_the_wheel_by_its_exact_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    files = {f["path"]: f["content"] for f in _catalog()["sandbox-e2b"]["files"]}
    (tmp_path / "e2b.Dockerfile").write_text(files["e2b.Dockerfile"], encoding="utf-8")
    sdk = MagicMock()
    monkeypatch.setitem(sys.modules, "e2b", sdk)
    monkeypatch.chdir(tmp_path)
    script = compile(files["build_template.py"], "build_template.py", "exec")
    with pytest.raises(SystemExit, match="Put one kirocrew-"):
        exec(script, {})
    sdk.Template.build.assert_not_called()

    wheel = "kirocrew-1.2.3-py3-none-any.whl"
    (tmp_path / wheel).touch()
    exec(script, {})
    [dockerfile] = sdk.Template.return_value.from_dockerfile.call_args.args
    assert f"COPY {wheel} /tmp/" in dockerfile and "*.whl" not in dockerfile
    assert sdk.Template.build.call_args.args[1] == "kirocrew-runner"


def test_a_sandbox_template_holds_claude_code_as_tested_and_the_admins_wheel() -> None:
    dockerfile = cloud_sandboxes.template_dockerfile()
    assert f"npm install -g {CLAUDE_ACP_NPM_PKG}@{CLAUDE_ACP_TESTED_VERSION} " in dockerfile
    assert "COPY kirocrew-*.whl /tmp/" in dockerfile
    # E2B's SDK takes one stage, and reads no other instruction these files need.
    steps = re.sub(r"\\\n", "", dockerfile).splitlines()
    assert {s.split()[0] for s in steps if s} == {"FROM", "RUN", "COPY"}
    assert sum(s.startswith("FROM ") for s in steps) == 1


def test_the_helm_values_take_the_whole_image_and_the_pool() -> None:
    values = next(
        f["content"]
        for f in _catalog()["pool-eks-helm"]["files"]
        if f["path"].endswith("values.yaml")
    )
    parsed = yaml.safe_load(values)
    assert parsed["image"] == IMAGE and parsed["poolId"] == "p-abcdefgh"
    assert parsed["server"] == SERVER


def test_without_a_pool_the_templates_keep_their_placeholder_pool() -> None:
    targets = {t["id"]: t for t in dt.catalog(SERVER)}
    text = targets["pool-ecs-cloudformation"]["files"][0]["content"]
    assert dt.EXAMPLE_POOL in text


def test_the_cloudformation_and_compose_files_parse() -> None:
    class Loader(yaml.SafeLoader):
        pass

    # CloudFormation's short-form tags (!Ref, !Sub, ...) as plain values.
    Loader.add_multi_constructor("!", lambda loader, suffix, node: None)
    for target in _catalog().values():
        for f in target["files"]:
            if f["path"].endswith(".yaml") and target["tool"] in ("cloudformation", "compose"):
                assert isinstance(load_with(Loader, f["content"]), dict), f["path"]


@pytest.mark.skipif(shutil.which("helm") is None, reason="helm is not installed")
def test_the_helm_chart_renders_both_modes(tmp_path: Path) -> None:
    for f in _catalog()["pool-eks-helm"]["files"]:
        path = tmp_path / f["path"]
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f["content"], encoding="utf-8")
    chart = str(tmp_path / "kirocrew-runner-pool")
    for mode, kinds in (("job", {"ScaledJob"}), ("deployment", {"Deployment", "ScaledObject"})):
        out = subprocess.run(
            ["helm", "template", "r", chart, "--set", f"mode={mode}"]
            + ["--set", "enrollmentToken=pcs_pool_x", "--set", "scaleToken=pcs_scale_y"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=True,
        ).stdout
        assert kinds <= {d["kind"] for d in yaml.safe_load_all(out) if d}
        assert IMAGE in out and "/runner/v1/pools/p-abcdefgh/scale" in out


@pytest.mark.asyncio
async def test_an_admin_reads_the_templates_for_a_pool(tmp_path: Path) -> None:
    async with world(tmp_path) as w:
        pool = await pool_of(w, everyone=True)
        status, body, _ = await w.admin.get(f"/api/v1/admin/deploy-templates?pool={pool['id']}")
        assert status == 200, body
        ecs = next(t for t in body["targets"] if t["id"] == "pool-ecs-terraform")
        assert pool["id"] in ecs["files"][0]["content"]
        assert body["placeholders"] == dt.TOKEN_PLACEHOLDERS
        status, body, _ = await w.admin.get("/api/v1/admin/deploy-templates?pool=nope")
        assert status == 400
        status, _body, _ = await w.ada.get("/api/v1/admin/deploy-templates")
        assert status == 403
