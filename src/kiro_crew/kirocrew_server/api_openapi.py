"""The OpenAPI 3.1 document of ``/api/v1``, rendered from the route table.

Nothing here lists a route: :func:`document` walks the same
:class:`~kiro_crew.kirocrew_server.api_common.Route` rows the router was built
from, and a request body's schema is the one :func:`api_common.validate` checks.
The component schemas below describe the answers.
"""

from __future__ import annotations

import copy
import re
from typing import Any, Iterable

from kiro_crew.kirocrew_server.api_common import (
    ACCESS_ADMIN,
    ACCESS_PUBLIC,
    API_PREFIX,
    Route,
)
from kiro_crew.kirocrew_server.config import DEFAULT_PRODUCT_NAME, ServerConfig
from kiro_crew.kirocrew_server.store import MEMBER_STATUSES, ROLES
from kiro_crew.kirocrew_server.web_auth import session_cookie_name

OPENAPI_VERSION = "3.1.0"


def ref(name: str) -> dict[str, str]:
    return {"$ref": f"#/components/schemas/{name}"}


def _obj(properties: dict[str, Any], required: Iterable[str] = ()) -> dict[str, Any]:
    return {"type": "object", "properties": properties, "required": list(required)}


_STR = {"type": "string"}
_NUM = {"type": "number"}
_INT = {"type": "integer"}
_BOOL = {"type": "boolean"}
_NULL_STR = {"type": ["string", "null"]}
_NULL_NUM = {"type": ["number", "null"]}

PERSON = _obj({"id": _STR, "name": _STR, "email": _STR}, ("id", "name", "email"))
MEMBER = _obj(
    {
        "id": _STR,
        "email": _STR,
        "name": _STR,
        "role": {"type": "string", "enum": list(ROLES)},
        "status": {"type": "string", "enum": list(MEMBER_STATUSES)},
        "provider": _STR,
        "groups": {
            "type": "array",
            "items": _STR,
            "description": "The identity provider's groups, refreshed at each sign-in.",
        },
        "local_groups": {
            "type": "array",
            "items": _STR,
            "description": "The groups an admin put the member in on this server, by name.",
        },
        "created_at": _NUM,
        "last_seen_at": _NUM,
    },
    ("id", "email", "name", "role", "status"),
)
TOKEN = _obj(
    {
        "id": _STR,
        "name": _STR,
        "created_at": _NUM,
        "expires_at": _NULL_NUM,
        "last_used_at": _NULL_NUM,
        "source": {"type": "string", "enum": ["key", "connect"]},
        "platform": {"type": ["string", "null"], "enum": ["windows", "macos", "linux", None]},
    },
    ("id", "name", "created_at"),
)
RUNNER = _obj(
    {
        "id": _STR,
        "name": _STR,
        "labels": {
            "type": "array",
            "items": _STR,
            "description": "The labels an admin set on this runner.",
        },
        "pool_labels": {
            "type": "array",
            "items": _STR,
            "description": "The labels its pool gives every runner in it.",
        },
        "tags": {
            "type": "array",
            "items": _STR,
            "description": "The tags its facts give it: os=, arch= and gpu.",
        },
        "capacity": _INT,
        "status": _STR,
        "info": {"type": "object"},
        "load": _INT,
        "online": _BOOL,
        "created_at": _NUM,
        "last_seen_at": _NULL_NUM,
        "pool_id": _NULL_STR,
        "pool_name": {**_NULL_STR, "description": "The pool's name, on the admin runner list."},
        "facts": {"type": "object", "description": "What the runner reports it is: arch, os, cpu."},
        "draining": _BOOL,
        "ephemeral": _BOOL,
        "rotated_at": _NULL_NUM,
        "settings": {"type": "object", "description": "What an admin set on this runner."},
        "isolations": {
            "type": "object",
            "description": "What the runner supports (null when it never said), what it is"
            " offered for, whether an admin chose that, and how it nests an engine.",
            "properties": {
                "supported": {"type": ["array", "null"], "items": _STR},
                "offered": {"type": "array", "items": _STR},
                "chosen": _BOOL,
                "nested": _NULL_STR,
            },
        },
        "recommended_capacity": {
            "type": ["integer", "null"],
            "description": "Slots its CPU and memory suggest for what it is offered for.",
        },
        "leases": {
            "type": "array",
            "items": {"type": "object"},
            "description": "Leases it holds, on one runner's page.",
        },
    },
    ("id", "name", "labels", "load", "online"),
)
AUDIT_ENTRY = _obj(
    {
        "id": _INT,
        "at": _NUM,
        "actor": _STR,
        "actor_label": _STR,
        "action": _STR,
        "target": _STR,
        "detail": {"type": "object"},
    },
    ("id", "at", "actor", "action"),
)
LOCAL_ACCOUNT = _obj(
    {
        "member_id": _STR,
        "username": _STR,
        "email": _STR,
        "has_password": _BOOL,
        "created_at": _NUM,
        "password_set_at": _NULL_NUM,
        "member": ref("Member"),
    },
    ("member_id", "username", "has_password"),
)
SETTINGS_SECTION = _obj(
    {
        "definition": _obj(
            {
                "id": _STR,
                "kind": {"type": "string", "enum": ["config", "records"]},
                "secret_paths": {"type": "array", "items": _STR},
            },
            ("id", "kind"),
        ),
        "settings": {"type": ["object", "null"]},
        "source": {"type": "string", "enum": ["saved", "file", "default"]},
        "file_sets": _BOOL,
        "updated_at": _NULL_NUM,
        "updated_by": _NULL_STR,
        "secrets": {
            "type": "object",
            "description": "Stored secrets the section names: vault name to {name, hint}.",
        },
    },
    ("definition", "settings", "source", "file_sets", "secrets"),
)
ERROR = _obj(
    {"error": _obj({"code": _STR, "message": _STR}, ("code", "message")), "code": _STR},
    ("error", "code"),
)

