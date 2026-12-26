# Route access

## Overview

An HTTP route the gateway registers can carry a label: what it does (an **action
name**, such as `widgets.reset`) and how long its request and response shape is
promised (a **tier**). This spec says where a label is recorded and how to pick its
two parts.

**Few routes are labelled yet.** The routes that were registered when the table
arrived are listed in a baseline instead. A new route must come with a label, and
the baseline may only shrink.

The comment beside an entry records who may call the route in one of two terms. "Owner dashboard only" means the owner gate (`is_owner_dashboard_request`): the dashboard owner passes, and so does an admitted Shared Crew teammate, except on the routes `shared_crew.teammate_rules.OWNER_RULES` keeps for the owner ([shared-crew § What a teammate may do](shared-crew.md#what-a-teammate-may-do)). "Machine owner only" means the host owner (`is_host_owner_dashboard_request`), and a Shared Crew teammate is refused (`test_teammate_owner_gate_docs.py`).

The labels are a record. No request reads them, and they do not decide which caller
may call a route: each route's own checks do that, unchanged. For an app token the
middleware's scope check decides first ([dashboard-token-auth](dashboard-token-auth.md)):
its app's own namespace, less an exact entry a built-in's host-grants row holds for the
owner until the owner approves it, and its approved `permissions.api` entries.

The tier names here belong to this table. They do not override the status markings of
the Crew API RFC (`docs/request-for-change/rfc-crew-api.md`) or of its OpenAPI files:
for a `/v1` route those stay the record of what is promised.

| Concern | Where |
|---|---|
| The descriptor and the route table | `kiro_crew.dashboard.route_access` |
| The test that holds registered routes against the table | `test/test_route_access_labels.py` |
| Routes that have no entry yet | `.github/route-access-baseline.txt` |
| The review rule for a new entry | `a-route-declares-its-action-and-tier` in `AUTOSDE.yaml` |
| The test that holds a Crew API route against its marks in the spec | `test/test_crew_api_status_marks.py` |

## What a label is

A label is a `RouteAccess(action, tier)`, an entry in `ROUTES` in `route_access`
keyed by `(METHOD, path pattern)`. The pattern is the route's canonical path: the path
as registered, with any regex dropped from a `{name:regex}` segment. For example, an
invented route registered as `/api/widgets/{name:.+}` is keyed as
`/api/widgets/{name}`.

Registering a GET route registers a HEAD route beside it. That HEAD route takes the
GET route's entry and needs none of its own.

A built-in app labels the in-gateway routes it registers in its own
`gateway_routes.ROUTE_ACCESS`, a dict shaped like `ROUTES`, so the core table names no
app. `route_access.builtin_labels()` reads every built-in's table, and the label test
checks the registered routes against both.

The table sits apart from route registration for two reasons. One handler can serve
two routes, so a label on the handler could not tell them apart. And registration runs
on the gateway boot path, where a label must add no work.

## Picking an action name

- Shape: `<area>.<verb>`, lower case, parts joined by dots: `widgets.read`,
  `widgets.reset`. `ACTION_NAME_RE` is the exact form.
- `<area>` is the feature a user knows, not the file the handler lives in. The
  desktop agent's ten routes live under `/api/computer-use/desktop-agent` and
  are `desktop_agent.read`, `.summon`, `.ask`, `.stop`, `.pause`, `.resume`,
  `.panel_input`, `.settings_window`, `.addressed` and `.opened`: the person knows the panel,
  not the URL prefix.
- The verb says what the handler does. A handler that writes a file, starts a job
  or changes state is not a `.read`, whatever its HTTP method.
- When the handler already passes an operation name to the audit log, reuse its
  verb.

## Picking a tier

| Tier | Constant | Promise |
|---|---|---|
| `stable` | `STABLE` | Request and response shapes only gain fields |
| `preview` | `PREVIEW` | The shape is nearly settled; small changes are possible |
| `unstable` | `UNSTABLE` | None. The shape changes whenever the dashboard needs it to |

A new route is `unstable` unless a reviewed contract says otherwise. A `stable` or
`preview` route has a contract test for its request and response. A `/v1` route's
tier must agree with what the Crew API RFC and its OpenAPI file say about that route.

## A Crew API route

A route under `/v1` that the Crew API's contract covers is also marked in the Crew API
spec, in the same change that registers it. The frozen `/v1/chat/completions` is
outside the contract and has no mark.

1. The operation is in `docs/request-for-change/assets/crew-api/crew-public.yaml`, or
   in `crew-owner.yaml` for a path under `/v1/crew/owner/`.
2. The operation carries `x-crew-status: available`. An operation without it is
   planned.
3. The operation carries `x-crew-available-to`, the callers the gateway serves the
   route to: `owner` for an Owner route and for a Public route in
   `OWNER_ONLY_PUBLIC_ROUTES` (`kiro_crew.dashboard.crew_api_auth`), or the list
   `owner`, `app` for a route that module's `APP_SERVED_ROUTES` names. Either list also
   names `teammate` for a route in `crew_api_teammate.ROUTES`, the reads a Shared Crew
   teammate is served.

```yaml
      x-crew-status: available
      x-crew-available-to: owner
```

```yaml
      x-crew-status: available
      x-crew-available-to:
      - owner
      - app
```

`test/test_crew_api_status_marks.py` reads the registered routes and those lists,
and fails when a mark and the gateway disagree: a served route with no operation or
no mark, a mark on an operation no route serves, or an `x-crew-available-to` that is
not the callers the lists name. A change that opens a served route to apps changes
`x-crew-available-to` in the same change.

An available operation whose spec describes more than the gateway serves also carries
`x-crew-not-served-yet`. Today forty operations carry it: `POST /v1/responses`, which the
test below checks in full, and `GET /v1/models`, for its response headers, which the
same test file checks; `GET /v1/responses/{response_id}` and its `input_items`, for
their response headers, which `test/test_crew_api_response_reads.py` checks;
`POST /v1/responses/{response_id}/cancel`, for its headers, which
`test/test_crew_api_response_cancel.py` checks;
`POST /v1/conversations` and `GET /v1/conversations/{conversation_id}`, for their
headers, which `test/test_crew_api_conversations.py` checks; the other four
conversation operations (the list, the history, the update and the delete), for
their headers, which `test/test_crew_api_conversation_routes.py` checks;
`GET /v1/crew/events`, for its headers, which `test/test_crew_api_events.py`
checks; `GET /v1/crew/approvals` and `GET /v1/crew/approvals/{approval_id}`,
for their headers, which `test/test_crew_api_public_approvals.py` checks; and
`GET /v1/crew/bots/{bot_id}/goals` and `GET /v1/crew/bots/{bot_id}/reports`, for
their headers, which `test/test_crew_api_bot_goals.py` checks; and
`POST /v1/crew/knowledge/search`, for its headers (also for `Idempotency-Key`, which it
does not act on), which `test/test_crew_api_knowledge.py` checks; and
`POST /v1/crew/notifications`, for its response headers, which
`test/test_crew_api_notifications.py` checks; `POST /v1/files` and
`DELETE /v1/files/{file_id}`, for their response headers, which
`test/test_crew_api_files.py` checks; the four workflow run operations
(the list, the start, the read and the cancel), for their response headers (the cancel
also for `Idempotency-Key`, which it does not act on), which
`test/test_crew_api_workflows.py` checks; `POST /v1/crew/memory/recall`, for
its headers (also for `Idempotency-Key`, which it does not act on), which
`test/test_crew_api_memory.py` checks;
and the five schedule operations
(`GET` and `POST /v1/crew/schedules`, `PATCH` and `DELETE` of one schedule and its
`/run`), for their response headers, which `test/test_crew_api_schedules.py` checks. Each check
sends the request as the owner; none sends one with an app credential. Ten more
carry the mark for their response headers and no test checks it: `POST /v1/crew/bots/{bot_id}/wake`,
`GET /v1/crew/chats`,
the three artifact operations (`POST /v1/crew/artifacts`, `GET /v1/crew/artifacts` and
`GET /v1/crew/artifacts/{artifact_id}`), `PATCH` and `DELETE` of one artifact and its
`/versions`, and `GET` and `POST` of its `/comments`. No test
compares the other available operations with their handlers field by field.

```yaml
      x-crew-not-served-yet:
        request-body:
        - background
        - tool_choice=none
        request-headers:
        - Idempotency-Key
        response-headers:
        - X-Crew-Quota-Limit
```

- `request-body` names the request fields the route answers
  `422 capability_unavailable`, each by its path in the request body: a field
  (`background`), one value of a field (`tool_choice=none`), or a field of an array
  item (`input[].content[].type=input_image`). A name covers every path under it.
- `request-headers` names the request headers the route does not act on.
- `response-headers` names the response headers the route does not send.
- Each list is sorted.

`test/test_crew_api_not_served_yet.py` builds one request per field and variant from
the request schema in the spec, sends each to the route, and fails when a field the
mark names is served or a field it does not name is refused
`422 capability_unavailable`. A change that makes `POST /v1/responses` serve a field
takes its name out of `x-crew-not-served-yet` in the same change; a change that makes
it refuse one adds the name. The test's failure names the path to add or remove.

The reference pages under `docs/reference/crew-api/` are generated from the spec. A
change to either spec file regenerates them in the same change:

```bash
python scripts/generate_crew_api_reference.py
```

`test/test_crew_api_reference.py` fails while a committed page differs from what the
spec renders.

## The baseline

`.github/route-access-baseline.txt` lists the routes that had no entry when the
table arrived, one `<METHOD> <path pattern>` per line, sorted by path and then by
method. A HEAD route beside a GET route of the same path has no line.

The baseline only shrinks:

- A new route gets an entry in `ROUTES`. Adding a baseline line for it is a
  review finding (`a-ratchet-may-only-tighten` lists the file).
- A listed route that gains an entry loses its line in the same change;
  `test_a_labelled_route_has_no_baseline_row` fails otherwise.
- A listed route that is removed loses its line too.
- A change that generates a snapshot like this one from the live route table
  regenerates it on current `main` right before it merges. A baseline built at an
  older base misses the routes that landed in between, and they are then in
  neither the table nor the baseline, which turns `main` red
  ([Merge-safe ratchets and counts](../common/testing-conventions.md#merge-safe-ratchets-and-counts)).

## What the test checks

`test/test_route_access_labels.py` builds the gateway's route table the way
`test_dashboard_route_table.py` does and fails when:

- a registered route has neither an entry nor a baseline line;
- an entry names no registered route (a typo, or a route that moved);
- a baseline line names a route that has an entry;
- the baseline is unsorted, repeats a line or holds a malformed one;
- an entry's action name does not match `ACTION_NAME_RE`, or its tier is not one of
  the three.

The test sees the routes a default startup registers. A route an installed app
registers at run time, or one registered only in development mode, is not in that
table. Nor is a route that a distribution adds through
`DashboardContributor.contribute_routes`: the rule covers the routes core registers,
so such a route needs no label and has no baseline line.

## Worked example

This example is invented: there is no "widgets" feature and no such route. It shows
a change that adds a read route and a write route.

```python
# kiro_crew/dashboard/routes/widgets.py
app.router.add_get("/api/widgets", handlers.api_widgets_list)
app.router.add_post("/api/widgets/{widget_id}/reset", handlers.api_widget_reset)

# kiro_crew/dashboard/route_access.py, in ROUTES
("GET", "/api/widgets"): RouteAccess("widgets.read", UNSTABLE),
("POST", "/api/widgets/{widget_id}/reset"): RouteAccess("widgets.reset", UNSTABLE),
```

## Checklist

- [ ] Each new route has a `RouteAccess` entry; the baseline did not grow.
- [ ] The action name says what the handler does; a GET that writes is not a `.read`.
- [ ] The tier is `unstable` unless a contract was reviewed and a contract test is in
      the change.
- [ ] A baselined route that gained an entry, or was removed, lost its baseline line.
- [ ] A new Crew API route has its operation in the spec, marked
      `x-crew-status: available` and `x-crew-available-to`.
