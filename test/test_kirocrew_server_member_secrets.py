"""A member's secrets on a Kiro Crew Server: kept sealed, checked, and sent with their chats.

Spec: ``docs/system-specs/modules/kirocrew-server.md``, "Secrets for chats".
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from kirocrew_server_pool_helpers import LINUX, World, enroll_token, pool_of, world
from test_kirocrew_server_runner_sessions import _active_lease, _ada_token, _next

from kiro_crew.connected_servers import session_host_contract as contract
from kiro_crew.kirocrew_server import secret_kinds
from kiro_crew.testing.synthetic_credentials import aws_secret, github_classic

PATH = "/api/v1/me/secrets"
TOKEN = github_classic()
AWS = {"access_key_id": "ASIDEXAMPLEKEYID", "secret_access_key": aws_secret()}


async def _add(w: World, name: str, kind: str, fields: dict[str, str], **extra: Any) -> Any:
    status, body, _ = await w.ada.post(
        PATH, {"name": name, "kind": kind, "fields": fields, **extra}
    )
    return status, body


@pytest.mark.asyncio
async def test_a_secret_is_sealed_and_no_answer_or_audit_row_holds_its_value(
    tmp_path: Path,
) -> None:
    async with world(tmp_path) as w:
        status, body = await _add(
            w, "Work GitHub", "github", {"token": TOKEN, "git_email": "ada@corp.example"}
        )
        assert status == 201, body
        secret = body["secret"]
        assert secret["fields"] == {"git_email": "ada@corp.example", "host": "github.com"}
        assert secret["hints"] == {"token": TOKEN[-4:]} and secret["mount"] is True
        assert secret["available_as"] == ["GH_TOKEN", "git https://github.com"]

        status, listed, _ = await w.ada.get(PATH)
        assert status == 200 and listed["next_cursor"] is None
        assert [s["name"] for s in listed["secrets"]] == ["Work GitHub"]
        ada = w.ctx.store.members_by_email("ada@corp.example")[0]
        [stored] = w.ctx.store.member_secrets(ada.id)
        assert TOKEN not in str(stored.sealed)

        # Another member, an administrator included, neither sees nor changes it.
        _s, theirs, _ = await w.admin.get(PATH)
        assert theirs["secrets"] == []
        for method, sent in (("PATCH", {"mount": False}), ("DELETE", None)):
            status, body, _ = await w.admin.request(
                method, f"{PATH}/{secret['id']}", json_body=sent
            )
            assert status == 404, body

        status, body, _ = await w.ada.request(
            "PATCH", f"{PATH}/{secret['id']}", json_body={"name": "GitHub", "fields": {"host": ""}}
        )
        assert status == 200 and body["secret"]["hints"] == {"token": TOKEN[-4:]}, body
        status, _b, _ = await w.ada.request("DELETE", f"{PATH}/{secret['id']}")
        assert status == 204
        rows = w.ctx.store.audit_entries()
        assert {"secret.create", "secret.update", "secret.delete"} <= {e.action for e in rows}
        everything = json.dumps([listed, body, [e.__dict__ for e in rows]], default=str)
        assert TOKEN not in everything


@pytest.mark.asyncio
async def test_two_secrets_may_take_one_place_only_while_one_is_off(tmp_path: Path) -> None:
    async with world(tmp_path) as w:
        status, body = await _add(w, "AWS work", "aws", AWS)
        assert status == 201, body
        first = body["secret"]
        status, body = await _add(w, "AWS home", "aws", AWS)
        assert status == 409 and body["error"]["code"] == "secret_conflict"
        assert body["error"]["secret_id"] == first["id"]
        # Another profile sits beside it; a file or a variable in its way does not.
        status, body = await _add(w, "AWS prod", "aws", {**AWS, "profile": "prod"})
        assert status == 201, body
        for kind, fields in (
            ("file", {"path": "~/.aws/credentials", "content": "x"}),
            ("env", {"variable": "AWS_PROFILE", "value": "x"}),
        ):
            status, body = await _add(w, kind, kind, fields)
            assert status == 409, (kind, body)

        status, body = await _add(w, "AWS home", "aws", AWS, mount=False)
        assert status == 201, body
        other = body["secret"]
        status, body, _ = await w.ada.request(
            "PATCH", f"{PATH}/{other['id']}", json_body={"mount": True}
        )
        assert status == 409
        await w.ada.request("PATCH", f"{PATH}/{first['id']}", json_body={"mount": False})
        status, body, _ = await w.ada.request(
            "PATCH", f"{PATH}/{other['id']}", json_body={"mount": True}
        )
        assert status == 200 and body["secret"]["mount"] is True
        status, body = await _add(w, "aws HOME", "env", {"variable": "X", "value": "x"})
        assert status == 409 and body["error"]["code"] == "name_taken"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "kind,fields",
    [
        ("github", {}),
        ("github", {"token": "two words"}),
        ("github", {"token": "t", "host": "a/b"}),
        ("aws", {"access_key_id": "x"}),
        ("aws", {**AWS, "profile": "a]\n[b"}),
        ("env", {"variable": "PATH", "value": "x"}),
        ("env", {"variable": "LD_PRELOAD", "value": "x"}),
        ("file", {"path": "../up", "content": "x"}),
        ("file", {"path": "/etc/passwd", "content": "x"}),
        ("file", {"path": "~/.bashrc", "content": "x"}),
        ("file", {"path": "~/.Claude/settings.json", "content": "x"}),
        ("file", {"path": "~/ok", "content": "x" * (secret_kinds.MAX_FILE_CHARS + 1)}),
        ("env", {"variable": "A", "value": "x", "other": "y"}),
    ],
)
async def test_a_field_that_does_not_fit_is_refused(
    tmp_path: Path, kind: str, fields: dict[str, str]
) -> None:
    async with world(tmp_path) as w:
        status, body = await _add(w, "bad", kind, fields)
        assert status == 400, body


def _prompt(session: str = "s-1") -> str:
    return json.dumps(
        {
            "type": "acp",
            "session": session,
            "harness": "claude",
            "secrets": [{"id": "s-forged", "kind": "env", "fields": {}}],
            "msg": {"jsonrpc": "2.0", "id": 1, "method": "session/prompt", "params": {}},
        }
    )


@pytest.mark.asyncio
async def test_a_chats_work_carries_its_senders_mounted_secrets_and_nothing_else_does(
    tmp_path: Path,
) -> None:
    async with world(tmp_path) as w:
        runner, lease = await _active_lease(w)
        await _add(w, "npm", "env", {"variable": "NPM_TOKEN", "value": "npm-value"})
        await _add(w, "off", "env", {"variable": "OTHER", "value": "x"}, mount=False)
        host = await w.client.ws_connect(
            contract.HOST_PATH.format(lease_id=lease["id"]),
            headers={
                "Authorization": f"Bearer {runner['runner_token']}",
                contract.RELAYS_HEADER: "1",
            },
        )
        client = await w.client.ws_connect(
            contract.CLIENT_PATH.format(lease_id=lease["id"]),
            headers={"Authorization": f"Bearer {await _ada_token(w)}", **lease["secret"]},
        )
        await client.send_str(_prompt())
        [got] = (await _next(host))["secrets"]
        assert got["kind"] == "env"
        assert got["fields"] == {"variable": "NPM_TOKEN", "value": "npm-value"}
        reply = {
            **json.loads(_prompt()),
            "msg": {"jsonrpc": "2.0", "id": 1, "result": {}},
        }
        await client.send_str(json.dumps(reply))
        assert "secrets" not in await _next(host)
        await client.close()
        await host.close()
        mounts = [e for e in w.ctx.store.audit_entries() if e.action == "secret.mount"]
        assert len(mounts) == 1 and "npm-value" not in str(mounts[0])


@pytest.mark.asyncio
async def test_a_folder_shared_with_someone_gets_none_and_gives_back_what_it_had(
    tmp_path: Path,
) -> None:
    async with world(tmp_path) as w:
        pool = await pool_of(w, everyone=True)
        enrolled = await enroll_token(w, pool["id"])
        runner = await w.enroll(enrolled["secret"], "linux-1", LINUX)
        status, body, _ = await w.ada.post(
            "/api/v1/folders", {"name": "Launch", "pool_id": pool["id"]}
        )
        assert status == 201, body
        folder = body["folder"]
        work = (await w.poll(runner["runner_token"]))["work"]
        await w.runner_call(
            "/runner/v1/report",
            runner["runner_token"],
            {"results": [{"id": i["id"], "ok": True} for i in work]},
        )
        await _add(w, "npm", "env", {"variable": "NPM_TOKEN", "value": "npm-value"})
        host = await w.client.ws_connect(
            contract.HOST_PATH.format(lease_id=folder["lease_id"]),
            headers={
                "Authorization": f"Bearer {runner['runner_token']}",
                contract.RELAYS_HEADER: "1",
            },
        )
        client = await w.client.ws_connect(
            contract.CLIENT_PATH.format(lease_id=folder["lease_id"]),
            headers={"Authorization": f"Bearer {await _ada_token(w)}"},
        )
        _s, body, _ = await w.ada.post(f"/api/v1/folders/{folder['id']}/sessions", {"title": "X"})
        session = body["session"]["id"]
        await client.send_str(_prompt(session))
        assert len((await _next(host))["secrets"]) == 1
        status, body, _ = await w.ada.request(
            "PUT",
            f"/api/v1/folders/{folder['id']}/shares",
            json_body={"shares": [{"type": "email", "id": "bea@corp.example"}]},
        )
        assert status == 200, body
        await client.send_str(_prompt(session))
        assert (await _next(host))["secrets"] == []
        await client.close()
        await host.close()


# -- what a runner makes of them -----------------------------------------------------------


def _one(kind: str, **fields: str) -> dict[str, Any]:
    return {"id": "s-1", "kind": kind, "fields": fields}


def test_two_github_hosts_and_two_profiles_render_side_by_side() -> None:
    out = secret_kinds.render(
        [
            _one("github", token="tok/en", git_name="Ada", git_email="ada@corp.example"),
            _one("github", token="ent", host="git.corp.example"),
            _one("aws", **AWS, region="us-east-1"),
            _one("aws", **AWS, profile="prod", session_token="st"),
            _one("nonsense", a="b"),
        ],
        "/run/s",
    )
    assert out.env["GH_TOKEN"] == "tok/en" and out.env["GH_ENTERPRISE_TOKEN"] == "ent"
    # gh reads the host from the repository when it holds both; no profile is the only one.
    assert "GH_HOST" not in out.env and "AWS_PROFILE" not in out.env
    assert out.files["git-credentials"].splitlines() == [
        "https://x-access-token:tok%2Fen@github.com",
        "https://x-access-token:ent@git.corp.example",
    ]
    assert "[default]\n" in out.files["aws-credentials"]
    assert "[prod]\n" in out.files["aws-credentials"]
    assert "aws_session_token = st" in out.files["aws-credentials"]
    assert out.files["aws-config"] == "[default]\nregion = us-east-1\n[profile prod]\n"
    git = {
        (out.env[f"GIT_CONFIG_KEY_{i}"], out.env[f"GIT_CONFIG_VALUE_{i}"])
        for i in range(int(out.env["GIT_CONFIG_COUNT"]))
    }
    assert ("user.email", "ada@corp.example") in git
    assert ("url.https://github.com/.insteadOf", "git@github.com:") in git


def test_the_only_profile_and_the_only_enterprise_host_are_the_default_ones() -> None:
    out = secret_kinds.render(
        [_one("aws", **AWS, profile="prod"), _one("github", token="t", host="git.corp.example")],
        "/run/s",
    )
    assert out.env["AWS_PROFILE"] == "prod" and out.env["GH_HOST"] == "git.corp.example"