POOL = _obj(
    {
        "id": _STR,
        "name": _STR,
        "runners_online": _INT,
        "capacity": _INT,
        "in_use": _INT,
        "free": _INT,
        "waiting": _INT,
        "held": _INT,
        "typical_wait_seconds": _NULL_NUM,
        "targets": {
            "type": "array",
            "items": {"type": "object"},
            "description": "Online runners grouped by what they are (arm64 · macOS 15), with free slots.",
        },
        "hold": {"type": "object"},
        "requires": {"type": "object"},
        "aux": {"type": "object"},
        "idle_minutes": {
            "type": "integer",
            "description": "Minutes a lease stays once work on it stops; 0 is never released for it.",
        },
        "group": {
            "type": ["object", "null"],
            "description": "The compute group this choice shares ({id, name}); a member's list only.",
        },
        "variant": {
            "type": ["object", "null"],
            "description": "The one kind of runner ({os, arch}) a split group's choice is.",
        },
        "settings": {"type": "object", "description": "Administrators only."},
        "members": {"type": "array", "items": {"type": "object"}},
        "runners": {"type": "array", "items": {"type": "object"}},
        "demand": {"type": ["object", "null"]},
        "cloud_provider": {
            "type": ["string", "null"],
            "description": "The kind of sandbox service (e2b) that starts its runners;"
            " administrators only.",
        },
    },
    ("id", "name", "free", "waiting"),
)
COMPUTE_GROUP = _obj(
    {
        "id": _STR,
        "name": _STR,
        "all_pools": {"type": "boolean", "description": "Every pool, made now or later."},
        "pools": {"type": "array", "items": {"type": "object"}, "description": "{id, name}"},
        "split": {"type": "boolean", "description": "One choice per OS and architecture."},
        "everyone": _BOOL,
        "max_idle_minutes": {
            "type": "integer",
            "description": "Release a lease this long after work stops, at most; 0 is each pool's.",
        },
        "members": {"type": "array", "items": {"type": "object"}},
        "choices": {
            "type": "array",
            "items": {"type": "object"},
            "description": "What a member is offered now: {id, name, runners_online, free}.",
        },
        "created_at": _NUM,
    },
    ("id", "name", "all_pools", "pools", "split", "everyone"),
)
MEMBER_GROUP = _obj(
    {
        "id": _STR,
        "name": _STR,
        "key": {
            "type": "string",
            "description": "How a share or compute group names it: local:<name>.",
        },
        "members": {"type": "array", "items": ref("Person")},
        "created_at": _NUM,
        "updated_at": _NUM,
    },
    ("id", "name", "key", "members"),
)
MEMBER_SECRET = _obj(
    {
        "id": _STR,
        "name": _STR,
        "kind": {"type": "string", "enum": ["github", "aws", "env", "file"]},
        "mount": {"type": "boolean", "description": "Whether your chats on runners get it."},
        "fields": {
            "type": "object",
            "description": "The fields that are not secret, by name.",
            "additionalProperties": _STR,
        },
        "hints": {
            "type": "object",
            "description": "Each secret field it holds: its last characters, or null.",
            "additionalProperties": {"type": ["string", "null"]},
        },
        "available_as": {
            "type": "array",
            "items": _STR,
            "description": "Where a chat finds it: a variable, a profile or a path.",
        },
        "created_at": _NUM,
        "updated_at": _NUM,
    },
    ("id", "name", "kind", "mount", "fields", "hints", "available_as"),
)
POOL_TOKEN = _obj(
    {
        "id": _STR,
        "pool_id": _STR,
        "kind": {"type": "string", "enum": ["enroll", "scale"]},
        "name": _STR,
        "labels": {"type": "array", "items": _STR},
        "created_at": _NUM,
        "expires_at": _NUM,
        "revoked_at": _NULL_NUM,
        "last_used_at": _NULL_NUM,
        "uses": _INT,
        "live": _BOOL,
    },
    ("id", "pool_id", "kind", "live"),
)
LEASE = _obj(
    {
        "id": _STR,
        "kind": {"type": "string", "enum": ["workspace", "aux"]},
        "needs_secret": {
            "type": "boolean",
            "description": "Working in it takes the exec_secret its request answered.",
        },
        "label": _STR,
        "owner_id": _STR,
        "pool_id": _NULL_STR,
        "pool_name": _NULL_STR,
        "pools": {"type": "array", "items": _STR},
        "requires": {"type": "object"},
        "runner_id": _NULL_STR,
        "runner_name": _NULL_STR,
        "runner_facts": {"type": ["object", "null"]},
        "forked_from": {
            "type": ["string", "null"],
            "description": "The lease whose sandbox this one's was copied from.",
        },
        "availability": {
            "type": ["object", "null"],
            "description": "While the lease waits: the first pool it asked for, how many "
            "of its runners are online, free and in use, whether it adds runners by "
            "itself, the lease's place in that pool's line (1 is next) and the pool's "
            "typical wait in seconds.",
            "properties": {
                "pool": _STR,
                "runners_online": _INT,
                "capacity": _INT,
                "in_use": _INT,
                "free": _INT,
                "autoscales": _BOOL,
                "position": _INT,
                "typical_wait_seconds": _NULL_NUM,
            },
        },
        "state": {
            "type": "string",
            "enum": [
                "waiting",
                "starting",
                "active",
                "held",
                "saving",
                "parked",
                "ended",
                "failed",
            ],
        },
        "detail": _STR,
        "hold_minutes": _INT,
        "hold_until": _NULL_NUM,
        "requested_at": _NUM,
        "started_at": _NULL_NUM,
        "ended_at": _NULL_NUM,
        "end_reason": _NULL_STR,
        "has_snapshot": {"type": "boolean"},
        "parked_until": _NULL_NUM,
    },
    ("id", "kind", "state"),
)

