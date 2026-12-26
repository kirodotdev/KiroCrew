"""Settings → Messaging Channels → Slack → Share Slack access: the routes behind it.

Turning it on needs the page's explicit confirm; an add is refused unless Slack
confirms the id now; writes come only from this machine's own browser and never
from an app token or an internal caller; each write is audited with the id only.
"""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
from typing import Any

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from kiro_crew.config import loader
from kiro_crew.config.paths import config_dir
from kiro_crew.dashboard import slack_shared_access as mod
from kiro_crew.dashboard.handlers import _shared
from kiro_crew.slack import people, permission_store, shared_access

OWNER = "UOWNER0001"
FRIEND = "UFRIEND001"
TEAM = "T0000TEAM1"
#: What the page reads for a listed person the owner has set nothing for.
GUEST = {"role": "guest", "stored_name": "", "lines": [], "lines_ok": True}


class _Web:
    def __init__(self) -> None:
        self.users: dict[str, dict[str, Any]] = {
            FRIEND: {"team_id": TEAM, "profile": {"real_name": "Friend Person"}},
            "UBOT000001": {"team_id": TEAM, "is_bot": True},
        }

    async def auth_test(self) -> dict[str, Any]:
        return {"team_id": TEAM}

    async def users_info(self, user: str) -> dict[str, Any]:
        if user not in self.users:
            raise RuntimeError("user_not_found")
        return {"user": self.users[user]}

    #: email -> member id; ``email_error`` makes every lookup fail with that Slack error.
    emails: dict[str, str] = {"friend@example.com": FRIEND, "owner@example.com": OWNER}
    email_error = ""

    async def users_lookupByEmail(self, email: str) -> dict[str, Any]:
        if self.email_error or email not in self.emails:
            raise _SlackError(self.email_error or "users_not_found")
        return {"user": {"id": self.emails[email]}}


class _SlackError(Exception):
    """A Slack API error as slack_sdk raises it: the code is on ``.response``."""

    def __init__(self, error: str) -> None:
        super().__init__(error)
        self.response = {"error": error}


class _Sel:
    def __init__(self) -> None:
        self.rows: list[dict[str, Any]] = []

    def log_api_access(self, **kw: Any) -> None:
        self.rows.append(kw)


@pytest.fixture()
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    envf = tmp_path / ".env"
    envf.write_text("", encoding="utf-8")
    cfg = tmp_path / "config.json"
    monkeypatch.setattr(loader, "env_path", lambda: envf)
    monkeypatch.setattr(loader, "config_path", lambda: cfg)
    sel = _Sel()
    monkeypatch.setattr(mod, "sel", lambda: sel)
    web_client = _Web()
    monkeypatch.setattr(mod, "_web_client", lambda token, proxy=None: web_client)

    async def _identity() -> tuple[str, str]:
        return "xoxb-test", OWNER

    monkeypatch.setattr(mod, "_slack_identity", _identity)
    local = {"value": True}
    monkeypatch.setattr(mod, "is_direct_local_request", lambda req: local["value"])
    owner = {"value": True}

    async def _owner_refusal(request: Any, operation: str) -> web.Response | None:
        return None if owner["value"] else web.json_response({"code": "owner_only"}, status=403)

    monkeypatch.setattr(_shared, "require_owner_dashboard_request", _owner_refusal)
    shared_access.reset()
    yield {"cfg": cfg, "sel": sel, "local": local, "owner": owner, "web": web_client}
    shared_access.reset()


def _call(
    env: dict[str, Any],
    method: str,
    path: str,
    body: dict | None = None,
    *,
    request_marks: dict[str, Any] | None = None,
) -> tuple[int, dict]:
    @web.middleware
    async def _marks(request: web.Request, handler: Any) -> web.StreamResponse:
        for key, value in (request_marks or {}).items():
            request[key] = value
        return await handler(request)

    async def _run() -> tuple[int, dict]:
        app = web.Application(middlewares=[_marks])
        mod.register(app)
        async with TestClient(TestServer(app)) as client:
            resp = await client.request(method, path, json=body)
            return resp.status, await resp.json()

    return asyncio.run(_run())


def _stored(env: dict[str, Any]) -> dict:
    if not env["cfg"].exists():
        return {}
    return (
        json.loads(env["cfg"].read_text(encoding="utf-8")).get("slack", {}).get("shared_access", {})
    )


