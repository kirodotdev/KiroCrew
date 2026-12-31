"""One booted gateway and the callers a contract case can be: owner, app, nobody.

The gateway is the repo's own real-gateway rig (``e2e.test_gateway_boot_matrix._booted``:
``spawn_feature_gateway`` with the packaged fake ACP backend as its engine), so this
module starts no process of its own.
"""

from __future__ import annotations

import base64
import functools
import hashlib
import http.client
import json
import secrets
import threading
import time
import urllib.parse
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from e2e.crew_api_contract_spec import (
    ANONYMOUS,
    APP,
    APP_WITH_BOTS,
    EMBED,
    INVALID,
    JSON,
    NO_BODY,
    OWNER,
    REQUEST_ID,
    Case,
    Operation,
    Reply,
    multipart_body,
)

from kiro_crew.dashboard import crew_api_idempotency as idempotency
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, wait_until

_HOST = "127.0.0.1"
_APP_CLIENT = "crew-api-contract-tests"
_BOT_APP_CLIENT = "crew-api-contract-tests-bots"
_SCOPE = "responses:write conversations:read"
_BOT_SCOPE = "responses:write bots:chat"
REDIRECT = "http://127.0.0.1:1/callback"  # never opened: the code is read off the redirect
_FORM = "application/x-www-form-urlencoded"
#: The fake backend asks for approval of its tool call and waits for the answer.
_GATED_INPUT = "[[GATED]] a tool call that waits for the owner"
#: The fake backend raises an MCP server's form and waits for the answer.
_FORM_INPUT = "[[ELICIT:form]] a form that waits for the owner"
#: The header the embed page sends its credential in (``crew_api_embed``).
_EMBED_HEADER = "X-Crew-Embed-Credential"


@dataclass(frozen=True)
class Asking:
    """One app's local authorization: what it asked, and the gateway's first answer."""

    client_id: str
    verifier: str
    query: dict[str, str]
    first: Reply
    bots: tuple[str, ...] = ()

    @property
    def request_id(self) -> str:
        return str(json.loads(self.first.body)["request_id"])


def redirect_query(reply: Reply) -> dict[str, str]:
    """The query of the address *reply* redirects to, one value per name."""
    location = urllib.parse.urlsplit(reply.headers.get("location", ""))
    return {name: values[0] for name, values in urllib.parse.parse_qs(location.query).items()}