LEASE_EXEC = _obj(
    {
        "id": _STR,
        "lease_id": _STR,
        "command": _STR,
        "timeout_seconds": _NUM,
        "state": {"type": "string", "enum": ["queued", "done", "failed"]},
        "exit_code": {"type": ["integer", "null"]},
        "output": {"type": "string", "description": "The last 64 KiB of its output."},
        "detail": _STR,
        "created_at": _NUM,
        "finished_at": _NULL_NUM,
        "upload_id": {"type": ["string", "null"], "description": "Unpacked before it ran."},
        "collect": {"type": "array", "items": _STR, "description": "Paths packed once it ends."},
        "collected_bytes": {
            "type": ["integer", "null"],
            "description": "Size of the archive of those paths, once the runner stored it.",
        },
    },
    ("id", "lease_id", "state"),
)

METRICS_TOKEN = _obj(
    {
        "id": _STR,
        "name": _STR,
        "created_by": _STR,
        "created_at": _NUM,
        "revoked_at": _NULL_NUM,
        "last_used_at": _NULL_NUM,
    },
    ("id", "name"),
)

PERSON_REF = {"$ref": "#/components/schemas/Person"}
INFO = _obj(
    {
        "api_version": _INT,
        "product_name": _STR,
        "public_url": _STR,
        "providers": {
            "type": "array",
            "items": _obj({"id": _STR, "name": _STR}, ("id", "name")),
        },
        "dev_login": _BOOL,
        "local_login": _BOOL,
        "setup_required": {"type": "boolean", "description": "Absent from a connect answer."},
    },
    ("api_version", "product_name", "public_url", "providers"),
)
SETUP_STATE = _obj(
    {"required": _BOOL, "code_required": _BOOL, "password_min_length": _INT},
    ("required", "code_required", "password_min_length"),
)
FOLDER = _obj(
    {
        "id": _STR,
        "kind": {
            "type": "string",
            "enum": ["folder", "session"],
            "description": "A folder of chats, or one chat shared on its own.",
        },
        "name": _STR,
        "owner": PERSON_REF,
        "mine": _BOOL,
        "can_manage": _BOOL,
        "can_open": _BOOL,
        "pool_id": _STR,
        "pool_name": _NULL_STR,
        "lease_id": _NULL_STR,
        "lease_state": _NULL_STR,
        "runner_name": _NULL_STR,
        "session": {
            "oneOf": [ref("FolderSession"), {"type": "null"}],
            "description": "A shared session's one session; null on a folder.",
        },
        "shares": {
            "type": "array",
            "items": _obj(
                {
                    "type": {"type": "string", "enum": ["member", "group", "email"]},
                    "id": _STR,
                    "name": {"type": "string", "description": "A member's, by id."},
                    "email": {"type": "string", "description": "A member's verified email."},
                },
                ("type", "id"),
            ),
        },
        "created_at": _NUM,
        "updated_at": _NUM,
    },
    ("id", "kind", "name", "owner", "pool_id"),
)
FOLDER_SESSION = _obj(
    {
        "id": _STR,
        "folder_id": _STR,
        "title": _STR,
        "created_by": PERSON_REF,
        "created_at": _NUM,
        "last_sender": {"oneOf": [PERSON_REF, {"type": "null"}]},
        "last_active_at": _NUM,
        "turns": _INT,
        "last_seq": _INT,
    },
    ("id", "folder_id", "title"),
)
FOLDER_ENTRY = _obj(
    {
        "seq": _INT,
        "role": {"type": "string", "enum": ["user", "assistant"]},
        "text": _STR,
        "by": PERSON_REF,
        "origin": _STR,
        "ran": {"type": "string", "enum": ["local", "runner"]},
        "at": _NUM,
    },
    ("seq", "role", "text", "by"),
)
DESKTOP = _obj(
    {
        "id": _STR,
        "name": _STR,
        "capacity": _INT,
        "online": _BOOL,
        "facts": {"type": "object"},
        "created_at": _NUM,
        "last_seen_at": _NULL_NUM,
    },
    ("id", "name"),
)
COMPUTE_CHOICE = _obj(
    {
        "id": {
            "type": "string",
            "description": "What a lease names in pools: g-<group> or g-<group>-<kind>, or the"
            " desktops' pool id.",
        },
        "name": _STR,
        "static": _BOOL,
        "desktop": _BOOL,
        "group": {"type": ["object", "null"], "description": "{id, name} of its compute group."},
        "variant": {"type": ["object", "null"], "description": "{os, arch} of a split choice."},
        "runners_online": _INT,
        "capacity": _INT,
        "in_use": _INT,
        "free": _INT,
        "waiting": _INT,
        "held": _INT,
        "typical_wait_seconds": _NULL_NUM,
        "targets": {"type": "array", "items": {"type": "object"}},
        "hold": {"type": "object"},
        "requires": {"type": "object"},
        "aux": {"type": "object"},
        "idle_minutes": _INT,
    },
    ("id", "name", "free", "waiting"),
)
METRICS = _obj(
    {
        "pools": {
            "type": "array",
            "items": {
                "type": "object",
                "description": "id, name, leases by state, waiting, oldest_wait_seconds,"
                " runners by state, capacity_slots, used_slots, desired_runners and the"
                " last hour's waits.",
            },
        },
        "snapshot_stored_bytes": _INT,
        "counters": {"type": "array", "items": {"type": "object"}},
        "at": _NUM,
    },
    ("pools", "snapshot_stored_bytes", "counters", "at"),
)