def test_it_reads_off_and_empty(env: dict) -> None:
    status, body = _call(env, "GET", "/api/slack/shared-access")
    assert status == 200
    assert body == {
        "enabled": False,
        "verify_with_slack": False,
        "users": [],
        "read_only": False,
        "everyone": {"lines": [], "ok": True},
        "limits": {
            "name": 80,
            "person_lines": 5,
            "person_chars": 500,
            "everyone_lines": 5,
            "everyone_chars": 400,
        },
    }


def test_turning_it_on_needs_the_confirm(env: dict) -> None:
    status, body = _call(env, "PUT", "/api/slack/shared-access", {"enabled": True})
    assert status == 400 and body["code"] == "confirm_required"
    assert _stored(env) == {}
    status, _ = _call(env, "PUT", "/api/slack/shared-access", {"enabled": True, "confirm": True})
    assert status == 200 and _stored(env)["enabled"] is True
    # Turning it off needs no confirm.
    status, _ = _call(env, "PUT", "/api/slack/shared-access", {"enabled": False})
    assert status == 200 and _stored(env)["enabled"] is False


@pytest.mark.parametrize(
    "marks", [{"internal_auth": True}, {"app": "some-app"}], ids=["internal", "app"]
)
def test_an_app_or_an_internal_caller_changes_nothing(env: dict, marks: dict) -> None:
    for method, path, body in (
        ("PUT", "/api/slack/shared-access", {"enabled": True, "confirm": True}),
        ("POST", "/api/slack/shared-access/users", {"user_id": FRIEND}),
        ("DELETE", f"/api/slack/shared-access/users/{FRIEND}", None),
        ("PUT", f"/api/slack/shared-access/users/{FRIEND}", {"role": "member", "confirm": True}),
    ):
        status, _ = _call(env, method, path, body, request_marks=marks)
        assert status == 403
    assert _stored(env) == {}


def test_a_remote_session_reads_but_cannot_write(env: dict) -> None:
    env["local"]["value"] = False
    status, body = _call(env, "GET", "/api/slack/shared-access")
    assert status == 200 and body["read_only"] is True
    status, _ = _call(env, "POST", "/api/slack/shared-access/users", {"user_id": FRIEND})
    assert status == 403 and _stored(env) == {}


def _verify_with_slack(env: dict) -> None:
    """Turn ``slack.shared_access.verify_with_slack`` on in config.json."""
    section = {"shared_access": {"verify_with_slack": True}}
    env["cfg"].write_text(json.dumps({"slack": section}), encoding="utf-8")


def test_with_verify_an_add_is_kept_only_once_slack_confirms_it(env: dict) -> None:
    _verify_with_slack(env)
    status, body = _call(env, "POST", "/api/slack/shared-access/users", {"user_id": FRIEND})
    assert status == 200 and body["user"]["name"] == "Friend Person"
    assert _stored(env)["user_ids"] == [FRIEND]
    for user_id, code in (
        ("UBOT000001", shared_access.REASON_BOT),
        (OWNER, shared_access.REASON_OWNER),
        ("UNOBODY001", shared_access.REASON_UNVERIFIABLE),
        ("B123", shared_access.REASON_MALFORMED),
    ):
        status, body = _call(env, "POST", "/api/slack/shared-access/users", {"user_id": user_id})
        assert status == 400 and body["code"] == code, user_id
    assert _stored(env)["user_ids"] == [FRIEND]
    status, body = _call(env, "GET", "/api/slack/shared-access")
    assert body["users"] == [
        {"user_id": FRIEND, "name": "Friend Person", "confirmed": True, "reason": "ok", **GUEST}
    ]


def test_a_removal_is_stored_and_audited_by_id(env: dict) -> None:
    _call(env, "POST", "/api/slack/shared-access/users", {"user_id": FRIEND})
    status, _ = _call(env, "DELETE", f"/api/slack/shared-access/users/{FRIEND}")
    assert status == 200 and _stored(env)["user_ids"] == []
    ops = [(r["operation"], r["outcome"], r.get("resources", "")) for r in env["sel"].rows]
    assert ("slack.shared_access.add", "ok", FRIEND) in ops
    assert ("slack.shared_access.remove", "ok", FRIEND) in ops


def test_every_route_is_the_dashboard_owners(env: dict) -> None:
    env["owner"]["value"] = False
    for method, path, body in (
        ("GET", "/api/slack/shared-access", None),
        ("PUT", "/api/slack/shared-access", {"enabled": True, "confirm": True}),
        ("POST", "/api/slack/shared-access/users", {"user_id": FRIEND}),
        ("DELETE", f"/api/slack/shared-access/users/{FRIEND}", None),
        ("PUT", f"/api/slack/shared-access/users/{FRIEND}", {"role": "member", "confirm": True}),
    ):
        status, body_ = _call(env, method, path, body)
        assert status == 403 and body_["code"] == "owner_only", (method, path)
    assert _stored(env) == {}