class Gateway:
    def __init__(self, handle: Any) -> None:
        self._handle = handle
        # The approval a case raised and the turn that waits on it, until settled.
        self._waiting: tuple[str, threading.Thread] | None = None
        # The question a case raised and the chat whose turn waits on it, until settled.
        self._asking: tuple[str, str] | None = None
        # What the ``embed`` caller sends: the credential the last sign-in gave.
        self.embed_credential = ""

    def diagnostics(self) -> str:
        return str(self._handle.diagnostics())

    def _http(
        self,
        method: str,
        target: str,
        *,
        headers: dict[str, str] | None = None,
        body: bytes | None = None,
    ) -> Reply:
        connection = http.client.HTTPConnection(
            _HOST, self._handle.port, timeout=FALLBACK_TIMEOUT_SECS
        )
        try:
            connection.request(method, target, body=body, headers=headers or {})
            answer = connection.getresponse()
            return Reply(
                answer.status,
                {name.lower(): value for name, value in answer.getheaders()},
                answer.read(),
            )
        finally:
            connection.close()

    def _must(self, reply: Reply, status: int, what: str) -> Reply:
        # The body can hold a credential, so a failed step names its status only.
        assert (
            reply.status == status
        ), f"{what} answered {reply.status}, not {status}\n{self.diagnostics()}"
        return reply

    @functools.cached_property
    def _owner(self) -> str:
        """The owner's session, minted the way ``kirocrew token --bearer`` mints it."""
        secret = (self._handle.home / ".local_secret").read_text(encoding="utf-8").strip()
        minted = self._must(
            self._http("GET", "/api/token/local?kind=session", headers={"X-Local-Secret": secret}),
            200,
            "GET /api/token/local",
        )
        return str(json.loads(minted.body)["token"])

    @property
    def owner_credential(self) -> str:
        """The owner's bearer credential, for a client that brings its own HTTP stack."""
        return self._owner

    @property
    def home(self) -> Path:
        """The gateway's data home: its own throwaway ``KIROCREW_HOME``."""
        return Path(self._handle.home)

    def owner_as_dashboard(self, method: str, target: str, payload: Any = None) -> Reply:
        """A call as the owner's dashboard page makes it: the session in the session cookie.

        ``/api/*`` routes read no ``Authorization`` header, so a read compared across
        an ``/api/*`` route and a Crew API route goes through the cookie on this side.
        A *payload* is sent as the JSON body.
        """
        headers = {"Cookie": f"mc_token_{self._handle.port}={self._owner}", "Origin": self.origin}
        if payload is None:
            return self._http(method, target, headers=headers)
        headers["Content-Type"] = "application/json"
        return self._http(method, target, headers=headers, body=json.dumps(payload).encode())

    def owner_call(self, method: str, target: str, payload: Any = None) -> Reply:
        """A Crew API call as the owner, with the owner's session as its bearer token."""
        return self._owner_call(method, target, payload)

    def _owner_call(self, method: str, target: str, payload: Any = None) -> Reply:
        headers = {"Authorization": f"Bearer {self._owner}"}
        if payload is not None:
            headers["Content-Type"] = JSON
        body = None if payload is None else json.dumps(payload).encode()
        return self._http(method, target, headers=headers, body=body)

    def _ask(
        self, client_id: str, scope: str = _SCOPE, bots: tuple[str, ...] = ()
    ) -> tuple[str, Callable[[], str]]:
        """Start local authorization for *client_id*, asking for *scope* and *bots*.

        Returns the pending request's id and a function that redeems it for the app's
        access token once the owner has approved it.
        """
        asking = self.ask(client_id, scope, bots)
        self._must(asking.first, 202, "GET /oauth/authorize")

        def redeem() -> str:
            approved = self._must(self.ask_again(asking), 302, "GET /oauth/authorize again")
            code = redirect_query(approved).get("code", "")
            redeemed = self._must(self.exchange(asking, code), 200, "POST /oauth/token")
            return str(json.loads(redeemed.body)["access_token"])

        return asking.request_id, redeem

    def ask(
        self, client_id: str | None = None, scope: str = _SCOPE, bots: tuple[str, ...] = ()
    ) -> Asking:
        """An app's first ``GET /oauth/authorize``; an app of its own unless one is named."""
        verifier = secrets.token_urlsafe(48)
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest())
        query = {
            "response_type": "code",
            "client_id": client_id or f"{_APP_CLIENT}-{uuid.uuid4().hex[:8]}",
            "client_name": "Crew API contract tests",
            "redirect_uri": REDIRECT,
            "scope": scope,
            "state": secrets.token_urlsafe(8),
            "code_challenge": challenge.rstrip(b"=").decode(),
            "code_challenge_method": "S256",
        }
        return Asking(query["client_id"], verifier, query, self._authorize(query, bots), bots)

    def _authorize(self, query: dict[str, str], bots: tuple[str, ...] = ()) -> Reply:
        asked = [*query.items(), *(("bots", bot) for bot in bots)]
        target = f"/oauth/authorize?{urllib.parse.urlencode(asked)}"
        return self._http("GET", target, headers={"Accept": JSON})

    def ask_again(self, asking: Asking) -> Reply:
        """The app's next ``GET /oauth/authorize``, with the request id it was given."""
        query = {**asking.query, "request_id": asking.request_id}
        answer = self._authorize(query, asking.bots)
        # The route makes an app wait between two asks and says how long (Retry-After).
        for _ in range(3):
            if answer.status != 429:
                break
            time.sleep(float(answer.headers.get("retry-after", "1")))
            answer = self._authorize(query, asking.bots)
        return answer

    def decide(self, asking: Asking, decision: str) -> None:
        """The owner answers *asking* through the Owner route."""
        self._must(
            self._owner_call(
                "POST",
                f"/v1/crew/owner/grant-requests/{asking.request_id}/decision",
                {"decision": decision},
            ),
            200,
            f"the owner's {decision} of the app",
        )

    def _form(self, target: str, fields: dict[str, str]) -> Reply:
        body = urllib.parse.urlencode(fields).encode()
        return self._http("POST", target, headers={"Content-Type": _FORM}, body=body)

    def exchange(self, asking: Asking, code: str, verifier: str | None = None) -> Reply:
        """``POST /oauth/token`` with *code*, and the app's own verifier unless one is given."""
        return self._form(
            "/oauth/token",
            {
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": REDIRECT,
                "client_id": asking.client_id,
                "code_verifier": asking.verifier if verifier is None else verifier,
            },
        )

    def revoke(self, token: str) -> Reply:
        """``POST /oauth/revoke``: the app gives *token* back."""
        return self._form("/oauth/revoke", {"token": token})

    def metadata(self) -> Reply:
        return self._http("GET", "/.well-known/oauth-authorization-server")

    def read_own_grant(self, token: str) -> Reply:
        """``GET /v1/crew/grant`` with *token* as the app's credential."""
        return self._http("GET", "/v1/crew/grant", headers={"Authorization": f"Bearer {token}"})

    @property
    def origin(self) -> str:
        return f"http://{_HOST}:{self._handle.port}"

    def _grant(self, client_id: str) -> str:
        """An access token for *client_id*: the app asks, the owner approves, the app redeems."""
        request_id, redeem = self._ask(client_id)
        self._must(
            self._owner_call(
                "POST",
                f"/v1/crew/owner/grant-requests/{request_id}/decision",
                {"decision": "approve"},
            ),
            200,
            "the owner's approval of the app",
        )
        return redeem()

    @functools.cached_property
    def _app(self) -> str:
        return self._grant(_APP_CLIENT)

    @functools.cached_property
    def _app_with_bots(self) -> str:
        """An app's token whose grant holds ``bots:chat`` and every Bot the owner lists."""
        listed = self._must(self._owner_call("GET", "/v1/crew/bots"), 200, "GET /v1/crew/bots")
        bots = tuple(str(row["id"]) for row in json.loads(listed.body)["data"])
        request_id, redeem = self._ask(_BOT_APP_CLIENT, _BOT_SCOPE, bots)
        self._must(
            self._owner_call(
                "POST",
                f"/v1/crew/owner/grant-requests/{request_id}/decision",
                {"decision": "approve", "scopes": _BOT_SCOPE.split(), "bots": list(bots)},
            ),
            200,
            "the owner's approval of the app and its Bots",
        )
        return redeem()

    def bot_app_asks(self, key: str) -> Reply:
        """The app with Bots runs a turn with its Bot, with *key* as ``Idempotency-Key``."""
        return self._http(
            "POST",
            "/v1/responses",
            headers={
                "Authorization": f"Bearer {self._app_with_bots}",
                "Content-Type": JSON,
                "Idempotency-Key": key,
            },
            body=json.dumps({"model": self.granted_bot, "input": "hello"}).encode(),
        )

    def bot_app_kept_response(self) -> str:
        """The id of a turn the app with Bots ran, which the gateway keeps to be read back."""
        ran = self._must(self.bot_app_asks("read-back"), 200, "POST /v1/responses as the app")
        return str(json.loads(ran.body)["id"])

    def bot_app_grant(self) -> str:
        """The id of the grant the app with Bots holds."""
        assert self._app_with_bots
        listed = self._must(
            self._owner_call("GET", "/v1/crew/owner/grants?limit=100"),
            200,
            "GET /v1/crew/owner/grants",
        )
        ids = [
            row["id"]
            for row in json.loads(listed.body)["data"]
            if row["client_id"] == _BOT_APP_CLIENT
        ]
        assert len(ids) == 1, f"the app's grant is not listed once\n{self.diagnostics()}"
        return str(ids[0])

    def pause(self, grant_id: str) -> None:
        self._must(
            self._owner_call("PATCH", f"/v1/crew/owner/grants/{grant_id}", {"status": "paused"}),
            200,
            "the owner's pause of the grant",
        )

    def resume(self, grant_id: str) -> None:
        self._must(
            self._owner_call("POST", f"/v1/crew/owner/grants/{grant_id}/resume"),
            200,
            "the owner's resume of the grant",
        )

    @functools.cached_property
    def granted_bot(self) -> str:
        """A Bot the app with Bots can name as ``model``."""
        listed = self._must(
            self._http(
                "GET", "/v1/models", headers={"Authorization": f"Bearer {self._app_with_bots}"}
            ),
            200,
            "GET /v1/models as the app with Bots",
        )
        bots = [row["id"] for row in json.loads(listed.body)["data"]]
        assert bots, f"the app's grant lists no Bot it can run\n{self.diagnostics()}"
        return str(bots[0])

    def app_grant(self) -> None:
        """Make sure the app caller's grant exists."""
        assert self._app

    def pending_grant_request(self) -> str:
        """The id of a grant request no one has answered, from an app of its own."""
        request_id, _ = self._ask(f"{_APP_CLIENT}-{uuid.uuid4().hex[:8]}")
        return request_id

    def answered_grant_request(self) -> str:
        """The id of a grant request the owner has denied, from an app of its own."""
        request_id = self.pending_grant_request()
        self._must(
            self._owner_call(
                "POST",
                f"/v1/crew/owner/grant-requests/{request_id}/decision",
                {"decision": "deny"},
            ),
            200,
            "the owner's denial of the app",
        )
        return request_id

    def revocable_grant(self) -> str:
        """The id of a grant of its own, so revoking it leaves the app caller's alone."""
        client_id = f"{_APP_CLIENT}-{uuid.uuid4().hex[:8]}"
        self._grant(client_id)
        listed = self._must(
            self._owner_call("GET", "/v1/crew/owner/grants"), 200, "GET /v1/crew/owner/grants"
        )
        ids = [
            row["id"] for row in json.loads(listed.body)["data"] if row["client_id"] == client_id
        ]
        assert len(ids) == 1, f"the new grant is not listed once\n{self.diagnostics()}"
        return str(ids[0])

    def paused_grant(self) -> str:
        """The id of a grant of its own that the owner has paused."""
        grant_id = self.revocable_grant()
        self._must(
            self._owner_call("PATCH", f"/v1/crew/owner/grants/{grant_id}", {"status": "paused"}),
            200,
            "the owner's pause of the grant",
        )
        return grant_id

    def remote_grant(self) -> str:
        """The id of a credential the owner made for a program on another machine."""
        terms = {"kind": "owner_remote", "client_name": "Runner", "scopes": ["owner:read"]}
        made = self._must(
            self._owner_call("POST", "/v1/crew/owner/grants", terms),
            201,
            "POST /v1/crew/owner/grants",
        )
        return str(json.loads(made.body)["grant"]["id"])

    def kept_response(self) -> str:
        """The id of a turn the owner ran, which the gateway keeps to be read back."""
        ran = self._must(
            self._owner_call("POST", "/v1/responses", {"model": self.model, "input": "hello"}),
            200,
            "POST /v1/responses",
        )
        return str(json.loads(ran.body)["id"])

    def conversation(self) -> str:
        """The id of a conversation the owner made, with no turn in it."""
        made = self._must(
            self._owner_call("POST", "/v1/conversations", {}), 200, "POST /v1/conversations"
        )
        return str(json.loads(made.body)["id"])

    def app_conversation(self) -> str:
        """The id of a conversation the app made, with no turn in it."""
        made = self._must(
            self._http(
                "POST",
                "/v1/conversations",
                headers={"Authorization": f"Bearer {self._app}", "Content-Type": JSON},
                body=b"{}",
            ),
            200,
            "POST /v1/conversations as the app",
        )
        return str(json.loads(made.body)["id"])

    def artifact(self) -> str:
        """The id of a markdown artifact the owner made."""
        made = self._must(
            self._owner_call(
                "POST", "/v1/crew/artifacts", {"name": "Contract notes", "content": "# notes"}
            ),
            201,
            "POST /v1/crew/artifacts",
        )
        return str(json.loads(made.body)["id"])

    def owner_file(self) -> str:
        """The id of a text file the owner uploaded."""
        content_type, body = multipart_body(
            {"purpose": "user_data", "file": ("notes.txt", b"contract notes", "text/plain")}
        )
        made = self._must(
            self._http(
                "POST",
                "/v1/files",
                headers={"Authorization": f"Bearer {self._owner}", "Content-Type": content_type},
                body=body,
            ),
            201,
            "POST /v1/files",
        )
        return str(json.loads(made.body)["id"])

    @functools.cached_property
    def saved_workflow(self) -> str:
        """The slug of a saved workflow the owner made, which runs no agent."""
        source = 'META = {"name": "Contract flow"}\n\n\nasync def workflow(ctx):\n    return {"ok": True}\n'
        made = self._must(
            self.owner_as_dashboard(
                "POST", "/api/workflows/definitions", {"source": source, "name": "Contract flow"}
            ),
            201,
            "POST /api/workflows/definitions",
        )
        return str(json.loads(made.body)["definition"]["slug"])

    def workflow_run(self) -> str:
        """The id of a run of :attr:`saved_workflow` the owner started."""
        started = self._must(
            self._owner_call("POST", "/v1/crew/workflows/runs", {"workflow": self.saved_workflow}),
            202,
            "POST /v1/crew/workflows/runs",
        )
        return str(json.loads(started.body)["id"])

    def schedule(self) -> str:
        """The id of a schedule the owner made, which runs once a day."""
        made = self._must(
            self._owner_call(
                "POST",
                "/v1/crew/schedules",
                {
                    "name": "Contract digest",
                    "model": self.model,
                    "message": "hello",
                    "schedule": {"every_secs": 86400},
                },
            ),
            201,
            "POST /v1/crew/schedules",
        )
        return str(json.loads(made.body)["id"])

    def inbound_webhook(self) -> str:
        """The id of an inbound webhook the owner made, which starts a new chat per message."""
        path = "/v1/crew/inbound-webhooks"
        made = self._owner_call("POST", path, {"label": "CI", "target": {"kind": "new"}})
        return str(json.loads(self._must(made, 201, f"POST {path}").body)["webhook"]["id"])

    def conversation_with_a_turn(self) -> str:
        """The id of a conversation the owner ran one turn in."""
        ran = self._must(
            self._owner_call("POST", "/v1/responses", {"model": self.model, "input": "hello"}),
            200,
            "POST /v1/responses",
        )
        return str(json.loads(ran.body)["conversation"]["id"])

    def _dashboard(self, method: str, target: str, payload: Any) -> Any:
        """A JSON call as the owner's dashboard page makes it, with the session cookie."""
        headers = {
            "Cookie": f"mc_token_{self._handle.port}={self._owner}",
            "Origin": self.origin,
            "Content-Type": JSON,
        }
        reply = self._must(
            self._http(method, target, headers=headers, body=json.dumps(payload).encode()),
            200,
            f"{method} {target}",
        )
        return json.loads(reply.body)

    @functools.cached_property
    def chat_with_a_turn(self) -> str:
        """The ``chat_`` id of a dashboard chat the owner ran one finished turn in."""
        listed = self._chat_ids()
        key = self._dashboard("POST", "/api/chat/slots", {"agent": "default"})["key"]
        self._dashboard("POST", "/api/chat?ws=1", {"slot": key, "message": "hello"})

        def finished() -> bool:
            read = self._must(
                self.owner_as_dashboard("GET", f"/api/chat/slots/{key}"), 200, "the chat's rows"
            )
            body = json.loads(read.body)
            return not body["running"] and any(
                row.get("role") == "assistant" for row in body["messages"]
            )

        wait_until(finished, describe=self.diagnostics)
        (chat,) = self._chat_ids() - listed
        return chat

    def _chat_ids(self) -> set[str]:
        read = self._must(self._owner_call("GET", "/v1/crew/chats"), 200, "GET /v1/crew/chats")
        return {str(row["id"]) for row in json.loads(read.body)["data"]}

    def approval_state(self, approval_id: str) -> str:
        read = self._must(
            self._owner_call("GET", f"/v1/crew/owner/approvals/{approval_id}"),
            200,
            "GET /v1/crew/owner/approvals/{approval_id}",
        )
        return str(json.loads(read.body)["state"])

    def _waiting_ids(self) -> set[str]:
        listed = self._must(
            self._owner_call("GET", "/v1/crew/owner/approvals"), 200, "GET /v1/crew/owner/approvals"
        )
        return {str(row["id"]) for row in json.loads(listed.body)["data"]}

    def pending_approval(self) -> str:
        """The id of a tool approval that waits for the owner.

        The owner runs a turn whose tool call the gateway holds. The turn's request stays
        open until someone answers, so it is sent from a thread; :meth:`settle` ends it.
        One approval waits at a time: raising the next one settles the last.
        """
        self.settle()
        known = self._waiting_ids()
        payload = {"model": self.model, "input": _GATED_INPUT}
        assert self._owner  # minted here, not in the thread

        def run() -> None:
            # An unanswered turn outlives the connection's timeout; settle() ends it.
            try:
                self._owner_call("POST", "/v1/responses", payload)
            except OSError:
                pass

        turn = threading.Thread(target=run, name="crew-api-contract-gated-turn", daemon=True)
        turn.start()
        raised = wait_until(lambda: self._waiting_ids() - known, describe=self.diagnostics)
        assert len(raised) == 1, f"one turn raised {sorted(raised)}\n{self.diagnostics()}"
        approval_id = raised.pop()
        self._waiting = (approval_id, turn)
        return approval_id

    def app_pending_approval(self) -> str:
        """The id of a tool approval that waits on a turn the app with Bots runs in a
        conversation of its own. :meth:`settle` ends it, as it ends the owner's."""
        self.settle()
        known = self._waiting_ids()
        headers = {"Authorization": f"Bearer {self._app_with_bots}", "Content-Type": JSON}
        body = json.dumps({"model": self.granted_bot, "input": _GATED_INPUT}).encode()

        def run() -> None:
            try:
                self._http("POST", "/v1/responses", headers=headers, body=body)
            except OSError:
                pass

        turn = threading.Thread(target=run, name="crew-api-contract-app-gated-turn", daemon=True)
        turn.start()
        raised = wait_until(lambda: self._waiting_ids() - known, describe=self.diagnostics)
        assert len(raised) == 1, f"one turn raised {sorted(raised)}\n{self.diagnostics()}"
        approval_id = raised.pop()
        self._waiting = (approval_id, turn)
        return approval_id

    def sign_in_frame(self, approval_id: str) -> str:
        """The embed credential the embed page holds once the owner signs it in for the
        conversation of *approval_id*, as the sign-in window and the page do it. Kept
        as the credential the ``embed`` caller sends."""
        given = self._must(
            self.owner_as_dashboard("POST", "/embed/sign-in", {"approval": approval_id}),
            200,
            "POST /embed/sign-in",
        )
        traded = self._must(
            self._http(
                "POST",
                "/embed/session",
                headers={"Origin": self.origin, "Content-Type": JSON},
                body=json.dumps({"code": json.loads(given.body)["code"]}).encode(),
            ),
            200,
            "POST /embed/session",
        )
        self.embed_credential = str(json.loads(traded.body)["credential"])
        return self.embed_credential

    def answered_by(self, approval_id: str) -> dict[str, Any]:
        """``decided_by`` of an approval, as the Owner route reads it."""
        read = self._must(
            self._owner_call("GET", f"/v1/crew/owner/approvals/{approval_id}"),
            200,
            "GET /v1/crew/owner/approvals/{approval_id}",
        )
        return dict(json.loads(read.body)["decided_by"] or {})

    def decided_approval(self) -> str:
        """The id of a tool approval the owner has allowed, its turn ended."""
        approval_id = self.pending_approval()
        self._must(
            self._owner_call(
                "POST", f"/v1/crew/owner/approvals/{approval_id}/decision", {"decision": "allow"}
            ),
            200,
            "the owner's answer to the approval",
        )
        self.settle()
        return approval_id

    def question(self, question_id: str) -> dict[str, Any]:
        """A question, as the Owner route reads it."""
        read = self._must(
            self._owner_call("GET", f"/v1/crew/owner/questions/{question_id}"),
            200,
            "GET /v1/crew/owner/questions/{question_id}",
        )
        return dict(json.loads(read.body))

    def _question_ids(self) -> set[str]:
        listed = self._must(
            self._owner_call("GET", "/v1/crew/owner/questions"), 200, "GET /v1/crew/owner/questions"
        )
        return {str(row["id"]) for row in json.loads(listed.body)["data"]}

    def pending_question(self) -> str:
        """The id of an MCP server's form that waits for the owner.

        No dashboard page is open here: a form waits whether or not a client reads the
        list. One question waits at a time, as one approval does.
        """
        self.settle()
        known = self._question_ids()
        key = self._dashboard("POST", "/api/chat/slots", {"agent": "default"})["key"]
        self._dashboard("POST", "/api/chat?ws=1", {"slot": key, "message": _FORM_INPUT})
        raised = wait_until(lambda: self._question_ids() - known, describe=self.diagnostics)
        assert len(raised) == 1, f"one turn raised {sorted(raised)}\n{self.diagnostics()}"
        question_id = raised.pop()
        self._asking = (question_id, key)
        return question_id

    def answered_question(self) -> str:
        """The id of a form the owner has answered, its turn ended."""
        question_id = self.pending_question()
        self._answer(question_id, {"action": "accept", "content": {"confirm": True}})
        self.settle()
        return question_id

    def _answer(self, question_id: str, answer: dict[str, Any]) -> None:
        self._must(
            self._owner_call("POST", f"/v1/crew/owner/questions/{question_id}/answer", answer),
            200,
            "the owner's answer to the question",
        )

    def _settle_question(self) -> None:
        """End the turn of the question a case raised: decline it if it still waits."""
        if self._asking is None:
            return
        question_id, key = self._asking
        self._asking = None
        if self.question(question_id)["state"] == "pending":
            self._answer(question_id, {"action": "decline"})

        def ended() -> bool:
            read = self._must(
                self.owner_as_dashboard("GET", f"/api/chat/slots/{key}"), 200, "the chat's rows"
            )
            return not json.loads(read.body)["running"]

        wait_until(ended, describe=self.diagnostics)

    def settle(self) -> None:
        """End the turn a case left waiting: decline its question, deny its approval."""
        self._settle_question()
        if self._waiting is None:
            return
        approval_id, turn = self._waiting
        self._waiting = None
        if self.approval_state(approval_id) == "pending":
            self._must(
                self._owner_call(
                    "POST",
                    f"/v1/crew/owner/approvals/{approval_id}/decision",
                    {"decision": "deny"},
                ),
                200,
                "denying the approval a case left waiting",
            )
        turn.join(FALLBACK_TIMEOUT_SECS)
        assert not turn.is_alive(), f"the gated turn did not end\n{self.diagnostics()}"

    def _credential(self, caller: str) -> str | None:
        if caller == ANONYMOUS:
            return None
        if caller == INVALID:
            return "not-a-credential-this-gateway-signed"
        assert caller in (OWNER, APP, APP_WITH_BOTS), caller
        if caller == APP_WITH_BOTS:
            return self._app_with_bots
        return self._owner if caller == OWNER else self._app

    @functools.cached_property
    def model(self) -> str:
        """An agent the owner can name as ``model``."""
        listed = self._must(
            self._http("GET", "/v1/models", headers={"Authorization": f"Bearer {self._owner}"}),
            200,
            "GET /v1/models",
        )
        agents = [
            row["id"]
            for row in json.loads(listed.body)["data"]
            if row.get("crew", {}).get("kind") == "agent"
        ]
        assert agents, f"the seeded gateway lists no agent\n{self.diagnostics()}"
        return str(agents[0])

    @functools.cached_property
    def bot(self) -> str:
        """A Bot the owner can name as ``bot_id``."""
        listed = self._must(
            self._http("GET", "/v1/crew/bots", headers={"Authorization": f"Bearer {self._owner}"}),
            200,
            "GET /v1/crew/bots",
        )
        bots = [row["id"] for row in json.loads(listed.body)["data"]]
        assert bots, f"the seeded gateway lists no Bot\n{self.diagnostics()}"
        return str(bots[0])

    @functools.cached_property
    def owner_bot(self) -> tuple[str, str]:
        """``(slug, name)`` of the first row of the owner's roster, for the goal routes."""
        listed = self._must(
            self._owner_call("GET", "/v1/crew/owner/bots"), 200, "GET /v1/crew/owner/bots"
        )
        rows = json.loads(listed.body)["members"]
        assert rows, f"the seeded gateway lists no Bot\n{self.diagnostics()}"
        return str(rows[0]["slug"]), str(rows[0]["name"])

    def bot_goal_record(self) -> dict[str, Any]:
        """The owner's Bot's goal record, with at least one goal and one key result."""
        slug, name = self.owner_bot
        base = f"/v1/crew/owner/bots/{urllib.parse.quote(slug, safe='')}/goals"
        member = urllib.parse.urlencode({"member": name})
        record = json.loads(
            self._must(self._owner_call("GET", f"{base}?{member}"), 200, f"GET {base}").body
        )
        if not record["goals"]:
            self._must(
                self._owner_call("PUT", f"{base}/long-term", {"member": name, "long_term": "Ship"}),
                200,
                f"PUT {base}/long-term",
            )
        if not record["key_results"]:
            items = [{"text": "Endpoints live", "target": "31", "current": "1"}]
            self._must(
                self._owner_call("PUT", f"{base}/key-results", {"member": name, "items": items}),
                200,
                f"PUT {base}/key-results",
            )
        return json.loads(
            self._must(self._owner_call("GET", f"{base}?{member}"), 200, f"GET {base}").body
        )

    def removed_bot_item(self, kind: str) -> str:
        """The id of a goal (*kind* ``items``) or key result (``key-results``) just removed."""
        slug, name = self.owner_bot
        record = self.bot_goal_record()
        item = (record["goals"] if kind == "items" else record["key_results"])[0]["id"]
        target = (
            f"/v1/crew/owner/bots/{urllib.parse.quote(slug, safe='')}/goals/{kind}/{item}?"
            + urllib.parse.urlencode({"member": name})
        )
        self._must(self._owner_call("DELETE", target), 200, f"DELETE {target}")
        return str(item)

    def cut_off_wake(self, key: str, slug: str, ref: str) -> None:
        """Leave *key* as a gateway stopped before it kept a wake's answer leaves it.

        A keyed create makes the record at the key's own place, then the record is
        rewritten to the wake's unfinished one, so no Bot turn starts here.
        """
        self._must(
            self._http(
                "POST",
                "/v1/conversations",
                headers={
                    "Authorization": f"Bearer {self._owner}",
                    "Content-Type": JSON,
                    idempotency.HEADER: key,
                },
                body=b"{}",
            ),
            200,
            "POST /v1/conversations",
        )
        (path,) = self.home.rglob(f"{hashlib.sha256(key.encode()).hexdigest()}.json")
        record = json.loads(path.read_text(encoding="utf-8"))
        route = "/v1/crew/owner/bots/{slug}/wake"
        record.update(
            fingerprint=idempotency.fingerprint(
                "POST", route, {"slug": slug}, {"ref": ref, "member": None}
            ),
            status=202,
            kind=idempotency.UNFINISHED,
            content_type="",
            body=None,
            result_id=None,
        )
        path.write_text(json.dumps(record) + "\n", encoding="utf-8")

    def send(self, operation: Operation, case: Case) -> tuple[Reply, str]:
        """Send *case* to *operation*; the reply and the request id that went with it."""
        if case.before is not None:
            case.before(self)
        params = case.path(self) if callable(case.path) else case.path
        path = operation.path
        for name in _placeholders(path):
            value = urllib.parse.quote(str(params.get(name, "unknown")), safe="")
            path = path.replace("{" + name + "}", value)
        query = case.query(self) if callable(case.query) else case.query
        if query:
            path += "?" + urllib.parse.urlencode(query)
        request_id = "req_" + uuid.uuid4().hex
        headers = {**case.headers, REQUEST_ID: request_id}
        if case.caller == EMBED:
            # The embed page's own request: its credential, from the gateway's origin.
            headers[_EMBED_HEADER] = self.embed_credential
            headers["Origin"] = self.origin
        elif (credential := self._credential(case.caller)) is not None:
            headers["Authorization"] = f"Bearer {credential}"
        body = None
        if case.multipart is not None:
            headers["Content-Type"], body = multipart_body(case.multipart)
        elif case.json is not NO_BODY:
            payload = case.json(self) if callable(case.json) else case.json
            body = json.dumps(payload).encode()
            headers["Content-Type"] = JSON
        return self._http(operation.method, path, headers=headers, body=body), request_id


def _placeholders(path: str) -> list[str]:
    return [part[1:-1] for part in path.split("/") if part.startswith("{") and part.endswith("}")]