COMPONENTS: dict[str, Any] = {
    "Person": PERSON,
    "Member": MEMBER,
    "Token": TOKEN,
    "Runner": RUNNER,
    "Pool": POOL,
    "ComputeGroup": COMPUTE_GROUP,
    "MemberGroup": MEMBER_GROUP,
    "MemberSecret": MEMBER_SECRET,
    "PoolToken": POOL_TOKEN,
    "Lease": LEASE,
    "LeaseExec": LEASE_EXEC,
    "MetricsToken": METRICS_TOKEN,
    "AuditEntry": AUDIT_ENTRY,
    "LocalAccount": LOCAL_ACCOUNT,
    "SettingsSection": SETTINGS_SECTION,
    "Info": INFO,
    "SetupState": SETUP_STATE,
    "Folder": FOLDER,
    "FolderSession": FOLDER_SESSION,
    "FolderEntry": FOLDER_ENTRY,
    "Desktop": DESKTOP,
    "ComputeChoice": COMPUTE_CHOICE,
    "Metrics": METRICS,
    "Error": ERROR,
}


def wrap(key: str, schema: dict[str, Any]) -> dict[str, Any]:
    """``{key: schema}`` as a response object schema."""
    return _obj({key: schema}, (key,))


def list_of(key: str, item: str) -> dict[str, Any]:
    """A whole list: one that is bounded (a member's four desktops, a pool's tokens)."""
    return wrap(key, {"type": "array", "items": ref(item)})