def test_a_write_the_gateway_did_not_apply_is_not_reported_as_done(
    env: dict, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(mod, "_live_matches", lambda stored: False)
    status, body = _call(env, "PUT", "/api/slack/shared-access", {"enabled": False})
    assert status == 409 and body["code"] == "not_applied"


@pytest.mark.parametrize(
    "observed, named",
    [
        ({"slack"}, ["slack"]),
        ({"slack", "*", "*config.json"}, ["slack"]),
        # A whole-file marker the Slack watcher never consults (a repaired tear), and
        # another section it never waits on, name nothing.
        ({"*", "*config.json"}, []),
        ({"publish"}, []),
        (set(), []),
    ],
)
def test_an_unapplied_write_names_what_kiro_crew_could_not_read_and_nothing_else(
    env: dict, monkeypatch: pytest.MonkeyPatch, observed: set, named: list
) -> None:
    from kiro_crew.config import resolution

    token = "xoxb-" + "1" * 12 + "-" + "2" * 12 + "-SECRETVALUE"
    loader.config_path().write_text(
        json.dumps({"slack": {"bot_token": token, "owner_id": OWNER}}), encoding="utf-8"
    )
    monkeypatch.setattr(resolution, "_OBSERVED_DEGRADED_SECTIONS", set(observed))
    monkeypatch.setattr(mod, "_live_matches", lambda stored: False)
    status, body = _call(env, "PUT", "/api/slack/shared-access", {"enabled": False})
    assert status == 409 and body["code"] == "not_applied"
    # Paths only: a section or file name, never a value from the file.
    assert body["unread"] == named
    assert token not in json.dumps(body) and OWNER not in json.dumps(body)


def test_a_removed_id_is_checked_with_slack_again_when_re_listed(env: dict) -> None:
    shared_access.install(env["web"])  # the page checks with the gateway's own bot
    _call(env, "POST", "/api/slack/shared-access/users", {"user_id": FRIEND})
    assert shared_access._verdicts.get(FRIEND) is not None
    _call(env, "DELETE", f"/api/slack/shared-access/users/{FRIEND}")
    assert shared_access._verdicts.get(FRIEND) is None


def test_the_page_shows_the_live_grant_after_an_unapplied_removal(
    env: dict, monkeypatch: pytest.MonkeyPatch
) -> None:
    from types import SimpleNamespace

    _call(env, "POST", "/api/slack/shared-access/users", {"user_id": FRIEND})
    live = SimpleNamespace(enabled=True, user_ids=[FRIEND], verify_with_slack=False)
    monkeypatch.setattr(mod, "_live_shared", lambda: live)
    status, _ = _call(env, "DELETE", f"/api/slack/shared-access/users/{FRIEND}")
    assert status == 409 and _stored(env)["user_ids"] == []  # saved, not applied
    status, body = _call(env, "GET", "/api/slack/shared-access")
    assert status == 200 and body["enabled"] is True
    assert [u["user_id"] for u in body["users"]] == [FRIEND]  # still has access


def test_a_check_with_other_credentials_never_admits_anyone(env: dict) -> None:
    # A bot token saved but not yet live names another workspace: the page shows its
    # answer, but the gateway's gate keeps nothing from it.
    shared_access.install(_Web())  # the live bot, a different client
    status, body = _call(env, "POST", "/api/slack/shared-access/users", {"user_id": FRIEND})
    assert status == 200 and body["user"]["confirmed"] is True
    assert shared_access._verdicts.get(FRIEND) is None


def test_without_verify_an_add_is_kept_on_the_list_alone(env: dict) -> None:
    asked: list[str] = []

    async def _never(user: str) -> dict[str, Any]:
        asked.append(user)
        raise AssertionError("users.info must not be called")

    env["web"].users_info = _never
    for user_id in (FRIEND, "UBOT000001", "UNOBODY001"):
        status, body = _call(env, "POST", "/api/slack/shared-access/users", {"user_id": user_id})
        assert status == 200 and body["user"]["reason"] == shared_access.REASON_LISTED, user_id
    for user_id, code in (
        (OWNER, shared_access.REASON_OWNER),
        ("B123", shared_access.REASON_MALFORMED),
    ):
        status, body = _call(env, "POST", "/api/slack/shared-access/users", {"user_id": user_id})
        assert status == 400 and body["code"] == code, user_id
    assert asked == []
    status, body = _call(env, "GET", "/api/slack/shared-access")
    assert body["verify_with_slack"] is False
    assert body["users"][0] == {
        "user_id": FRIEND,
        "name": "",
        "confirmed": True,
        "reason": shared_access.REASON_LISTED,
        **GUEST,
    }


def test_turning_it_on_stores_the_default_so_a_load_does_not_migrate_it(env: dict) -> None:
    status, _ = _call(env, "PUT", "/api/slack/shared-access", {"enabled": True, "confirm": True})
    assert status == 200
    assert _stored(env)["verify_with_slack"] is False


def test_a_write_keeps_verify_with_slack_as_the_owner_set_it(env: dict) -> None:
    _verify_with_slack(env)
    status, _ = _call(env, "DELETE", f"/api/slack/shared-access/users/{FRIEND}")
    assert status == 200
    assert _stored(env)["verify_with_slack"] is True


def _set_owner(monkeypatch: pytest.MonkeyPatch, owner_id: str) -> None:
    async def _identity() -> tuple[str, str]:
        return "xoxb-test", owner_id

    monkeypatch.setattr(mod, "_slack_identity", _identity)


def test_an_add_by_email_keeps_and_audits_the_member_id_never_the_email(env: dict) -> None:
    _verify_with_slack(env)
    status, body = _call(
        env, "POST", "/api/slack/shared-access/users", {"email": " friend@example.com "}
    )
    assert status == 200 and body["user"]["user_id"] == FRIEND
    assert body["user"]["name"] == "Friend Person"
    assert _stored(env)["user_ids"] == [FRIEND]
    assert ("slack.shared_access.add", "ok", FRIEND) in [
        (r["operation"], r["outcome"], r.get("resources", "")) for r in env["sel"].rows
    ]
    assert "friend@example.com" not in json.dumps(env["sel"].rows)


@pytest.mark.parametrize(
    ("body", "email_error", "code"),
    [
        ({"email": "nobody@example.com"}, "", shared_access.REASON_EMAIL_NOT_FOUND),
        ({"email": "friend@example.com"}, "missing_scope", shared_access.REASON_EMAIL_UNAVAILABLE),
        ({"email": "friend@example.com"}, "ratelimited", shared_access.REASON_UNVERIFIABLE),
        ({"email": "owner@example.com"}, "", shared_access.REASON_OWNER),
        ({"email": "not-an-email"}, "", shared_access.REASON_MALFORMED),
        ({"email": "friend@example.com", "user_id": FRIEND}, "", shared_access.REASON_MALFORMED),
        ({}, "", shared_access.REASON_MALFORMED),
    ],
    ids=["not-found", "no-scope", "slack-error", "owner", "malformed", "both", "neither"],
)
def test_an_add_by_email_is_refused_with_a_reason_and_stores_nothing(
    env: dict, body: dict, email_error: str, code: str
) -> None:
    env["web"].email_error = email_error
    status, answer = _call(env, "POST", "/api/slack/shared-access/users", body)
    assert status == 400 and answer["code"] == code
    assert _stored(env) == {}
    assert "example.com" not in json.dumps(env["sel"].rows)


@pytest.mark.parametrize("body", [{"user_id": FRIEND}, {"email": "friend@example.com"}])
def test_no_one_is_added_while_no_owner_id_is_saved(
    env: dict, monkeypatch: pytest.MonkeyPatch, body: dict
) -> None:
    # Without an owner id the owner's own id would pass as somebody else's.
    _set_owner(monkeypatch, "")
    status, answer = _call(env, "POST", "/api/slack/shared-access/users", body)
    assert status == 400 and answer["code"] == shared_access.REASON_OWNER_UNSET
    assert _stored(env) == {}


def test_an_id_confirmed_before_it_became_the_owners_is_shown_as_the_owner(
    env: dict, monkeypatch: pytest.MonkeyPatch
) -> None:
    _verify_with_slack(env)
    # Confirmed and cached for the live bot while another owner id was saved; then
    # this id is saved as the owner. The page must not count it as someone shared
    # with (the confirm leaves out rows with reason "owner"), cache or not.
    shared_access.install(env["web"])
    _call(env, "POST", "/api/slack/shared-access/users", {"user_id": FRIEND})
    assert shared_access._verdicts[FRIEND].ok
    _set_owner(monkeypatch, FRIEND)
    status, body = _call(env, "GET", "/api/slack/shared-access")
    assert status == 200
    assert body["users"] == [
        {"user_id": FRIEND, "name": "Friend Person", "confirmed": False, "reason": "owner"}
    ]


def test_without_verify_an_add_by_email_is_kept_on_the_list_alone(env: dict) -> None:
    status, body = _call(
        env, "POST", "/api/slack/shared-access/users", {"email": "friend@example.com"}
    )
    assert status == 200 and body["user"]["user_id"] == FRIEND
    assert body["user"]["reason"] == shared_access.REASON_LISTED
    assert _stored(env)["user_ids"] == [FRIEND]


def test_a_held_config_answers_a_retryable_refusal_and_changes_nothing(
    env: dict, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Another program holds config.json past the replace retry (a Windows sharing lock)."""
    from kiro_crew import atomic_write

    other = "UOTHER0001"
    baseline = {"enabled": True, "user_ids": [FRIEND], "verify_with_slack": False}
    env["cfg"].write_text(json.dumps({"slack": {"shared_access": baseline}}), encoding="utf-8")
    real_replace = os.replace
    held = {"value": True}

    def _replace(src: Any, dst: Any) -> None:
        if held["value"] and Path(dst) == env["cfg"]:
            raise PermissionError(5, "Access is denied", str(dst))
        real_replace(src, dst)

    monkeypatch.setattr(atomic_write.os, "replace", _replace)
    writes = (
        ("slack.shared_access.switch", "PUT", "/api/slack/shared-access", {"enabled": False}),
        ("slack.shared_access.add", "POST", "/api/slack/shared-access/users", {"user_id": other}),
        ("slack.shared_access.remove", "DELETE", f"/api/slack/shared-access/users/{FRIEND}", None),
    )
    for op, method, path, body in writes:
        status, answer = _call(env, method, path, body)
        assert status == 503 and answer["code"] == "config_busy", op
        assert _stored(env) == baseline, op
        assert env["sel"].rows[-1]["operation"] == op
        assert env["sel"].rows[-1]["outcome"] == "denied"
    assert not list(env["cfg"].parent.glob("*.tmp"))

    # The holder lets go: the same requests now land.
    held["value"] = False
    for op, method, path, body in writes:
        status, _ = _call(env, method, path, body)
        assert status == 200, op
    assert _stored(env) == {"enabled": False, "user_ids": [other], "verify_with_slack": False}


# --- a role, a name and the lines of each listed person ---------------------

OTHER = "UOTHER0002"
PERSON = f"/api/slack/shared-access/users/{FRIEND}"
FRIEND_KEY, OTHER_KEY = f"slack:{FRIEND}", f"slack:{OTHER}"


def _record(relpath: str) -> Path:
    return config_dir() / relpath


def _write_record(relpath: str, content: object) -> None:
    path = _record(relpath)
    path.parent.mkdir(parents=True, exist_ok=True)
    text = content if isinstance(content, str) else json.dumps({"version": 1, **content})
    path.write_text(text, encoding="utf-8")


def _people(env: dict) -> dict:
    path = _record(people.PEOPLE_RELPATH)
    return json.loads(path.read_text(encoding="utf-8"))["people"] if path.exists() else {}


def _lines(env: dict) -> dict:
    path = _record(permission_store.PERMISSIONS_RELPATH)
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


def _list(env: dict, *user_ids: str) -> None:
    for user_id in user_ids:
        status, _ = _call(env, "POST", "/api/slack/shared-access/users", {"user_id": user_id})
        assert status == 200, user_id


def _users(env: dict) -> dict[str, dict]:
    status, body = _call(env, "GET", "/api/slack/shared-access")
    assert status == 200
    return {user["user_id"]: user for user in body["users"]}


def test_a_newly_listed_person_is_a_nameless_guest(env: dict) -> None:
    _list(env, FRIEND)
    assert _people(env) == {FRIEND_KEY: {"name": "", "role": "guest"}}
    assert _users(env)[FRIEND]["role"] == "guest"


def test_a_role_is_stored_only_with_the_confirm_and_audited_by_id(env: dict) -> None:
    _list(env, FRIEND)
    status, body = _call(env, "PUT", PERSON, {"role": "member"})
    assert status == 400 and body["code"] == "confirm_required"
    assert _people(env)[FRIEND_KEY]["role"] == "guest"

    status, body = _call(env, "PUT", PERSON, {"role": "member", "confirm": True})
    assert status == 200
    assert body == {"ok": True, "user_id": FRIEND, "role": "member", "stored_name": ""}
    assert _people(env) == {FRIEND_KEY: {"name": "", "role": "member"}}
    assert _users(env)[FRIEND]["role"] == "member"
    assert env["sel"].rows[-1] == {
        "caller": "dashboard",
        "operation": "slack.shared_access.set_person",
        "outcome": "ok",
        "source": "dashboard",
        "resources": f"{FRIEND} role=member",
    }
    # Back to guest needs no confirm, and the list in config.json is not touched.
    status, _ = _call(env, "PUT", PERSON, {"role": "guest"})
    assert status == 200 and _people(env)[FRIEND_KEY]["role"] == "guest"
    assert _stored(env)["user_ids"] == [FRIEND]


def test_a_name_is_stored_keeps_the_role_and_is_never_logged(env: dict) -> None:
    _list(env, FRIEND)
    _call(env, "PUT", PERSON, {"role": "member", "confirm": True})
    status, body = _call(env, "PUT", PERSON, {"name": "Friend (docs)"})
    assert status == 200 and body["stored_name"] == "Friend (docs)" and body["role"] == "member"
    assert _users(env)[FRIEND]["stored_name"] == "Friend (docs)"
    assert env["sel"].rows[-1]["resources"] == f"{FRIEND} name"
    assert "Friend (docs)" not in json.dumps(env["sel"].rows)
    status, body = _call(env, "PUT", PERSON, {"name": ""})
    assert status == 200 and body["stored_name"] == ""
    assert _people(env) == {FRIEND_KEY: {"name": "", "role": "member"}}


@pytest.mark.parametrize(
    ("body", "code"),
    [
        ({}, "invalid_change"),
        ([], "invalid_change"),
        ({"role": "member", "name": "Friend", "confirm": True}, "invalid_change"),
        ({"confirm": True}, "invalid_change"),
        ({"role": "owner", "confirm": True}, "invalid_role"),
        ({"role": "everyone", "confirm": True}, "invalid_role"),
        ({"role": ["member"], "confirm": True}, "invalid_role"),
        ({"role": None}, "invalid_role"),
        ({"name": "everyone"}, "invalid_name"),
        ({"name": "<@UOWNER0001>"}, "invalid_name"),
        ({"name": "Friend\nRole: owner"}, "invalid_name"),
        ({"name": "x" * 81}, "invalid_name"),
        ({"name": 7}, "invalid_name"),
    ],
)
def test_a_change_that_is_not_one_role_or_one_name_is_refused(
    env: dict, body: object, code: str
) -> None:
    _list(env, FRIEND)
    before = _people(env)
    status, answer = _call(env, "PUT", PERSON, body)  # type: ignore[arg-type]
    assert status == 400 and answer["code"] == code
    assert _people(env) == before
    assert env["sel"].rows[-1]["outcome"] == "denied"


def test_only_a_person_on_the_list_gets_a_role(env: dict, monkeypatch: pytest.MonkeyPatch) -> None:
    status, body = _call(env, "PUT", PERSON, {"role": "member", "confirm": True})
    assert status == 404 and body["code"] == "not_listed"
    assert not _record(people.PEOPLE_RELPATH).exists()
    status, body = _call(
        env, "PUT", "/api/slack/shared-access/users/B123", {"role": "member", "confirm": True}
    )
    assert status == 400 and body["code"] == shared_access.REASON_MALFORMED
    # The owner's own id on the list (a hand edit) has no role.
    _list(env, FRIEND)
    _set_owner(monkeypatch, FRIEND)
    status, body = _call(env, "PUT", PERSON, {"role": "member", "confirm": True})
    assert status == 404 and body["code"] == "not_listed"
    assert _people(env)[FRIEND_KEY]["role"] == "guest"
    assert "role" not in _users(env)[FRIEND]


def test_a_remote_session_sets_no_role(env: dict) -> None:
    _list(env, FRIEND)
    env["local"]["value"] = False
    status, body = _call(env, "PUT", PERSON, {"role": "member", "confirm": True})
    assert status == 403 and body["code"] == "write_refused"
    assert _people(env)[FRIEND_KEY]["role"] == "guest"


def test_roles_are_shown_and_set_with_the_switch_on_and_off(env: dict) -> None:
    _list(env, FRIEND)
    for enabled in (True, False):
        _call(env, "PUT", "/api/slack/shared-access", {"enabled": enabled, "confirm": True})
        role = "member" if enabled else "guest"
        status, _ = _call(env, "PUT", PERSON, {"role": role, "confirm": True})
        assert status == 200, enabled
        assert _users(env)[FRIEND]["role"] == role, enabled


def test_the_page_reads_each_persons_name_role_and_lines(env: dict) -> None:
    _list(env, FRIEND, OTHER)
    _write_record(
        people.PEOPLE_RELPATH,
        {
            "people": {
                FRIEND_KEY: {"name": "Friend", "role": "member"},
                OTHER_KEY: {"name": "Other (docs)", "role": "guest"},
                "slack:UGONE00003": {"name": "Gone", "role": "member"},
            }
        },
    )
    _write_record(
        permission_store.PERMISSIONS_RELPATH,
        {
            "everyone": ["may ask questions about the code"],
            "people": {OTHER_KEY: ["may ask for PRs in the docs repo"], "slack:UGONE00003": ["x"]},
        },
    )
    status, body = _call(env, "GET", "/api/slack/shared-access")
    assert status == 200
    stored = {u["user_id"]: {k: u[k] for k in GUEST} for u in body["users"]}
    assert stored == {
        FRIEND: {"role": "member", "stored_name": "Friend", "lines": [], "lines_ok": True},
        OTHER: {
            "role": "guest",
            "stored_name": "Other (docs)",
            "lines": ["may ask for PRs in the docs repo"],
            "lines_ok": True,
        },
    }
    assert body["everyone"] == {"lines": ["may ask questions about the code"], "ok": True}


def test_a_list_over_its_limit_is_marked_and_none_of_it_is_shown(env: dict) -> None:
    _list(env, FRIEND, OTHER)
    over = [f"may do thing {n}" for n in range(6)]
    _write_record(
        permission_store.PERMISSIONS_RELPATH,
        {"everyone": ["may ask questions"], "people": {OTHER_KEY: over}},
    )
    users = _users(env)
    assert (users[OTHER]["lines"], users[OTHER]["lines_ok"]) == ([], False)
    assert (users[FRIEND]["lines"], users[FRIEND]["lines_ok"]) == ([], True)

    _write_record(
        permission_store.PERMISSIONS_RELPATH,
        {"everyone": over, "people": {OTHER_KEY: ["may ask for PRs"]}},
    )
    status, body = _call(env, "GET", "/api/slack/shared-access")
    assert body["everyone"] == {"lines": [], "ok": False}
    assert [u["lines"] for u in body["users"]] == [[], []]


def test_with_both_records_unreadable_the_list_still_reads_adds_and_removes(env: dict) -> None:
    for relpath in (people.PEOPLE_RELPATH, permission_store.PERMISSIONS_RELPATH):
        _write_record(relpath, "{not json")
    _list(env, FRIEND)
    assert _stored(env)["user_ids"] == [FRIEND]
    status, body = _call(env, "GET", "/api/slack/shared-access")
    assert status == 200
    assert body["users"] == [
        {"user_id": FRIEND, "name": "", "confirmed": True, "reason": "listed", **GUEST}
    ]
    assert body["everyone"] == {"lines": [], "ok": False}
    status, body = _call(env, "PUT", PERSON, {"role": "member", "confirm": True})
    assert status == 409 and body["code"] == "record_unreadable"
    status, _ = _call(env, "DELETE", PERSON)
    assert status == 200 and _stored(env)["user_ids"] == []
    for relpath in (people.PEOPLE_RELPATH, permission_store.PERMISSIONS_RELPATH):
        assert _record(relpath).read_text(encoding="utf-8") == "{not json"


def test_listing_someone_again_starts_them_as_a_fresh_guest(env: dict) -> None:
    _write_record(
        people.PEOPLE_RELPATH, {"people": {FRIEND_KEY: {"name": "Friend", "role": "member"}}}
    )
    _write_record(
        permission_store.PERMISSIONS_RELPATH,
        {"everyone": ["may ask questions"], "people": {FRIEND_KEY: ["may deploy"]}},
    )
    _list(env, FRIEND)
    assert _people(env) == {FRIEND_KEY: {"name": "", "role": "guest"}}
    assert _lines(env) == {"version": 1, "everyone": ["may ask questions"], "people": {}}


def test_adding_someone_already_on_the_list_keeps_their_role_and_lines(env: dict) -> None:
    _list(env, FRIEND)
    _call(env, "PUT", PERSON, {"role": "member", "confirm": True})
    _call(env, "PUT", PERSON, {"name": "Friend"})
    _write_record(permission_store.PERMISSIONS_RELPATH, {"people": {FRIEND_KEY: ["may deploy"]}})
    _list(env, FRIEND)
    assert _people(env) == {FRIEND_KEY: {"name": "Friend", "role": "member"}}
    assert _lines(env)["people"] == {FRIEND_KEY: ["may deploy"]}


def test_removing_someone_drops_their_role_name_and_lines(env: dict) -> None:
    _list(env, FRIEND, OTHER)
    _call(env, "PUT", PERSON, {"role": "member", "confirm": True})
    _write_record(
        permission_store.PERMISSIONS_RELPATH,
        {
            "everyone": ["may ask questions"],
            "people": {FRIEND_KEY: ["may deploy"], OTHER_KEY: ["may read"]},
        },
    )
    status, _ = _call(env, "DELETE", PERSON)
    assert status == 200
    assert _people(env) == {OTHER_KEY: {"name": "", "role": "guest"}}
    assert _lines(env) == {
        "version": 1,
        "everyone": ["may ask questions"],
        "people": {OTHER_KEY: ["may read"]},
    }


def test_a_failed_record_cleanup_keeps_access_revoked_and_can_be_retried(
    env: dict, monkeypatch: pytest.MonkeyPatch
) -> None:
    _list(env, FRIEND)
    status, _ = _call(env, "PUT", PERSON, {"role": "member", "confirm": True})
    assert status == 200

    def _refuse(*_args: Any, **_kwargs: Any) -> None:
        raise OSError("record is held")

    with monkeypatch.context() as patched:
        patched.setattr(people, "atomic_write", _refuse)
        status, body = _call(env, "DELETE", PERSON)
        assert status == 503 and body["code"] == "record_write_failed"
        assert _stored(env)["user_ids"] == []
        assert _people(env)[FRIEND_KEY]["role"] == "member"
        assert env["sel"].rows[-1]["outcome"] == "denied"

    status, body = _call(env, "DELETE", PERSON)
    assert status == 200 and body == {"ok": True}
    assert _stored(env)["user_ids"] == []
    assert FRIEND_KEY not in _people(env)
    assert env["sel"].rows[-1]["outcome"] == "ok"


def test_a_removal_the_gateway_did_not_apply_keeps_the_role(
    env: dict, monkeypatch: pytest.MonkeyPatch
) -> None:
    from types import SimpleNamespace

    _list(env, FRIEND)
    _call(env, "PUT", PERSON, {"role": "member", "confirm": True})
    live = SimpleNamespace(enabled=True, user_ids=[FRIEND], verify_with_slack=False)
    monkeypatch.setattr(mod, "_live_shared", lambda: live)
    status, _ = _call(env, "DELETE", PERSON)
    assert status == 409
    # Still on the list Slack uses, so still the member the owner made them.
    assert _people(env) == {FRIEND_KEY: {"name": "", "role": "member"}}
    assert _users(env)[FRIEND]["role"] == "member"


def test_no_one_is_listed_when_their_fresh_entry_cannot_be_written(
    env: dict, monkeypatch: pytest.MonkeyPatch
) -> None:
    def _refuse(*_args: Any, **_kwargs: Any) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(people, "atomic_write", _refuse)
    status, body = _call(env, "POST", "/api/slack/shared-access/users", {"user_id": FRIEND})
    assert status == 503 and body["code"] == "record_write_failed"
    assert _stored(env) == {}


def test_a_role_is_written_to_the_entry_the_look_up_reads(env: dict) -> None:
    _list(env, FRIEND, OTHER)
    link = {"same_as": OTHER_KEY}
    _write_record(
        people.PEOPLE_RELPATH,
        {"people": {OTHER_KEY: {"name": "Other", "role": "guest"}, FRIEND_KEY: link}},
    )
    status, body = _call(env, "PUT", PERSON, {"role": "member", "confirm": True})
    assert status == 200 and (body["role"], body["stored_name"]) == ("member", "Other")
    assert _people(env) == {OTHER_KEY: {"name": "Other", "role": "member"}, FRIEND_KEY: link}
    # A link that does not resolve is not written over.
    _write_record(people.PEOPLE_RELPATH, {"people": {FRIEND_KEY: {"same_as": "slack:UGONE00003"}}})
    status, body = _call(env, "PUT", PERSON, {"role": "member", "confirm": True})
    assert status == 409 and body["code"] == "record_linked"
