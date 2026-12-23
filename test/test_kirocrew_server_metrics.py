"""The runner-pool metrics export (``pools.metrics``): ``/metrics`` and ``/api/v1/metrics``."""

from __future__ import annotations

import re
from pathlib import Path

import aiohttp
import pytest
from kirocrew_server_pool_helpers import LINUX, enroll_token, pool_of, world

from kiro_crew.kirocrew_server.sandboxes.runner_agent import RunnerAgent
from kiro_crew.kirocrew_server.sandboxes.runner_pool_agent import LEASES_ONLY_ENGINE


def _value(text: str, series: str) -> float:
    match = re.search(r"^" + re.escape(series) + r" (\S+)$", text, re.M)
    assert match, f"{series} not in:\n{text}"
    return float(match.group(1))


@pytest.mark.asyncio
async def test_a_scraper_with_a_metrics_token_reads_waits_and_pool_state(
    tmp_path: Path,
) -> None:
    async with world(tmp_path) as w:
        pool = await pool_of(w, everyone=True, autoscale={"min": 0, "max": 3})
        status, body, _ = await w.ada.post(
            "/api/v1/leases", {"kind": "workspace", "pools": [pool["id"]]}
        )
        assert body["lease"]["state"] == "waiting"
        w.pass_time(40)
        token = await enroll_token(w, pool["id"])
        await w.enroll(token["secret"], "linux-1", LINUX)
        w.leases.sweep()
        async with w.client.post(
            "/runner/v1/poll", json={"wait": 0}, headers={"Authorization": "Bearer pcr_nope"}
        ) as response:
            assert response.status == 401

        async with w.client.get("/metrics") as response:
            assert response.status == 401
        status, body, _ = await w.ada.post("/api/v1/admin/metrics-tokens", {"name": "prom"})
        assert status == 403
        status, made, _ = await w.admin.post("/api/v1/admin/metrics-tokens", {"name": "prom"})
        assert status == 201, made
        secret = made["secret"]
        assert secret.startswith("pcs_metrics_")
        # A metrics token is no member token.
        async with w.client.get(
            "/api/v1/crews", headers={"Authorization": f"Bearer {secret}"}
        ) as response:
            assert response.status == 401

        async with w.client.get(
            "/metrics", headers={"Authorization": f"Bearer {secret}"}
        ) as response:
            assert response.status == 200
            assert response.headers["Content-Type"].startswith("text/plain; version=0.0.4")
            text = await response.text()
        labels = f'pool="{pool["id"]}",pool_name="Build"'
        assert _value(text, f'pcs_leases{{{labels},state="starting"}}') == 1
        assert _value(text, f"pcs_leases_waiting{{{labels}}}") == 0
        assert _value(text, f'pcs_runners{{{labels},state="online"}}') == 1
        assert _value(text, f'pcs_runners{{{labels},state="busy"}}') == 1
        assert _value(text, f'pcs_lease_wait_seconds_bucket{{{labels},le="30.0"}}') == 0
        assert _value(text, f'pcs_lease_wait_seconds_bucket{{{labels},le="60.0"}}') == 1
        assert _value(text, f'pcs_lease_wait_seconds_bucket{{{labels},le="+Inf"}}') == 1
        assert _value(text, f"pcs_lease_wait_seconds_count{{{labels}}}") == 1
        assert _value(text, f"pcs_lease_wait_seconds_sum{{{labels}}}") == 40
        assert _value(text, "pcs_runner_auth_failures_total") >= 1
        assert "# TYPE pcs_lease_wait_seconds histogram" in text
        assert "ada@corp.example" not in text and "Ada" not in text

        status, data, _ = await w.admin.get("/api/v1/metrics")
        assert status == 200
        # The static runners' pool is listed too; this test's pool is "Build".
        [row] = [p for p in data["metrics"]["pools"] if p["id"] == pool["id"]]
        assert row["wait_p50_seconds"] == 40 and row["waits_last_hour"] == 1
        status, _b, _ = await w.ada.get("/api/v1/metrics")
        assert status == 403

        status, _b, _ = await w.admin.request(
            "DELETE", f"/api/v1/admin/metrics-tokens/{made['token']['id']}"
        )
        assert status == 204
        async with w.client.get(
            "/metrics", headers={"Authorization": f"Bearer {secret}"}
        ) as response:
            assert response.status == 401


@pytest.mark.asyncio
async def test_a_lost_runner_and_an_expired_hold_are_counted(tmp_path: Path) -> None:
    async with world(tmp_path) as w:
        pool = await pool_of(w, everyone=True, hold={"minutes": 5})
        token = await enroll_token(w, pool["id"])
        agent = RunnerAgent(
            server=str(w.client.make_url("")).rstrip("/"),
            token=token["secret"],
            name="linux-1",
            labels=[],
            capacity=2,
            state_dir=tmp_path / "state",
            engine=LEASES_ONLY_ENGINE,
            facts=LINUX,
        )
        async with aiohttp.ClientSession() as http:
            await agent.register(http)
            _s, body, _ = await w.ada.post(
                "/api/v1/leases", {"kind": "workspace", "pools": [pool["id"]]}
            )
            held = body["lease"]["id"]
            await agent.cycle(http, wait=0)
            _s, body, _ = await w.ada.post(f"/api/v1/leases/{held}/release", {})
            assert body["lease"]["state"] == "held", body
            w.pass_time(6 * 60)
            await agent.cycle(http, wait=0)
        w.leases.sweep()
        _s, body, _ = await w.ada.post(
            "/api/v1/leases", {"kind": "workspace", "pools": [pool["id"]]}
        )
        w.pass_time(3600)
        w.leases.sweep()
        counters = {(n, label): v for n, _p, label, v in w.ctx.store.counters()}
        assert counters[("pcs_holds_expired_total", "")] == 1
        assert counters[("pcs_runners_lost_total", "")] == 1
        assert counters[("pcs_lease_failures_total", "runner_lost")] == 1


def test_the_alerting_pack_names_only_series_the_export_writes() -> None:
    from kiro_crew.kirocrew_server.pools.metrics import _HELP

    root = Path(__file__).resolve().parent.parent / "deploy" / "kirocrew-server" / "monitoring"
    text = "".join(
        (root / name).read_text(encoding="utf-8")
        for name in ("prometheus-rules.yaml", "grafana-dashboard.json", "cloudwatch-agent.json")
    )
    named = {re.sub(r"_(bucket|sum|count)$", "", m) for m in re.findall(r"pcs_[a-z_]+", text)}
    named -= {"pcs_metrics_token", "pcs_metrics_"}
    assert named and named <= set(_HELP), sorted(named - set(_HELP))