def paged_list_of(key: str, item: str, **extra: Any) -> dict[str, Any]:
    """One page of a list that can grow, and the cursor of the next (``api_common.paged``)."""
    return _obj(
        {
            key: {"type": "array", "items": ref(item)},
            "next_cursor": {
                "type": ["string", "null"],
                "description": "Send as cursor for the next page; null on the last.",
            },
            **extra,
        },
        (key, "next_cursor"),
    )


def _public_schema(schema: Any) -> Any:
    """``schema`` without this server's own ``x-`` markers."""
    if isinstance(schema, dict):
        return {k: _public_schema(v) for k, v in schema.items() if not k.startswith("x-")}
    if isinstance(schema, list):
        return [_public_schema(v) for v in schema]
    return schema


def _error(description: str) -> dict[str, Any]:
    return {"description": description, "content": {"application/json": {"schema": ref("Error")}}}


def _operation(route: Route) -> dict[str, Any]:
    op: dict[str, Any] = {
        "operationId": route.operation_id,
        "summary": route.summary,
        "tags": [route.tag],
    }
    if route.description:
        op["description"] = route.description
    params = [
        {"name": name, "in": "path", "required": True, "schema": _STR}
        for name in re.findall(r"\{(\w+)\}", route.path)
    ]
    params += [
        {
            "name": name,
            "in": "query",
            "required": False,
            "schema": {"type": kind},
            "description": text,
        }
        for name, kind, text in route.query
    ]
    params += [dict(p) for p in route.parameters]
    if params:
        op["parameters"] = params
    if route.body is not None:
        op["requestBody"] = {
            "required": bool(route.body.get("required")),
            "content": {"application/json": {"schema": _public_schema(route.body)}},
        }
    success: dict[str, Any] = {"description": "Success."}
    if route.response is not None:
        success["content"] = {"application/json": {"schema": copy.deepcopy(route.response)}}
    responses: dict[str, Any] = {str(route.status): success, "400": _error("Invalid request.")}
    if route.access == ACCESS_PUBLIC:
        op["security"] = []
    else:
        responses["401"] = _error("Not signed in, or the token is not valid.")
        responses["403"] = _error(
            "Not allowed: a member who may not do this, a disabled member, or a failed CSRF check."
        )
        if route.access == ACCESS_ADMIN:
            op["x-pcs-admin"] = True
        if route.session_only:
            op["security"] = [{"session": []}]
    if "{" in route.path:
        responses["404"] = _error("No such resource, or one the caller cannot see.")
    op["responses"] = responses
    op.update(route.extra)
    return op


def document(config: ServerConfig, routes: Iterable[Route]) -> dict[str, Any]:
    paths: dict[str, dict[str, Any]] = {}
    for route in routes:
        paths.setdefault(route.full_path, {})[route.method.lower()] = _operation(route)
    return {
        "openapi": OPENAPI_VERSION,
        "info": {
            "title": f"{DEFAULT_PRODUCT_NAME} Kiro Crew Server API",
            "version": "1",
            "description": (
                "Browser calls authenticate with the session cookie and send the X-PCS-CSRF "
                "header (the csrf value GET /api/v1/me returns) and a same-origin Origin on "
                "every write. Programs send Authorization: Bearer pcs_pat_... instead. "
                'Errors are {"error": {"code", "message"}, "code"}, the error object adding facts of '
                "its own where the caller can act on them. A success that names one record "
                'answers it under its kind ({"lease": ...}); a list that can grow answers one '
                "page, taking limit and cursor and answering next_cursor (null on the last "
                "page); a DELETE answers 204 with no body unless the body says something the "
                "caller needs. Times are seconds since the Unix epoch (UTC), as numbers."
            ),
        },
        "servers": [{"url": config.public_url + API_PREFIX}],
        "paths": {
            path[len(API_PREFIX) :]: ops for path, ops in sorted(paths.items(), key=lambda i: i[0])
        },
        "components": {
            "schemas": copy.deepcopy(COMPONENTS),
            "securitySchemes": {
                "session": {
                    "type": "apiKey",
                    "in": "cookie",
                    "name": session_cookie_name(config),
                    "description": "The browser session; writes also need X-PCS-CSRF.",
                },
                "token": {
                    "type": "http",
                    "scheme": "bearer",
                    "description": "A member API token, pcs_pat_...",
                },
            },
        },
        "security": [{"session": []}, {"token": []}],
    }
