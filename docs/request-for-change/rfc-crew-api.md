---
title: Crew API — a stable, versioned HTTP API for clients of the Kiro Crew gateway
summary: "Accepted by a maintainer on 2026-11-14, with Q7 decided (the Owner Bot roster is `GET /v1/crew/owner/bots`). That roster route is built by [#34104](https://github.com/kirodotdev/KiroCrew/pull/34104) (`src/kiro_crew/dashboard/routes/crew_api.py`), and [#39564](https://github.com/kirodotdev/KiroCrew/pull/39564) adds local authorization for apps on this machine (`/oauth/authorize`, `/oauth/token`, `/oauth/revoke` and the metadata route in `dashboard/routes/local_authorization.py`; no `/v1` route accepts its token yet, re-audited at `c157748343`). [#39574](https://github.com/kirodotdev/KiroCrew/pull/39574) adds the bearer credential on `/v1/` paths other than `POST /v1/chat/completions` (`src/kiro_crew/dashboard/crew_api_auth.py`) and `GET /v1/models` for the owner. Main also serves `POST /v1/responses`, the Owner grant-request, grant and approval routes under `/v1/crew/owner/` (`dashboard/routes/crew_api.py`, `register`), and the `dashboard.entry_port` loopback port for a reverse proxy (`dashboard/entry_gate.py`); the RFC changes no code. Before those, at `4e605b0d2b`: the only versioned route is `POST /v1/chat/completions` (`src/kiro_crew/dashboard/routes/sessions.py`), which flattens history and reports zero usage (`src/kiro_crew/dashboard/openai_compat.py`); there is no `/v1/models`, and every other route is an unversioned `/api/*` dashboard route. The OpenAPI drafts are in [assets/crew-api/](assets/crew-api/crew-public.yaml)."
status: partial
author: headless-crew (crewmate), with kirocrew-worker
created: 2026-10-31
last-audited: 2026-11-20
audited-at: c157748343
doc-pr:
implementation-prs: [34104, 39564, 39921, 39962, 39574]
tracking-issues: []
supersedes: []
superseded-by: []
---

# RFC: Crew API

- Status: partial. A maintainer accepted the design on 2026-11-14, with open question Q7 decided. The first Owner-tier route is built: [#34104](https://github.com/kirodotdev/KiroCrew/pull/34104) serves `GET /v1/crew/owner/bots` (`src/kiro_crew/dashboard/routes/crew_api.py`), the twin of `GET /api/members`. [#39564](https://github.com/kirodotdev/KiroCrew/pull/39564), merged 2026-11-20, adds phase 1's local authorization: the four routes `/.well-known/oauth-authorization-server`, `/oauth/authorize`, `/oauth/token` and `/oauth/revoke` (`src/kiro_crew/dashboard/routes/local_authorization.py`), and one `/v1` route serves the token: a valid one sent from this machine reaches `GET /v1/models` and is answered 403 on every other Crew API path, by the route's row in the scope table (`crew_api_auth.judge_app_credential`). [#39574](https://github.com/kirodotdev/KiroCrew/pull/39574) makes a `/v1/` path other than `POST /v1/chat/completions` take its credential from `Authorization: Bearer` and refuse `?token=` (`src/kiro_crew/dashboard/crew_api_auth.py`), and serves `GET /v1/models` for the owner and for a local app credential. An app credential is listed the Bots its grant may run a turn with, and none without `bots:chat`; its list comes only from the grant, without reading the owner's catalog. `GET /v1/crew/info` and `GET /v1/crew/capabilities` are served for the owner and for a local app credential (`src/kiro_crew/dashboard/crew_api_instance.py`): `info` answers the instance id, `form` `local` and the API version, the same to both, and `capabilities` reports every feature `false`, text input for each agent and the input size limit. An app credential's `agents` holds only what its grant can use, the same Bots, and no caller gets a `quota`: quota is not built. `POST /v1/responses` is served for the machine owner and, with a Bot of its grant as `model`, for a local app credential that holds `responses:write` and `bots:chat` (`src/kiro_crew/dashboard/crew_api_responses.py`, `src/kiro_crew/dashboard/crew_api_grant_turn.py`): one turn in a conversation, answered as JSON or, with `stream: true`, as the stream events of the subset. A stopped turn ends its stream with `response.incomplete`, and the `Response` inside it carries `status: cancelled`, the status the JSON answer gives. Every other field of [the Responses subset](#33-the-responses-subset) that needs more than that (`background`, tools, the phase 2 fields) answers 422 `capability_unavailable`, and a turn that fair admission refuses is answered 200 with `status: failed`. `GET /v1/crew/owner/grants` is served for the machine owner (`src/kiro_crew/dashboard/crew_api_grant_requests.py`): it lists the grants made through local authorization. The same module serves the rest of the grant routes for the machine owner: `GET /v1/crew/owner/grant-requests`, `GET /v1/crew/owner/grant-requests/{request_id}`, `POST /v1/crew/owner/grant-requests/{request_id}/decision` and `DELETE /v1/crew/owner/grants/{grant_id}`. It also serves `PATCH /v1/crew/owner/grants/{grant_id}`, for `status: paused` and for removing Bots, and `POST /v1/crew/owner/grants/{grant_id}/resume`: while a grant is paused, every operation that serves its app credential answers 403 `grant_paused`, except `GET /v1/crew/grant`. What a pause does to tokens, running turns and the grant's clocks is written in the OpenAPI as pause amendments, 2026-12-04, that are proposed. The update's `quota`, `wake_limits`, `monitor` and `notify_per_hour` are not built. The three tool-approval routes are served for the machine owner too (`src/kiro_crew/dashboard/crew_api_approvals.py`): `GET /v1/crew/owner/approvals`, `GET /v1/crew/owner/approvals/{approval_id}` and `POST /v1/crew/owner/approvals/{approval_id}/decision`. `GET /v1/responses/{id}` and `GET /v1/responses/{id}/input_items` are served for the machine owner (`src/kiro_crew/dashboard/crew_api_response_reads.py`): a turn that ended is kept 30 days (`src/kiro_crew/dashboard/crew_api_response_records.py`) and read back as the `Response` it was answered with; `?stream=true` sends the stream events of a turn that was streamed again, and for a turn answered as JSON events made from that `Response`; a turn whose reply text or whose request text is larger than 1 MiB is not kept; a turn still running reads `in_progress`, and the rest of its stream cannot be followed; the retention setting is not built. Where these two routes differ from the contract's text, the difference is written in the OpenAPI as an amendment that a maintainer accepted on 2026-12-02. The two routes also serve a local app credential: one that holds `conversations:read` or `responses:write` reads a turn, and one that holds `conversations:read` reads its input items. Either reads only the turns its own grant started, and any other turn, the owner's included, is 404 `not_found`; that this is narrower than [the Public endpoints](#31-the-public-endpoints) allow `conversations:read` is written in the OpenAPI as amendments, 2026-12-08, that are proposed. `GET /v1/crew/grant` is served to an app credential from local authorization (`src/kiro_crew/dashboard/crew_api_grant_self.py`): it reads its own grant's scopes and Bots, and the owner's own credential gets 404. `status` is `active` or `paused`; throttle, entitlements and quota are not built. The token of a revoked grant is answered 401 `token_revoked` while the token is in date and the grant's record is kept. `GET /v1/crew/bots` is served (`src/kiro_crew/dashboard/crew_api_bots.py`): an app credential that holds `bots:read` or `bots:chat` lists the Bots of its own grant, and the machine owner lists every Bot, both paged with `after` and `limit`. `GET /v1/crew/bots/{bot_id}/goals` and `GET /v1/crew/bots/{bot_id}/reports` are served (`src/kiro_crew/dashboard/crew_api_bot_goals.py`) for the machine owner and for an app credential that holds `bots:read`, which reads a Bot of its own grant and gets 404 for any other. `id` is the Bot's name, `avatar_url` is always null, `created_by_app` is left out, and `status` is `busy` while a turn runs in the Bot's own thread or a dashboard turn runs as the Bot: a `POST /v1/responses` or `POST /v1/chat/completions` turn with the Bot as `model`, a dashboard chat on the Bot, a session another session sends a message to, a task review. A scheduled run counts when the job runs one agent and selected the Bot as a member, also for a Bot that owns its own agent file and so runs its schedule on its worker. A webhook turn counts when it runs the agent its registration holds. An agent sequence, a job made from a worker session and a webhook request that names another agent read `idle`. A channel turn counts when its session's execution record is a member selection of the Bot, its session was started as that Bot and the turn asked for it; a subagent run, a workflow or task step and a Bot's worker session are not turns of the Bot. A grant keeps the member id of each Bot the owner gave, and an app is listed a Bot only while that Bot still holds it. A Bot with no member id is not listed to an app. On a new install the default agent has none, so it is not listed; `mate` and a Bot made in the dashboard or with the CLI have one and are listed. A Bot made later under the same name gets a new member id and is not listed; one made from the memory store the deleted Bot left behind holds that Bot's member id and is listed. The Bots of a grant made before this was kept are not listed to an app. `POST /v1/crew/artifacts`, `GET /v1/crew/artifacts` and `GET /v1/crew/artifacts/{artifact_id}` are served (`src/kiro_crew/dashboard/crew_api_artifacts.py`) for the machine owner and for an app credential that holds `artifacts:write` to create or `artifacts:read` to list and read: the artifact is saved into the user's own library, an app lists and reads only the artifacts its own grant created and gets 404 for any other, and an app creates `text` and `json` only. `PATCH` and `DELETE /v1/crew/artifacts/{artifact_id}` and `GET /v1/crew/artifacts/{artifact_id}/versions` are served on the same terms (`src/kiro_crew/dashboard/crew_api_artifact_changes.py`): an app changes only an artifact of its own grant whose kind is `text` or `json`, deletes one with its versions and comments, and a published artifact is 409 and stays. `GET` and `POST /v1/crew/artifacts/{artifact_id}/comments` are served on the same terms (`src/kiro_crew/dashboard/crew_api_artifact_comments.py`): an app reads, on an artifact of its own grant, its own comments and the ones the user and agents wrote there, and adds one, which is stored under its grant and the author `app`, is labelled in the dashboard as from an app, is never sent to a chat as the user's feedback, and cannot resolve a thread. Where these routes differ from the contract's text, the difference is written in the OpenAPI as amendments that a maintainer accepted on 2026-12-03. The six conversation operations are served for the machine owner and for a local app credential (`src/kiro_crew/dashboard/crew_api_conversations.py`, `src/kiro_crew/dashboard/crew_api_conversation_lists.py`): `POST /v1/conversations`, `GET /v1/conversations`, and the `GET`, `POST` and `DELETE` of `/v1/conversations/{id}` and `GET /v1/conversations/{id}/items`. An app credential that holds `responses:write` creates, updates and deletes, and one that holds `conversations:read` lists and reads; it reaches only the conversations its own grant made, here or by a turn that started one, and any other conversation, the owner's included, is 404 `not_found`. While an app's grant keeps 1,000 conversations with no turn in them, `POST /v1/conversations` is 403 `conversation_limit_reached` and writes nothing; the conversations its turns start are not limited, and neither are the machine owner's. This is written in the OpenAPI as an amendment, 2026-12-09, that a maintainer decided on [#49367](https://github.com/kirodotdev/KiroCrew/issues/49367). Deleting a conversation deletes the stored responses of its turns, and is 409 `response_in_progress` while a turn runs in it. What the list holds and how it is ordered, what the history holds (a turn that did not complete included, its items `incomplete`), that an update replaces the metadata whole and does not renew retention, and what a delete removes are written in the OpenAPI as amendments, 2026-11-26, that a maintainer accepted on 2026-12-02. `POST /v1/responses` runs its turn in the conversation `conversation` names, in the one the turn `previous_response_id` names ran in, or in a new one; a conversation runs one turn at a time, and the `Response` names its conversation. A conversation is a record of its turns and is not a dashboard chat. Until the last slice of the work that 10.3 item 1 describes offers `chats:write`, no grant can get it, so that item takes effect only then; `turns.unattended` stays an installed App's only, as 10.3 item 2 says (amendment, 2026-12-31, accepted by maintainer buluoray on 2026-12-31, as recorded in https://github.com/kirodotdev/KiroCrew/pull/63411#issuecomment-8273555400). `crew.latest_seq` and `needs_approval` are not reported. `conversation.created` and `conversation.deleted` are sent on the owner's instance stream. `GET /v1/crew/events` is served for the machine owner, and for a local app credential that holds `conversations:read` and reads a conversation its own grant opened (any other is `404 not_found`), as the conversation stream in paged JSON, with `since`, `limit` and `wait` (`src/kiro_crew/dashboard/crew_api_events.py`, `src/kiro_crew/dashboard/crew_api_event_records.py`): it holds `turn.started`, `message.created` and `turn.completed` for the turns `POST /v1/responses` runs in the conversation, and `approval.requested` and `approval.decided` for the tool approvals those turns wait on: such an approval gets its `apr_` id when it is raised, not when an Owner approval route first lists it. With `Accept: text/event-stream` it answers the same stream as Server-Sent Events, resumed from `Last-Event-ID` or `since`, to the same callers; an app credential is checked again while its stream or its `wait` is open, and each caller's streams and waits are counted on their own (`src/kiro_crew/dashboard/crew_api_events.py`, `src/kiro_crew/dashboard/crew_api_event_sse.py`); how the stream starts, ends and is counted is written in the OpenAPI as amendments, 2026-12-04, that are proposed. Without `conversation` it answers the instance stream, in both forms: to the machine owner, `conversation.created`, `conversation.deleted`, `grant.revoked`, `chat.created`, `chat.updated`, `chat.closed`, `chat.turn.started`, `chat.turn.completed` and the end of each wake the owner sent, numbered for the owner; to an app credential whose grant holds `chats:list`, its own grant's stream, numbered for that grant, with `chat.created`, `chat.updated`, `chat.closed`, `chat.turn.started` and `chat.turn.completed` for the chats `GET /v1/crew/chats` lists to it (`src/kiro_crew/dashboard/crew_api_chat_list_events.py`, `src/kiro_crew/dashboard/crew_api_chat_turn_events.py`), and `bot.turn.completed` for the turns its wakes ran, as the chat turn event delivery amendment, 2026-12-11, accepted by maintainer rayrayxu on 2026-12-12, says; an app's own chat, once a grant can hold `chats:write`, sends none of these five events on any stream (amendment, 2026-12-31, accepted by maintainer buluoray on 2026-12-31, as recorded in https://github.com/kirodotdev/KiroCrew/pull/63411#issuecomment-8273555400); what it holds and how it is kept is written in the OpenAPI as instance stream amendments, 2026-12-04, that are proposed. The other instance events on an app's stream, the other event types, the retention setting and the instance ceiling on streams are not built. `POST /v1/responses/{response_id}/cancel` is served for the machine owner and for a local app credential that holds `responses:write` (`src/kiro_crew/dashboard/crew_api_response_cancel.py`): it stops a running turn and answers its `Response`, and a tool approval the turn was waiting on reads `expired` with reason `turn_cancelled`. Each caller stops only the turns it started: an app the turns of its own grant, and any other turn, the owner's included, is 404 `not_found` and runs on. What it answers when the turn has not ended within the stop limit (200 `in_progress`), what a turn that ended by itself meanwhile reads, that a turn that is not kept cannot be cancelled (404), and that `Idempotency-Key` and the body are not read are written in the OpenAPI as amendments, 2026-12-01, that a maintainer accepted on 2026-12-02. `GET /v1/crew/approvals` and `GET /v1/crew/approvals/{approval_id}` are served for the machine owner and for a local app credential that holds `conversations:read`, read only (`src/kiro_crew/dashboard/crew_api_public_approvals.py`): they list and read the tool approvals of the turns that run in a conversation of this API. Each caller reads the approvals of its own turns: an app those of the turns its own grant started, with `answerable_by_you` false, without `reason`, and with `tool` only when the engine named the tool itself, and any other approval, a grant's to the owner included, is not listed and is 404 `not_found`. Which approvals they hold, that an approval from before a gateway restart is read from the Owner routes alone, what `answerable_by_you` means, that `expires_at` and `approval_url` are not given, and that `decided_by` holds `kind` alone are written in the OpenAPI as amendments, 2026-12-01, that a maintainer accepted on 2026-12-02. How a conversation's `seq` is counted, that its events are kept and deleted with it, when `message.created` is sent, what `approval.requested` and `approval.decided` carry (`approval_id` and no `tool` or `reason`; `state`, and `expired_reason` for an expired one), what a reader is told when an event could not be stored (410 `resync_required`), and that at most 10 requests wait at once are written in the OpenAPI as amendments, 2026-11-27, that a maintainer accepted on 2026-12-02, except item (4), which stays proposed. How a later turn is given the earlier ones, how large a conversation can grow (100 KiB of text, the limit one request's input already has) and how long it and the turns that ran in it are kept (30 days after its latest turn, the retention a stored response already has) are written in the OpenAPI as amendments, 2026-11-26, that a maintainer accepted on 2026-12-02. The `bots:chat` amendment, 2026-12-02 (what the scope allows, the grant's memory setting, the reason a delegated credential cannot answer an approval, the residual risk and Q12), was accepted by maintainer buluoray on 2026-12-02, as recorded in [#45825](https://github.com/kirodotdev/KiroCrew/issues/45825). Of it, this is built: a local app credential whose grant holds `bots:chat` runs a turn with a Bot of its grant on `POST /v1/responses`; that turn takes none of the gateway's auto-approvals and starts only on an engine that asks the gateway about every tool call; the grant keeps the memory setting the owner chose (`read`, `read_write` or `none`), the Owner API shows it, and the turn's session runs in the mode it names. `kirocrew grants requests`, `show`, `approve` and `deny` reach the grant-request Owner routes from a terminal on the gateway's machine (`src/kiro_crew/cli_grants.py`): the owner lists the waiting requests and answers one with no dashboard open, and an approval asks the owner to type the request's `user_code`. `kirocrew grants list`, `pause`, `resume` and `revoke` reach the grant Owner routes from the same terminal (`src/kiro_crew/cli_grants_held.py`): the owner lists the grants apps hold and pauses, resumes or revokes one. Not built: a credential issued to a third party's product (every local grant is treated as issued on the user's own machine), the read-only-tools rule for such a credential, and a list of the Bot's tools at consent. `POST /v1/responses`, `POST /v1/conversations`, `POST /v1/conversations/{conversation_id}`, `POST /v1/crew/artifacts` and `POST /v1/crew/artifacts/{artifact_id}/comments` read `Idempotency-Key` (`src/kiro_crew/dashboard/crew_api_idempotency.py`): a retry with the same key and the same body answers the first result and does not run again, and the same key with another body is 422 `idempotency_key_reused`. How the keys of the owner and of each grant are kept apart, what a key may hold, what is kept and for how long, what a retry gets while the first request runs (409 `idempotency_key_in_use`) and once a turn is no longer kept (404 `idempotency_result_gone`), and the limits are written in the OpenAPI as amendments, 2026-12-03, proposed. `GET /v1/crew/chats` is served (`src/kiro_crew/dashboard/crew_api_chats.py`, rows from `src/kiro_crew/dashboard/crew_api_chat_rows.py`) for the machine owner and for an app credential that holds `chats:list`: this Kiro Crew's own live chats as metadata, newest first, paged with `after` and `limit`; what it lists and how it is consented to is written in [the Public endpoints](#31-the-public-endpoints) as the chat list amendment, 2026-12-06, and its paging as the chat list paging amendment, 2026-12-08, and in the OpenAPI as the chat list amendments, 2026-12-06 and 2026-12-08; all are proposed. `GET /v1/crew/chats/{chat_id}/items` is served for the machine owner alone (`src/kiro_crew/dashboard/crew_api_chat_items.py`): the messages and tool calls of a chat the chat list lists, as `message` and `mcp_call` items, redacted as the dashboard sends them, with a running turn's own rows left out until it ends, as the chat items amendments, 2026-12-15 and 2026-12-16, in the OpenAPI say, and each item carries its row's time and, for a tool call, the call's id, as the chat items amendment, 2026-12-17, says, and the machine owner's own dashboard session gets the texts redacted as the dashboard redacts them for the owner, following the owner's redaction setting, while every other caller gets them redacted in full, as item (8) of that amendment says; they are proposed. The grant's crew range and connected crews are not built. One grant makes at most 600 requests a minute (`src/kiro_crew/dashboard/crew_api_auth.py`), as the request limit amendment in section 4.3, 2026-12-18, says; it is proposed. The owner lowers one grant's number with `rate_limit_per_minute` on `PATCH /v1/crew/owner/grants/{grant_id}` (`src/kiro_crew/dashboard/crew_api_grant_changes.py`), and `GET /v1/crew/grant` and `GET /v1/crew/owner/grants` show it. `POST /v1/crew/github/commands/{command_id}` is served to the credential of an installed App's grant that holds `github:run` and `github.run`, behind the `installed_app_crew_api` feature preview (`src/kiro_crew/dashboard/crew_api_github_commands.py`): it runs one command of the gateway's fixed `gh` catalog that the App's manifest declares and the owner approved, with the checks `ctx.github_cli` makes, and answers the exit code and the redacted output; its request, answer and errors are written in the OpenAPI as amendments, 2026-12-12, that maintainer buluoray accepted on 2026-12-16, as recorded in https://github.com/kirodotdev/KiroCrew/pull/52595#issuecomment-7778219111. `POST /v1/crew/bots` is served to the credential of an installed App's grant that holds `bots:create` and `bots.create`, behind the same preview (`src/kiro_crew/dashboard/crew_api_bot_create.py`): it makes a Bot from one of the App's own agents with `ctx.members.create`, the App's install being the consent, and the Bot joins the grant's Bots; how this differs from the manifest templates, model tier and per-grant cap above is written in the OpenAPI as amendments, 2026-12-21, accepted by maintainer Bolin Chen on 2026-12-22, as recorded in https://github.com/kirodotdev/KiroCrew/pull/56721#issuecomment-7940580569. A turn of an installed App's grant that holds `turns.unattended` runs a call to a tool the owner approved for that App without asking, behind the same preview (`src/kiro_crew/dashboard/crew_api_unattended.py`); every other call waits for the owner. `POST /v1/crew/bots/{bot_id}/wake` is served (`src/kiro_crew/dashboard/crew_api_bot_wake.py`): it wakes a Bot of the range of a grant that holds `bots:wake` with a body of `{"ref"}` alone, and the machine owner wakes any Bot; the turn runs on a session of its own in which every tool call waits for the owner, and its end is one `bot.turn.completed` event on the caller's instance stream. `GET /v1/crew/events?chat=` is served for the machine owner (`src/kiro_crew/dashboard/crew_api_chat_events.py`, records in `src/kiro_crew/dashboard/crew_api_chat_event_records.py`): the stream of one dashboard chat the chat list shows, started on its first open, with its turns' starts and ends, tool calls, plan updates and approvals as ids and state words, written where the dashboard is sent the frames of the same facts; what it holds is written in the OpenAPI as the chat event stream amendment, 2026-12-15, proposed. The rest is not built. This document changes no code. `GET /v1/crew/chats/{chat_id}/stream` is served for the machine owner (`src/kiro_crew/dashboard/crew_api_chat_stream.py`, `src/kiro_crew/dashboard/crew_api_chat_stream_route.py`): the running turn of a chat the list shows, as the stream events of the subset, with nothing stored; what it sends and how a reader resumes is written in the OpenAPI as an amendment, 2026-12-15, that is proposed, and that it carries the turn's tool calls and approvals as `mcp_call` and `mcp_approval_request` items as an amendment, 2026-12-17, also proposed.
  `POST /v1/crew/knowledge/search` is served (`src/kiro_crew/dashboard/crew_api_knowledge.py`) for the machine owner and for an app credential that holds the entitlement `knowledge.read` and the scope `knowledge:read`: it searches the knowledge library the dashboard searches, archived items left out, and answers each row's title, a redacted snippet, its score and its source id; the query is never logged. Its answer and errors are written in the OpenAPI as an amendment, 2026-12-14, that is proposed. `POST /v1/crew/notifications` is served (`src/kiro_crew/dashboard/crew_api_notifications.py`) for the machine owner and for an app credential that holds the entitlement `notifications.send` and the scope `notifications:send`: the note goes to the dashboard bell only, on the channel `system.crew_api`, labelled with the app name the owner saw at consent; a grant sends at most 10 an hour, since `notify_per_hour` is not served yet. Its answer and errors are written in the OpenAPI as an amendment, 2026-12-15, that is proposed. The five schedule operations are served (`src/kiro_crew/dashboard/crew_api_schedules.py`, runs in `src/kiro_crew/dashboard/crew_api_schedule_runs.py`) for the machine owner and for an app credential that holds the entitlement `schedules.manage` and the scope `schedules:manage`: `GET` and `POST /v1/crew/schedules`, `PATCH` and `DELETE /v1/crew/schedules/{schedule_id}` and `POST /v1/crew/schedules/{schedule_id}/run`. A schedule is a job of the gateway's cron store, which the Schedule page shows, and each caller reaches only its own. Each run is one `POST /v1/responses` turn for the caller it was made for, kept as a `Response`; an app's model is a Bot of its grant, judged again at every run. A grant keeps at most 20 schedules, a revoke deletes them, and `skipped_quota` and the quota headers are not served. This is written in the OpenAPI as an amendment, 2026-12-16, that is proposed. `POST /v1/files` and `DELETE /v1/files/{file_id}` are served (`src/kiro_crew/dashboard/crew_api_files.py`, records in `src/kiro_crew/dashboard/crew_api_file_records.py`) for the machine owner and for an app credential that holds `responses:write`: an image (png, jpeg, webp or gif, by its bytes) of at most 10 MiB or a UTF-8 text file (txt, md, csv or json) of at most 100 KiB is kept 30 days for its uploader alone, and a grant keeps at most 512 MiB, each file counting at least 64 KiB. A turn of `POST /v1/responses` reads a text file the caller uploaded through an `input_file` part: the agent gets its name and its text, and the stored response keeps only the `[file: <file_id>]` line, never the file's name or text; `input_image` stays 422. What an `input_file` part takes and answers is written in the OpenAPI as an amendment, 2026-12-16, that is proposed. What it accepts, who may use and delete a file, and when a revoked grant's files go are written in the OpenAPI as an amendment, 2026-12-16, that is proposed. `POST /v1/crew/memory/recall` is served (`src/kiro_crew/dashboard/crew_api_memory.py`) for the machine owner and for an app credential that holds the entitlements `memory.read` and `memory.global`, the scope `memory:read` and the grant's `memory_global` switch, which the owner turns on in the decision (`memory_global: true`) and which is never on by default: it runs the dashboard's recall on Global memory alone and answers its facts and episodes, each row's redacted text, its kind as `source` and its score; lessons, memory files and a memory provider's rows are left out, and the query is never logged. Local authorization now lets an app ask for `memory.global`. Its answer, errors and the decision field are written in the OpenAPI as an amendment, 2026-12-16, that is proposed.
- Machine-readable contract: the OpenAPI 3.1 drafts in [`assets/crew-api/`](assets/crew-api/crew-public.yaml):
  `crew-public.yaml` (the Public tier), `crew-owner.yaml` (the Owner tier) and `components.yaml`
  (shared schemas). Both `openapi-spec-validator` and `@redocly/cli lint` pass on them with the
  bundled `redocly.yaml`.
- Size: the drafts define 59 operations in full. 48 are Public and 11 are new Owner operations.
  One more Owner route wraps an existing route and is not counted in the 59. The count is a
  proposal: these drafts still have to be merged, operation by operation, with a second draft of
  this API, which is not in this repository, into one specification.

## Motivation

Kiro Crew needs a stable, versioned HTTP API that clients other than the built-in dashboard can rely on.

## Goals

1. One versioned API contract that apps can build on, compatible across gateway upgrades.
2. An app acts only within the scopes its credential carries, and only on what it created.
3. An app can never answer an approval. Approvals stay with the person.
4. An existing OpenAI Responses client works by changing its base URL.

## Non-goals

- Implementation. This RFC defines the contract only.
- How credentials are issued, refreshed or revoked, and how a request reaches the gateway. The
  contract only names the two issuers a delegated credential can have (see
  [Authentication](#1-authentication)).
- How the gateway decides when to rate limit, throttle or pause an app. The API only defines the
  error codes it returns.
- Freezing the dashboard's own `/api/*` routes. They stay Internal. An installed App's use of
  them moves to this contract as [Installed Apps](#10-installed-apps) says (amendment,
  2026-12-10; accepted by a maintainer on 2026-12-10, as recorded in
  [#50485](https://github.com/kirodotdev/KiroCrew/pull/50485)).

## Design

### 1. Authentication

Requests carry a bearer credential. Each credential carries two things:

- **Scopes**: what the user granted this app.
- **Entitlements**: what Kiro allows this app to ask for. An entitlement is a second gate beside
  the scope: some scopes can be requested only by an app that holds the matching entitlement
  (see [Scopes and entitlements](#32-scopes-and-entitlements)).

Three credential kinds appear in the contract:

| Credential | Represents | Can do |
|---|---|---|
| Delegated credential | An app acting for the user, under one **grant** | Only what its scopes allow, and only on resources created under its grant |
| The user's own credential | The user (a first-party sign-in) | Everything, including the Owner tier |
| Embed credential | The user, bound to one conversation, short-lived | One thing only: answer approvals in that conversation (see [Approvals](#6-approvals)) |

Accepted amendment, 2026-12-22, a fourth kind: the owner's **remote credential**
(`owner_remote`), for a program of the owner's own on another machine. It reaches a fixed
list of routes by scope through the entry port, and nothing else; see
[Remote owner credential](#remote-owner-credential).

A delegated credential has two issuers, and both put the same claims in the token:

1. The Kiro authorization service, for an app that reaches the user's Kiro Crew from another
   machine.
2. **Local authorization**, for a client on the same machine: it runs authorization code + PKCE
   against the local gateway with a loopback redirect, and the gateway signs the token with a
   local key. This is an official phase 1 path, not a development shortcut. A grant from local
   authorization holds an entitlement only when the app asked for it with the `entitlements`
   parameter of `GET /oauth/authorize` and the owner gave it in the decision on that request
   (proposed amendment, 2026-12-07).

### 2. Three tiers

| Tier | Caller | In the SDK | Promise |
|---|---|---|---|
| Public | Apps holding a delegated credential | Yes: `@kiro/crew`, `@kiro/crew/ui` | Versioned; inside `/v1` the server only adds and never refuses a client for an old minor version |
| Owner | The user's own clients: dashboard, control panel, official app, CLI | Yes: `@kiro/crew/owner` | Versioned; every endpoint is under `/v1/crew/owner/`; marked experimental, may change faster (see [Versioning](#9-versioning-and-compatibility)) |
| Internal | The gateway itself, MCP servers, agent harnesses, dashboard pages | No | None |

Rules:

1. **One tier per endpoint.** Existing `/api/*` routes default to Internal. A route moves up to Owner
   only with a written reason.
2. **A delegated credential or an embed credential calling any non-Public endpoint gets 403
   `owner_only`**, before the handler runs, whatever its scopes. It is kept apart from
   `insufficient_scope`: a missing scope is something the user can grant on the consent page, and
   Owner access is something a third-party app can never get.
3. **Check order.** Identify the credential kind, then the tier, then the binding (instance, grant
   and resource ownership), then the entitlement, then the scope. This runs before any handler's own
   owner check (`src/kiro_crew/dashboard/handlers/_shared_access.py`), so a delegated credential
   never reaches one.
4. **Internal never enters the SDK** and is not documented as a contract.
5. **The Owner tier is for the owner only.** A dashboard session that is not the owner's, such as a
   Shared Crew teammate's, gets 403 `owner_only` like a delegated credential does
   ([Q5](#open-questions)). Accepted, 2026-12-22: the owner's
   [remote credential](#remote-owner-credential) is not a sign-in of the owner. It is let in on
   the routes its scopes list and gets 403 `owner_only` on every other.
6. **A refusal on an Owner route is 403 `owner_only`, not 404.** The `/v1` route table is a public
   document, so a 404 would hide nothing and would only make "no permission" read as "wrong path".
7. **Every Owner endpoint is under `/v1/crew/owner/`**, so the path alone tells the tier. A resource
   has the same name in both tiers: a Bot is `bots` in Public and in Owner ([Q7](#open-questions)).

**SDK.** Two client packages, with proposed names:

| Package | Language | Published to |
|---|---|---|
| `@kiro/crew` | TypeScript | npm |
| `kirocrew-client` | Python | PyPI |

Both live in the same repository as Kiro Crew and are released separately from it, so a third
party installs the client without installing Kiro Crew. Their version follows the Crew API
version, not the version of the Kiro Crew package: when the Crew API is at 1.3, both clients are
at 1.3.x, and the third number is for the client's own fixes.

`@kiro/crew` has four entry points:

| Entry | Contents |
|---|---|
| `@kiro/crew` | Public client: responses, conversations, events (cursor resume), approvals (read only), the app's own grant, Bots, artifacts, schedules, workflows, notifications. Every POST carries an `Idempotency-Key` by default |
| `@kiro/crew/ui` | UI components: the conversation view, and the approval card |
| `@kiro/crew/owner` | Owner client: answering approvals, managing Bots, writing memory, grants, capability bundles, the instance |
| `@kiro/crew/manifest` | Helpers for an app's manifest: types, validation against the manifest's JSON Schema, and its hashes |

The permission boundary is on the server, so an app that imports `@kiro/crew/owner` only gets 403s.
Subpaths let bundlers drop the Owner code while keeping one version number.

**SDK names and entry point (proposed amendment, 2026-12-07).** Waiting for a maintainer's
sign-off; until then none of it is accepted text.

1. The TypeScript package is `@aws/kiro-crew`, not `@kiro/crew`. The Python package stays
   `kirocrew-client`. This answers the naming half of [Q13](#open-questions).
2. `@aws/kiro-crew` has one entry point for now, holding the Public and the Owner operations
   together. The `ui`, `owner` and `manifest` entry points above are not built. The server's
   tier check is the boundary either way; an app that calls an Owner operation gets 403
   `owner_only`.
3. The clients are generated from this RFC's OpenAPI (`packages/crew-sdk/`) and cover only the
   operations it marks `x-crew-status: available`. A CI check fails when the checked-in client
   differs from what the OpenAPI gives.

**UI package (proposed amendment, 2026-12-18).** Waiting for a maintainer's sign-off; until
then none of it is accepted text. The UI components are a package of their own,
`@aws/kiro-crew-ui` in `packages/crew-ui/`, not a `ui` entry point of `@aws/kiro-crew`, so an app
that uses the client without React does not install React. It is for apps outside the
dashboard, reaches the gateway only through `@aws/kiro-crew`, and shows approvals read only:
an app's credential cannot answer one.

### 3. Public API

Two parts with one version, one error shape and one permission check:

- **A Responses-compatible subset**: `/v1/responses`, `/v1/conversations`, `/v1/models`, `/v1/files`.
- **`/v1/crew/*` extensions** for what Responses has no word for: capabilities, the app's own grant,
  events, approvals, Bots, artifacts, notifications, schedules, workflows, memory and knowledge
  search, webhooks.

There are two streams, and each does one job. The stream of one turn is the Responses subset: the
SSE of `POST /v1/responses`. Everything outside a turn is `GET /v1/crew/events`: tool records, plan
updates, approvals, conversation changes, notices and catching up after a disconnect. Between the
gateway and its engine the protocol is ACP, and it stays there: a third party never speaks ACP.
A dashboard chat follows the same split: its running turn is `GET /v1/crew/chats/{chat_id}/stream`,
and everything else is `GET /v1/crew/events` (proposed amendment, 2026-12-15).
The machine owner creates one with `POST /v1/crew/chats` (proposed amendment, 2026-12-23).
The machine owner sends
it a message with `POST /v1/crew/chats/{chat_id}/messages` and stops its running turn with
`POST /v1/crew/chats/{chat_id}/cancel` (amendment, 2026-12-23, accepted by maintainer buluoray on 2026-12-25, as recorded in https://github.com/kirodotdev/KiroCrew/pull/58448#issuecomment-8084420224, and by maintainer Bolin Chen on 2026-12-27, as recorded in https://github.com/kirodotdev/KiroCrew/pull/58448#issuecomment-8137010831), and
reads and changes what waits there under `/v1/crew/chats/{chat_id}/queue` (amendment, 2026-12-23, accepted by maintainer buluoray on 2026-12-30, as recorded in https://github.com/kirodotdev/KiroCrew/pull/62923#issuecomment-8231503090).

| Object | What it is |
|---|---|
| `conversation` | A chat session in the user's Kiro Crew. Its id (`conv_…`) is external; internal keys never appear |
| `response` | One turn. A conversation runs at most one turn at a time |
| `model` | The agent that runs the turn: the app's own agent, or a Bot the grant allows |
| output item | Reply text, a tool call, an approval request, or a reasoning summary |
| event | A record of something that happened in the user's Kiro Crew, filtered by permission |

#### 3.1 The Public endpoints

There are 49 Public operations, counted by method and path, and seventeen more below (`POST /v1/crew/chats/{chat_id}/continue`, amendment, 2027-01-02, accepted by maintainer buluoray on 2027-01-01, as recorded in https://github.com/kirodotdev/KiroCrew/pull/64007#issuecomment-8302197901, not built, `POST /v1/crew/github/commands/{command_id}`, amendment, 2026-12-12, accepted by maintainer buluoray on 2026-12-16, as recorded in https://github.com/kirodotdev/KiroCrew/pull/52595#issuecomment-7778219111, `GET /v1/crew/chats/{chat_id}/items`, proposed amendment, 2026-12-15, `GET /v1/crew/chats/{chat_id}/stream`, proposed amendment, 2026-12-15, `POST /v1/crew/chats`, proposed amendment, 2026-12-23, `PATCH /v1/crew/chats/{chat_id}`, proposed amendment, 2026-12-23, `POST /v1/crew/chats/{chat_id}/messages`, proposed amendment, 2026-12-23, `POST /v1/crew/chats/{chat_id}/cancel`, amendment, 2026-12-23, accepted by maintainer buluoray on 2026-12-25, as recorded in https://github.com/kirodotdev/KiroCrew/pull/58448#issuecomment-8084420224, and by maintainer Bolin Chen on 2026-12-27, as recorded in https://github.com/kirodotdev/KiroCrew/pull/58448#issuecomment-8137010831, the four `/v1/crew/inbound-webhooks` operations, proposed amendment, 2026-12-25, `POST /v1/crew/chats/{chat_id}/close` and `POST /v1/crew/chats/{chat_id}/reopen`, amendment, 2026-12-23, accepted by maintainer bolichen97 on 2026-12-25, as recorded in https://github.com/kirodotdev/KiroCrew/pull/58017#issuecomment-8073070545, and `GET /v1/crew/chats/{chat_id}/queue`, `DELETE /v1/crew/chats/{chat_id}/queue/{message_id}` and `POST /v1/crew/chats/{chat_id}/queue/{message_id}/run`, amendment, 2026-12-23, accepted by maintainer buluoray on 2026-12-30, as recorded in https://github.com/kirodotdev/KiroCrew/pull/62923#issuecomment-8231503090). Each belongs to one phase:

1. **Phase 1a** (18 operations): what every integration needs. Turns, conversations, events,
   approvals, `/v1/models`, capabilities, instance information and the app's own grant.
2. **Phase 1b** (14 operations): Bots, the user's chat list, artifacts and notifications. They are marked **preview**
   (`x-crew-stability: preview` in the OpenAPI): their shape may still change, with notice for the
   preview deprecation period first (see [Versioning](#9-versioning-and-compatibility)).
3. **Phase 2** (14 operations): files, helper Bots, schedules, workflows, memory recall and knowledge
   search.
4. **Phase 3** (3 operations): webhooks.

| Method | Path | Scope | Entitlement | Phase | Purpose |
|---|---|---|---|---|---|
| POST | `/v1/responses` | `responses:write` | — | 1a | Run a turn |
| GET | `/v1/responses/{id}` | `conversations:read` or `responses:write` | — | 1a | Read a turn; resume its stream. With only `responses:write`, only turns this grant created |
| POST | `/v1/responses/{id}/cancel` | `responses:write` | — | 1a | Cancel a running turn |
| GET | `/v1/responses/{id}/input_items` | `conversations:read` | — | 1a | The turn's input |
| POST | `/v1/files` | `responses:write` | — | 2 | Upload a file for `input_image` or `input_file`; the machine owner's can also go with a chat message, so its types and sizes are those of the dashboard's attach button (amendment, 2026-12-23, accepted by maintainer buluoray on 2026-12-29, as recorded in https://github.com/kirodotdev/KiroCrew/pull/62312#issuecomment-8192953529) |
| DELETE | `/v1/files/{id}` | `responses:write` | — | 2 | Delete a file this grant uploaded |
| POST | `/v1/conversations` | `responses:write` | — | 1a | Create a conversation |
| GET | `/v1/conversations` | `conversations:read` | — | 1a | List the grant's conversations |
| GET | `/v1/conversations/{id}` | `conversations:read` | — | 1a | Read a conversation |
| POST | `/v1/conversations/{id}` | `responses:write` | — | 1a | Update its metadata |
| DELETE | `/v1/conversations/{id}` | `responses:write` | — | 1a | Delete a conversation the grant opened |
| GET | `/v1/conversations/{id}/items` | `conversations:read` | — | 1a | History, paged |
| GET | `/v1/models` | any valid credential | — | 1a | Agents and Bots the credential can use |
| GET | `/v1/crew/capabilities` | any valid credential | — | 1a | API version, features, limits, quota |
| GET | `/v1/crew/info` | any valid credential | — | 1a | Instance id, display name, time zone, API version |
| GET | `/v1/crew/grant` | any delegated credential | — | 1a | The app's own grant: scopes, Bot range, quota, status, pause reason |
| GET | `/v1/crew/events` | `conversations:read` or `instance:read` or `bots:wake` | — | 1a | Event stream, filtered by the scopes held |
| GET | `/v1/crew/approvals` | `conversations:read` | — | 1a | List approvals (read only) |
| GET | `/v1/crew/approvals/{id}` | `conversations:read` | — | 1a | Read one approval |
| POST | `/v1/crew/approvals/{id}/decision` | embed credential only | — | 1a | Answer an approval |
| GET | `/v1/crew/bots` | `bots:chat` or `bots:read` | — | 1b, preview | Bots in the grant's range, with status |
| POST | `/v1/crew/bots` | `bots:create` | `bots.create` | 2, preview | Make a Bot from one of the App's own agents; only a grant of kind `installed` (amendment, 2026-12-21; accepted by maintainer Bolin Chen on 2026-12-22, as recorded in https://github.com/kirodotdev/KiroCrew/pull/56721#issuecomment-7940580569) |
| GET | `/v1/crew/bots/{id}/goals` | `bots:read` | — | 1b, preview | A Bot's goals, key results and readings |
| GET | `/v1/crew/bots/{id}/reports` | `bots:read` | — | 1b, preview | A Bot's weekly and monthly reports |
| POST | `/v1/crew/bots/{id}/wake` | `bots:wake` | — | 1b, preview | Wake a Bot; the body carries only a reference number |
| GET | `/v1/crew/chats` | `chats:list` | — | 1b, preview | The user's chats on this Kiro Crew, metadata only (proposed amendment, 2026-12-06). Also served to a Shared Crew teammate, with titles ([teammate reads of chats](#36-teammate-reads-of-chats-amendment-2026-12-23), amendment, 2026-12-23). A grant holding `chats:write` is also listed the chats it created that are still open, whatever its memory setting (amendment, 2026-12-31, accepted by maintainer buluoray on 2026-12-31, as recorded in https://github.com/kirodotdev/KiroCrew/pull/63411#issuecomment-8273555400) |
| POST | `/v1/crew/chats` | machine owner only (no scope yet) | — | 1b, preview | Creates an empty chat in the owner's own dashboard. The default folder, approval mode, memory mode, Crew Mode, previous chat's working directory and default color the owner set for new chats are not applied. When the gateway cannot tell that a request comes from the machine owner, so that `GET /v1/crew/chats` would leave the chat out, the answer is 403 `owner_only` and nothing is made. For example, with `dashboard.tailscale.trust_identity` on, the gateway does not currently recognize the owner on a request Tailscale names as the owner's own login. A request made on the gateway's own computer, directly to its loopback address, works. While Shared Crew is on, a create is 422 `capability_unavailable` and makes nothing. When Shared Crew is turned on later, an empty chat made here before stays in the dashboard's chat list, but `GET /v1/crew/chats` can leave it out, and its id is then 404 until Shared Crew is off again. The chat starts on Normal, the strictest approval mode. It is a persistent chat, whatever default memory mode the owner set. It reads and writes memory. The body is empty or `{}`; any field is 400 `invalid_request`. The answer is 201 with the chat's `ChatSummary`; its id works at once on the other chat routes. Accepts `Idempotency-Key` (proposed amendment, 2026-12-23). An app whose grant holds `chats:write` creates one too: its body is `bot` and `title`, both required; any other field is 400. A Bot the grant may not run is 404 `model_not_found`, as on `POST /v1/responses`. That chat's turns read and write memory only as the grant's memory setting allows (10.3 item 1) (amendment, 2026-12-31, accepted by maintainer buluoray on 2026-12-31, as recorded in https://github.com/kirodotdev/KiroCrew/pull/63411#issuecomment-8273555400). The choice of an agent (amendment, 2027-01-02, accepted by maintainer buluoray on 2027-01-01, as recorded in https://github.com/kirodotdev/KiroCrew/pull/64007#issuecomment-8302197901; where the sentences above on the body and the approval mode differ, these apply). The machine owner's body may be empty, or hold `model`: the agent or Bot that runs the chat, by an id `GET /v1/models` lists; without it the chat runs the default agent. A `model` that is not listed is 404 `model_not_found`, and the default agent does not take its place. The body never carries the content of an agent, only its name. It may hold `llm`, the language model; one the chat's engine is known not to serve is 400 `model_unavailable`. It may hold `reasoning_effort`: `low`, `medium`, `high`, `xhigh` or `max`; an empty string follows the default, and on a language model without effort levels it has no effect. Any other field is 400 `invalid_request`, and a refused create makes no chat. A chat whose `model` is a Bot takes that Bot's own approval mode at its first turn, as in the dashboard: when the Bot sets none, that is Trust, which asks the owner less than Normal. Every other chat starts on Normal |
| PATCH | `/v1/crew/chats/{chat_id}` | machine owner only (no scope) | — | 1b, preview | Changes one thing about a chat. The body holds exactly one of `title` and `llm` (the language model; an empty string follows the default). A `title` is 1 to 200 characters once the spaces around it are removed, with no control character; a longer one is refused, not cut. Each change takes the dashboard's own path, and what the dashboard refuses is refused here. The answer is the chat's `ChatSummary` with `crew.llm`, the language model it is set to, and `crew.deferred`, true while a running turn still uses the one it started with. The 200 comes only once the change is saved; when the save is not confirmed the answer is 503 `instance_unavailable`; the change can already show in the dashboard, and a retry with the same body is safe. Of two changes at once the last one stands. An id the chat list would not list to the caller, a closed chat's included, is answered as an unknown id. A chat whose transcript is not a file of its own name, such as a scheduled job's or the chat opened on a task's result, is 409 `chat_read_only`. So is a chat with no saved file, which was never saved or was deleted: nothing is changed and no file is started, and a new chat can be changed once a message in it is saved. A chat `POST /v1/crew/chats` made is saved from the start. The agent that runs the chat and the approval mode are not changed here (proposed amendment, 2026-12-23) |
| GET | `/v1/crew/chats/{chat_id}/items` | machine owner or a Shared Crew teammate (no scope yet; teammate: amendment, 2026-12-23) | — | 1b, preview | A chat's messages as `message` items and its tool calls as `mcp_call` items, an approval shown on its call, the texts redacted as the dashboard sends them. While a turn runs, its own rows are left out until it ends. An id the chat list would not list to the caller is answered as an unknown id, and a chat whose running turn's rows cannot be told apart is answered 409 `chat_busy` (proposed amendment, 2026-12-15, amended 2026-12-16). Each item names its row's time in `crew.ts`, and a tool call its `crew.tool_call_id` (proposed amendment, 2026-12-17). A tool call also carries the engine's `crew.kind` and `crew.status` (`pending`, `in_progress`, `completed` or `failed`); its input object, edits, files and output size are only in the chat's stream and null here ([tool call details](#35-tool-call-details-amendment-2026-12-23), amendment, 2026-12-23, accepted by a maintainer on 2026-12-23). With `chats:write`, an app gets only the items of the turns it started, on its own chat, whatever its memory setting. The Bot has the whole chat, so a reply may repeat what the owner wrote there (amendment, 2026-12-31, accepted by maintainer buluoray on 2026-12-31, as recorded in https://github.com/kirodotdev/KiroCrew/pull/63411#issuecomment-8273555400) |
| GET | `/v1/crew/chats/{chat_id}/stream` | machine owner only (no scope yet) | — | 1b, preview | The running turn of a dashboard chat as Server-Sent Events of the Responses subset, one `message` item per text segment and, between them in turn order, one `mcp_call` item per tool call and one `mcp_approval_request` item, with its `apr_` id, per approval the turn raises (proposed amendment, 2026-12-17). `sequence_number` counts within the run of the turn; `response_id` (the id in `response.created`) with `starting_after=N` resumes that run after event N, and a `response_id` that is not the running turn's is 410 `response_ended`. Nothing is stored: when no turn runs the answer is 404 `turn_not_running`, and the chat's items hold the reply. An id the chat list would not list to the caller is answered as an unknown id (proposed amendment, 2026-12-15). Each `mcp_call` item carries what the engine said of the call: `crew.kind`, `crew.status`, `crew.input`, `crew.diffs`, `crew.locations`, `crew.output_truncated` and `crew.output_bytes`, all but the first two given nowhere else; each `mcp_approval_request` item names its call and the options the engine offered, and the last event's `Response` says in `crew.stop_reason` why the engine ended the turn ([tool call details](#35-tool-call-details-amendment-2026-12-23), amendment, 2026-12-23, accepted by a maintainer on 2026-12-23). With `chats:write`, an app gets only a turn it started, on its own chat; while another turn runs the answer is 404 `turn_not_running` (amendment, 2026-12-31, accepted by maintainer buluoray on 2026-12-31, as recorded in https://github.com/kirodotdev/KiroCrew/pull/63411#issuecomment-8273555400) |
| POST | `/v1/crew/chats/{chat_id}/messages` | machine owner only (no scope yet) | — | 1b, preview | Sends a message to a dashboard chat, so another client of the owner's own, such as an editor or a terminal, continues a chat the owner opened in the dashboard. It takes the same path as a message typed in the dashboard: the chat's own agent, model and approval mode apply. It never creates a chat: an id the chat list would not list to the caller is 404 `not_found`. While a turn runs the message joins that turn (`steered`), which also declines an approval the turn is waiting on; when it cannot join, it waits in the chat's queue for a later turn (`queued`), which can also be the answer when no turn runs but something else holds the queue. In a Bot's own chat, as in the dashboard, a message the running turn cannot take stops that turn at once, and one its agent does not confirm within 3 seconds stops it then; the next turn takes the message. A turn there that waits on an approval or a question is not stopped: the message is `queued` and the approval or question stays open. The answer is 202 with the message's id and, when its turn is known, the turn's `response_id`; read the reply on the chat's stream. It waits at most 30 seconds for the turn to open, a number we chose and did not measure, and then answers `accepted`: the message was taken, and no turn is confirmed to have opened for it; one can still open. `response_id` is then null: wait on the chat's stream for the turn whose `crew.message_ids` hold the message's id, or read the chat's items once that turn has ended. Do not send the message again as a new one, or the chat gets it twice. `no_turn` says that the message is settled and no turn will ever open for it: Kiro Crew answered it itself (`/clear` on most engines), or its turn failed before it started. It is given only when that is certain; otherwise the answer is `accepted`. The status is what was true when the gateway looked at the chat, right after its last save of the message; the chat's stream and items tell what happens later. A retry with the same key gets that same answer. A client reads a status it does not know as `accepted`. A queued message's id is in `crew.message_ids` of the Response on the chat's stream for the turn that takes it: every id that turn took, in order. `files` attaches 1 to 20 files the owner uploaded with `POST /v1/files`, as the dashboard attaches them, and travels with the message; an id that is not a stored file of the owner is 404 `not_found`, and nothing is sent. Accepts `Idempotency-Key` (amendment, 2026-12-23, accepted by maintainer buluoray on 2026-12-29, as recorded in https://github.com/kirodotdev/KiroCrew/pull/62312#issuecomment-8192953529). `when_busy: queue` in the body asks that the message wait instead: it never joins, stops or answers for the running turn, in a Bot's own chat too. When the gateway takes the send, it looks once whether a scheduled job holds the chat's session while the chat has no turn of its own. If so, the message cannot wait: the answer is 409 `chat_busy` with `Retry-After`, nothing is sent, and the same key can send it later. The gateway can miss a job that starts during the send: the message is then sent, and while that job has the session the message's turn waits for the job's run to end (amendment, 2026-12-23, accepted by maintainer buluoray on 2026-12-30, as recorded in https://github.com/kirodotdev/KiroCrew/pull/62923#issuecomment-8231503090). With `chats:write`, an app sends to its own chat, an exception to "machine owner only" and to the sentences above in these ways. In an app's chat the chat's approval mode does not apply: every call that acts waits for the owner, unless the app started the turn and `turns.unattended` lists the call's tool, within the limits 10.3 item 2 sets. The app's body is `text` and, optionally, `when_busy: queue`; `files` and `when_busy: steer` are 400. While another turn runs the app's message is `queued`, and never joins that turn. Once the chat is closed, by the owner or by the app, the answer is 409 `chat_closed`, not 404 (amendment, 2026-12-31, accepted by maintainer buluoray on 2026-12-31, as recorded in https://github.com/kirodotdev/KiroCrew/pull/63411#issuecomment-8273555400). The mark of text that a program wrote (amendment, 2027-01-02, accepted by maintainer buluoray on 2027-01-01, as recorded in https://github.com/kirodotdev/KiroCrew/pull/64007#issuecomment-8302197901, not built). The machine owner's body may hold `written_by: "software"`, which says that no person typed the text; any other value is 400 `invalid_request`. As an exception to "the same path as a message typed in the dashboard", Kiro Crew does not take such a text as words the owner typed: the path of a picture in it stays text. The agent is not told of the mark. A command at the start of the text, such as `/clear`, still runs when the text starts a turn; when a running turn reads the text, the agent takes it as words. A text that the turn ends without reading starts a turn of its own, and its command runs. The mark gives no permission, and the chat's approval rules stay as they are. With `written_by`, a picture in `files` is 400 `invalid_request` and nothing is sent, an exception to "`files` attaches 1 to 20 files"; a text file is accepted |
| POST | `/v1/crew/chats/{chat_id}/cancel` | machine owner only (no scope yet) | — | 1b, preview | Stops the one turn that `response_id` names, as Stop in the dashboard does. An approval or a question the turn waits on is closed. Queued messages stay queued, so the next one then starts; the turn's sub-agents keep running, and their reports wait for the chat's next turn. When the agent does not confirm the stop in time, its session is restarted, as in the dashboard, and the sub-agents that share its process end with it. When `response_id` is not the running turn, because it ended or another one runs, the answer is 410 `response_ended`, as on the chat's stream, and nothing is stopped. While the chat compacts, a typed `/compact` included, it is 409 `chat_busy`, and the turn runs on. A scheduled run is cancelled as on the Schedule page, and a message that waits behind it still runs. A stopped turn's stream ends with `response.incomplete` and the status `cancelled`. Repeating the call is safe: it never restarts the session or empties the queue, as a second press in the dashboard does. Once a stop was taken, a repeat answers 200 and does not stop the turn again, also when the turn hangs while it finishes up. Whether the turn ended is on `GET /v1/crew/chats/{chat_id}/stream` with its `response_id`: 200 while it has not, 410 `response_ended` once it has (amendment, 2026-12-23, accepted by maintainer buluoray on 2026-12-25, as recorded in https://github.com/kirodotdev/KiroCrew/pull/58448#issuecomment-8084420224, and by maintainer Bolin Chen on 2026-12-27, as recorded in https://github.com/kirodotdev/KiroCrew/pull/58448#issuecomment-8137010831). With `chats:write`, an exception to "machine owner only" and to the 410 rule above, an app stops only a turn it started, and not while the owner's steer is being sent to it; any other `response_id`, or that one then, is 410 `response_ended` even while that turn runs, and nothing is stopped (amendment, 2026-12-31, accepted by maintainer buluoray on 2026-12-31, as recorded in https://github.com/kirodotdev/KiroCrew/pull/63411#issuecomment-8273555400) |
| POST | `/v1/crew/chats/{chat_id}/continue` | machine owner only (no scope) | — | 1b, preview | Continues a chat as Continue in the dashboard does: a turn that was cut off is picked up, and a chat whose last turn ended goes on. The turn runs under the approval rules Continue in the dashboard has; no field changes them: the body is empty or `{}`, and any field is 400 `invalid_request`. The answer is 202 with `status: "accepted"` and no `response_id`; the turn is normally the chat's next one, and it and its id are on the chat's stream. It can still fail to open, so a client that needs certainty reads the chat's items. While a turn of the chat runs, waits for an approval, waits to be tried again by itself, or is being stopped, it is 409 `chat_busy` with `Retry-After`. It is 409 with the dashboard's own code, and no turn starts, while a message waits in the queue (`slot_queue_pending`), a sub-agent of the chat still works or waits (`slot_subagents_running`), an approval that a turn waits on is still open although no turn runs (`slot_approval_pending`), or Pause all holds the chat (`crew_paused`). An approval whose turn went on without the answer does not stop the Continue. Two of these differ by case. When a restart cut the turn, messages that waited through the restart do not stop the Continue: the turn is picked up and they keep waiting. And where Continue in the dashboard hands back a worker that Pause all stopped, this route does not: the owner does that in the dashboard. A chat with nothing to continue is 409 `slot_empty`, one whose session failed to start twice in a row is 409 `session_start_repeat` until a new message is sent, one whose last request came from an app and may not run again is 409 `app_message_replay_refused` until the owner or the owner's own program sends a new message, and one that only shows a finished record is 409 `chat_read_only`; waiting does not help. A turn that a usage limit ended, or that a rate limit ended once the gateway stopped trying it again, leaves the chat idle, and the chat can be continued; before the limit resets, the new turn can end the same way. Accepts `Idempotency-Key` (amendment, 2027-01-02, accepted by maintainer buluoray on 2027-01-01, as recorded in https://github.com/kirodotdev/KiroCrew/pull/64007#issuecomment-8302197901, not built) |
| POST | `/v1/crew/chats/{chat_id}/close` | machine owner only (no scope yet) | — | 1b, preview | Close an open chat as the dashboard's close button does: a running turn is cancelled, the conversation is kept, and the workers the chat manages close with it (amendment, 2026-12-23, accepted by maintainer bolichen97 on 2026-12-25, as recorded in https://github.com/kirodotdev/KiroCrew/pull/58017#issuecomment-8073070545). With `chats:write`, an exception to "machine owner only" and to "a running turn is cancelled", an app closes only its own chat, and only while no turn runs and nothing the owner queued waits there; otherwise 409 `chat_busy`, and nothing is stopped (amendment, 2026-12-31, accepted by maintainer buluoray on 2026-12-31, as recorded in https://github.com/kirodotdev/KiroCrew/pull/63411#issuecomment-8273555400) |
| POST | `/v1/crew/chats/{chat_id}/reopen` | machine owner only (no scope yet) | — | 1b, preview | Open a closed chat again with its history, under the same id (amendment, 2026-12-23, accepted by maintainer bolichen97 on 2026-12-25, as recorded in https://github.com/kirodotdev/KiroCrew/pull/58017#issuecomment-8073070545) |
| GET | `/v1/crew/chats/{chat_id}/queue` | machine owner only (no scope yet) | — | 1b, preview | The messages that wait in a chat, in queue order: those sent with `POST /v1/crew/chats/{chat_id}/messages`, each with its `id`, its text (an attached file by its name, never its path), `held` (it waits for the owner after a restart; on a Shared Crew gateway with Fair Admission on, a waiting message normally runs by itself) and `deletable` (false when the chat already shows it, or while it is being run). `other_waiting` only counts everything else that waits there (amendment, 2026-12-23, accepted by maintainer buluoray on 2026-12-30, as recorded in https://github.com/kirodotdev/KiroCrew/pull/62923#issuecomment-8231503090). With `chats:write`, an exception to "machine owner only", an app sees only the messages it queued; `other_waiting` counts the rest (amendment, 2026-12-31, accepted by maintainer buluoray on 2026-12-31, as recorded in https://github.com/kirodotdev/KiroCrew/pull/63411#issuecomment-8273555400) |
| DELETE | `/v1/crew/chats/{chat_id}/queue/{message_id}` | machine owner only (no scope yet) | — | 1b, preview | Takes a waiting message back. It is taken back or run, never both; 200 means no turn takes it, after a restart too. 404 `message_not_waiting` when it does not wait, 409 `message_already_in_chat` when the chat already shows it. The gateway looks among the messages it holds in memory: after a restart it can miss one far back in a long chat, and then takes the message back although the chat still shows it. 409 `chat_busy` while the operation below runs this message; it is then not taken back (amendment, 2026-12-23, accepted by maintainer buluoray on 2026-12-30, as recorded in https://github.com/kirodotdev/KiroCrew/pull/62923#issuecomment-8231503090). With `chats:write`, an exception to "machine owner only", an app takes back only a message it queued; any other, one the owner queued that still waits included, is 404 `message_not_waiting` (amendment, 2026-12-31, accepted by maintainer buluoray on 2026-12-31, as recorded in https://github.com/kirodotdev/KiroCrew/pull/63411#issuecomment-8273555400) |
| POST | `/v1/crew/chats/{chat_id}/queue/{message_id}/run` | machine owner only (no scope yet) | — | 1b, preview | Runs a waiting message now, as the dashboard's Run now does. **A running turn is stopped**, and what it waits on is closed; the other messages stay. It is also how the owner starts a message that waited while the gateway restarted. A message that does not wait is 404 `message_not_waiting` and stops nothing (amendment, 2026-12-23, accepted by maintainer buluoray on 2026-12-30, as recorded in https://github.com/kirodotdev/KiroCrew/pull/62923#issuecomment-8231503090). With `chats:write`, an exception to "machine owner only" and to "a running turn is stopped", an app runs only a message it queued. While a turn it did not start runs, or the owner's steer is being sent to the app's turn, the answer is 409 `chat_busy` and nothing is stopped (amendment, 2026-12-31, accepted by maintainer buluoray on 2026-12-31, as recorded in https://github.com/kirodotdev/KiroCrew/pull/63411#issuecomment-8273555400) |
| GET | `/v1/crew/artifacts` | `artifacts:read` | — | 1b, preview | List the grant's artifacts |
| POST | `/v1/crew/artifacts` | `artifacts:write` | — | 1b, preview | Create an artifact |
| GET | `/v1/crew/artifacts/{id}` | `artifacts:read` | — | 1b, preview | Read one |
| PATCH | `/v1/crew/artifacts/{id}` | `artifacts:write` | — | 1b, preview | Update one |
| DELETE | `/v1/crew/artifacts/{id}` | `artifacts:write` | — | 1b, preview | Delete one the grant created |
| GET | `/v1/crew/artifacts/{id}/versions` | `artifacts:read` | — | 1b, preview | Its versions |
| GET | `/v1/crew/artifacts/{id}/comments` | `artifacts:read` | — | 1b, preview | Its comments |
| POST | `/v1/crew/artifacts/{id}/comments` | `artifacts:write` | — | 1b, preview | Post a comment |
| POST | `/v1/crew/notifications` | `notifications:send` | `notifications.send` | 1b, preview | Notify the user |
| POST | `/v1/crew/github/commands/{command_id}` | `github:run` | `github.run` | 1b, preview | Have the gateway run one approved `gh` command for an installed App; only a grant of kind `installed` (amendment, 2026-12-12; accepted by maintainer buluoray on 2026-12-16, as recorded in https://github.com/kirodotdev/KiroCrew/pull/52595#issuecomment-7778219111) |
| GET | `/v1/crew/schedules` | `schedules:manage` | `schedules.manage` | 2 | List the grant's schedules |
| POST | `/v1/crew/schedules` | `schedules:manage` | `schedules.manage` | 2 | Create a schedule |
| PATCH | `/v1/crew/schedules/{id}` | `schedules:manage` | `schedules.manage` | 2 | Change, pause, resume |
| DELETE | `/v1/crew/schedules/{id}` | `schedules:manage` | `schedules.manage` | 2 | Delete |
| POST | `/v1/crew/schedules/{id}/run` | `schedules:manage` | `schedules.manage` | 2 | Run once now |
| GET | `/v1/crew/workflows/runs` | `workflows:run` | `workflows.run` | 2 | List the grant's workflow runs |
| POST | `/v1/crew/workflows/runs` | `workflows:run` | `workflows.run` | 2 | Start a run |
| GET | `/v1/crew/workflows/runs/{id}` | `workflows:run` | `workflows.run` | 2 | Status and result |
| POST | `/v1/crew/workflows/runs/{id}/cancel` | `workflows:run` | `workflows.run` | 2 | Cancel a run |
| POST | `/v1/crew/memory/recall` | `memory:read` | `memory.read`, `memory.global` | 2 | Recall from the user's Global memory |
| POST | `/v1/crew/knowledge/search` | `knowledge:read` | `knowledge.read` | 2 | Search the user's knowledge base |
| GET | `/v1/crew/webhooks` | `webhooks:manage` | — | 3 | List webhook subscriptions |
| POST | `/v1/crew/webhooks` | `webhooks:manage` | — | 3 | Subscribe to event types |
| DELETE | `/v1/crew/webhooks/{id}` | `webhooks:manage` | — | 3 | Delete a subscription |
| GET | `/v1/crew/inbound-webhooks` | machine owner only (no scope) | — | 1b, preview | The inbound webhooks: tokens that send text to one chat or Bot, or to a new chat for each message. Never a secret (proposed amendment, 2026-12-25) |
| POST | `/v1/crew/inbound-webhooks` | machine owner only (no scope) | — | 1b, preview | Creates one. This answer alone holds its token and its signing secret (proposed amendment, 2026-12-25) |
| DELETE | `/v1/crew/inbound-webhooks/{webhook_id}` | machine owner only (no scope) | — | 1b, preview | Deletes one; its token is refused from then on (proposed amendment, 2026-12-25) |
| POST | `/v1/crew/inbound-webhooks/{webhook_id}/rotate` | machine owner only (no scope) | — | 1b, preview | Gives one a new token. `overlap_seconds`, at most 3600, keeps the previous one working for that long. One that has expired is 409 `inbound_webhook_expired` (proposed amendment, 2026-12-25) |

`DELETE /v1/responses/{id}` and `POST /v1/conversations/{id}/items` return 405: a turn is part of a
conversation's history, and inserting items without running a turn would show the agent a
conversation that never happened. `/v1/chat/completions` is not Public: it is a frozen Owner
transition route (see [Versioning](#9-versioning-and-compatibility)).

Memory recall and knowledge search are POSTs with the query in the request body. The query is the
user's private content, and in a URL it would land in the access logs of everything between the
app and the gateway.

**Ownership.** A delegated credential sees and changes only what its own grant created: the
conversations it opened, the artifacts and files it saved, the schedules and workflow runs it
started. Anything else answers 404, so the app cannot learn it exists. The chats a grant made
with `chats:write` are one more thing it created (10.3 item 1, amendment, 2026-12-31, accepted by maintainer buluoray on 2026-12-31, as recorded in https://github.com/kirodotdev/KiroCrew/pull/63411#issuecomment-8273555400).
`/v1/models` and
`/v1/crew/bots` list only what the credential can use. Workflows can be started only if the user
saved them and marked them "allow third parties"; schedules run only an agent message, never a
script or command.

**Chat list (proposed amendment, 2026-12-06).** Waiting for a maintainer's sign-off; until then
none of it is accepted text.

1. Goals, item 2, becomes: "An app acts only within the scopes its credential carries, and only on
   what it created, except where a scope says it reads something of the user's: `bots:read` reads the
   Bots the user ticked, and `chats:list` lists the user's chats as metadata."
2. With `chats:list`, an app lists the user's live chats on this Kiro Crew, as metadata only: an
   opaque id, the title, the `model` id of the agent
   or Bot that runs it, its times, the chat that opened it, its status and who wrote last. It never reads a message, a
   preview, an option, a tool's label or input, a path or a file, and it cannot change a chat.
3. On a Kiro Crew where Shared Crew runs, `chats:list` lists only the chats whose recorded creator is
   the person who approved the grant; a chat with no recorded creator is not listed.
4. A chat id is the same for every caller and every grant, and across restarts. It does not reverse
   to the gateway's own key for the chat. Only the chat list, `PATCH /v1/crew/chats/{chat_id}`,
   `GET /v1/crew/chats/{chat_id}/items`, `GET /v1/crew/chats/{chat_id}/stream`, the chat's `/close` and
   `/reopen`, the chat events of the
   instance stream and the `chat` parameter of `GET /v1/crew/events` accept it (proposed amendments,
   2026-12-15 and 2026-12-23; chat event stream amendment, 2026-12-15, proposed).
   `POST /v1/crew/chats/{chat_id}/messages`, `POST /v1/crew/chats/{chat_id}/cancel` and the three
   operations under `/v1/crew/chats/{chat_id}/queue` accept it
   too (proposed amendment, 2026-12-23; the stop: amendment, 2026-12-23, accepted by maintainer buluoray on 2026-12-25, as recorded in https://github.com/kirodotdev/KiroCrew/pull/58448#issuecomment-8084420224, and by maintainer Bolin Chen on 2026-12-27, as recorded in https://github.com/kirodotdev/KiroCrew/pull/58448#issuecomment-8137010831), and so
   does the `target` of `POST /v1/crew/inbound-webhooks` (proposed amendment, 2026-12-25).
   `POST /v1/crew/chats/{chat_id}/continue` accepts a chat id too; an id the chat list would not list to
   the caller is 404 `not_found` (amendment, 2027-01-02, accepted by maintainer buluoray on 2027-01-01, as recorded in https://github.com/kirodotdev/KiroCrew/pull/64007#issuecomment-8302197901, not built).
5. The chat list is newest first by default, by `created_at` and then `id`. One ETag covers the
   whole list the caller may see, after every filter.
6. Before the owner gives `chats:list`, the consent page shows up to three titles of the newest chats
   as the app would get them, and says that a title is written from a chat's first messages and can
   repeat a path, a name or an identifier from them.
7. The owner's consent to `chats:list` covers the kinds of fact a chat row carries: its title, the
   `model` id of the agent or Bot that runs it, its times, the chat that opened it, its status and who wrote last. A
   new field of one of these kinds needs no new consent; a field of a new kind (a tool's kind, a link,
   spend, read state) needs the owner to agree again. The maintainers judge the kind when they review
   the change that adds the field, and a new kind raises the scope's terms number; a field of a new
   kind is served only to grants whose owner agreed to the new terms.

**Chat list paging (proposed amendment, 2026-12-08).** Waiting for a maintainer's sign-off; until then
none of it is accepted text.

1. `GET /v1/crew/chats` is paged with `after`, a chat id from an earlier page, and `limit`, 1 to 100
   with no default. Without `limit` a page runs to the end of the list, so a request with neither gets
   the whole list.
2. A page starts past the place where the gateway last served the `after` chat, else past its place in
   the list, so a chat that closes mid-read does not end the read. Any other `after` is
   `400 invalid_request`; after a gateway restart the read starts again.
3. The one ETag of the whole list covers every page.

**Close and reopen a dashboard chat** (amendment, 2026-12-23, accepted by maintainer bolichen97 on 2026-12-25, as recorded in https://github.com/kirodotdev/KiroCrew/pull/58017#issuecomment-8073070545). For the
machine owner only; no scope serves these to an app.

An exception to that sentence and to items 2 and 4 below: an app whose grant holds `chats:write`
closes its own chat, and only while no turn runs there and nothing the owner queued waits, so its
close cancels no turn (10.3 item 1). Reopen stays the machine owner's, in the dashboard: `POST
/v1/crew/chats/{chat_id}/reopen` answers an app's chat 404 (item 6). A message the app sends
while its chat closes does not open it again: it is 404 `not_found` until the close is saved and
409 `chat_closed` after it (amendment, 2026-12-31, accepted by maintainer buluoray on 2026-12-31, as recorded in https://github.com/kirodotdev/KiroCrew/pull/63411#issuecomment-8273555400).

1. `POST /v1/crew/chats/{chat_id}/close` closes an open chat the way the dashboard's close
   button does. The conversation moves to the chat history. Nothing is deleted, and this API
   has no route that deletes a chat.
2. A turn that runs in the chat is cancelled. Its stream ends with `response.incomplete` and
   status `cancelled`. A cron job's run in the job's chat belongs to the scheduler and goes on,
   as it does in the dashboard: its stream ends with status `incomplete`.
3. Closing a chat that manages workers, a Crew Mode conductor or a Bot's own chat, also closes
   the workers it still manages. The answer names them in `closed_workers`, and in
   `failed_workers` those that stayed open, by chat id. A worker the chat list does not show is
   closed too and is not named.
4. Closing a chat that is already closed is `200` with `already_closed: true`. A message sent
   while the chat closes opens it again under the same id, as in the dashboard. Until the close
   has saved the chat, a second close or a reopen is `409 chat_busy`: the chat opens again when
   the save fails.
5. `POST /v1/crew/chats/{chat_id}/reopen` opens a closed chat again with its history. It takes
   the id the chat had while it was open. No route lists the closed chats, so a client keeps
   the id.
6. A close marks the chat's saved record as closed, and for a marked record the rule of the
   open list is the only one: a chat the open list shows can be reopened once it is closed,
   and an incognito or temporary chat, another person's or an app's chat and a channel's chat
   are `404 not_found`. An unmarked record must also pass the stricter rule of the dashboard's
   Older sessions, so a chat that was put away without a close, or before closes were marked,
   can be `404` too. So is a chat that was never saved, such as one opened in the dashboard and
   never used. Reopening an open chat is `200` with `already_open: true`.
7. The chat id does not change when a chat is closed, when it is reopened, or when the gateway
   restarts in between.
8. When the history of a closed chat is gone, its id is `404 not_found`, the same answer as an
   id nobody made.
9. When the saved chats cannot all be read, or a start is still opening them, and the chat was
   not found, a close or a reopen is `503 instance_unavailable` and nothing changes: the id may
   be that of a chat that was not read.

   A damaged file is one whose first line cannot be read as JSON in UTF-8. For such a file:

   - (a) When the file name alone says which chat it is, the file makes only that chat's id
     `503`. When it does not, the file makes every unknown id `503`.
   - (b) Until https://github.com/kirodotdev/KiroCrew/issues/60731 is fixed, the file may go
     unnoticed when the chat also has a copy under an older version's file name. It then makes
     no id `503`, and the chat's id can be `404 not_found`.

   A file whose first line is empty, or is JSON but not a chat's metadata, is not a saved chat.
   It makes no id `503`.

   A chat that was found still closes and reopens when another chat's file cannot be read.
10. `GET /v1/crew/capabilities` reports the two as `chat_close`.

#### 3.2 Scopes and entitlements

| Scope | Allows | Delegated credential may hold it | Default on the consent page |
|---|---|---|---|
| `responses:write` | Open conversations, run and cancel turns, delete its own conversations, read the turns it created | Yes | — |
| `conversations:read` | Read its own conversations, their events and approvals | Yes | Checked |
| `instance:read` | Receive instance-level notices sent to this grant that belong to no conversation | Yes | — |
| `bots:read` | Read the roster and status of the Bots in the grant's range, and their goals, key results, progress and reports. Never private chat, briefing or rules | Yes | Checked |
| `bots:chat` | Give work to the Bots in the grant's range and read their answers. In such a conversation the Bot uses its own tools under its own permissions and reads its memory as the grant's memory setting says. Exception (amendment, 2027-01-02, accepted by maintainer buluoray on 2027-01-02, as recorded in https://github.com/kirodotdev/KiroCrew/pull/64075#issuecomment-8310655641, not built): with `memory: false` in the Bot's [`behavior`](#a-bot-that-works-by-the-owners-instructions) it reads none. The conversation is the app's own, never the Bot's private chat. A grant issued to a third party's product can hold a Bot only while every tool that Bot runs without asking is read-only | Yes | Never checked by default |
| `bots:wake` | Wake a Bot in the grant's range, passing only a reference number | Yes | Not checked by default |
| `bots:create` | Make Bots from the App's own agents, the agent files its manifest ships (amendment, 2026-12-21; accepted by maintainer Bolin Chen on 2026-12-22, as recorded in https://github.com/kirodotdev/KiroCrew/pull/56721#issuecomment-7940580569) | **No**: only a grant of kind `installed` | — |
| `chats:list` | List the user's chats, metadata only, never message text. Incognito and temporary chats, other apps' chats, channel chats and the chats Crew API turns run in are never listed (proposed amendment, 2026-12-06), except an app's own chats, listed to that app (amendment, 2026-12-31, accepted by maintainer buluoray on 2026-12-31, as recorded in https://github.com/kirodotdev/KiroCrew/pull/63411#issuecomment-8273555400) | Yes | Not checked by default |
| `chats:write` | Create chats in the user's dashboard that the user sees, filed in the app's folder, and use only those: send to them, read the turns the app started, cancel those turns, take back or run now its own queued messages, close them. It needs `bots:chat` for the Bot the chat runs. Every tool call that acts there waits for the user's approval, except tools `turns.unattended` lists for the app's own turns; the engine does not wait when it only reads tool names and descriptions to find a tool (10.3 item 1). The app does not get the user's messages in such a chat, but the Bot has the whole chat, so a reply may repeat them (amendment, 2026-12-31, accepted by maintainer buluoray on 2026-12-31, as recorded in https://github.com/kirodotdev/KiroCrew/pull/63411#issuecomment-8273555400) | Yes | Not checked by default |
| `artifacts:read` | Read its own artifacts and comments | Yes | Checked |
| `artifacts:write` | Create, update and delete its own artifacts and comments | Yes | Checked |
| `notifications:send` | Notify the user, by default at most 10 per hour per grant (past that, 429 `notification_limited`) | Yes | Checked |
| `schedules:manage` | Its own schedules | Yes | Not checked by default |
| `workflows:run` | Start saved workflows marked "allow third parties" | Yes | Not checked by default |
| `memory:read` | Recall from the user's Global memory, never a Bot's private memory; works only when the grant's `memory_global` is `true` | Yes | Not checked by default, shown prominently |
| `knowledge:read` | Search the user's knowledge base | Yes | Not checked by default, shown prominently |
| `github:run` | Have the gateway run one command from its fixed `gh` catalog that the owner approved for this App, with the person's `gh` login. The App gets the exit code and the redacted output, never the token (amendment, 2026-12-12; accepted by maintainer buluoray on 2026-12-16, as recorded in https://github.com/kirodotdev/KiroCrew/pull/52595#issuecomment-7778219111) | **No**: only a grant of kind `installed` | — |
| `webhooks:manage` | Choose webhook event types | Yes | — |
| `channels:read` | Read the channels the grant is a member of, their members, messages and event streams (planned, proposed amendment, 2026-12-16) | Yes | — |
| `channels:write` | Create and change channels, add and remove members, post and react. A post that wakes a Bot also needs `bots:wake` and `bots:chat` (planned, proposed amendment, 2026-12-16) | Yes | — |
| `channels:manage` | Pause a channel or a Bot in it (planned, proposed amendment, 2026-12-16) | Yes | — |
| `work:read` | Read the work-ledger boards of channels the grant is a member of (planned, proposed amendment, 2026-12-16) | Yes | — |
| `work:write` | Create items and change the goal on the board of a channel the grant created (planned, proposed amendment, 2026-12-16) | Yes | — |
| `approvals:answer` | Answer approvals | **No** | — |
| `questions:answer` | Read and answer the questions the user's chats wait on, with no dashboard (proposed amendment, 2026-12-23) | **No** | — |
| `cards:answer` | Apply, undo or dismiss the change cards Bots propose, with no dashboard (proposed amendment, 2026-12-18) | **No** | — |
| `decision-cards:answer` | Read and answer the decision cards of the user's Bots, with no dashboard (amendment, 2027-01-01, accepted by maintainer buluoray on 2027-01-01, as recorded in https://github.com/kirodotdev/KiroCrew/pull/63667#issuecomment-8286269154) | **No** | — |
| `bots:manage`, `memory:write`, `knowledge:write` | Change Bots, write memory and lessons, add documents | **No** | — |
| `grants:manage`, `instance:manage` | Manage grants and the instance | **No** | — |

A grant also carries a **Bot range**: `selected` (the Bots the user ticked), `app_created` (only the
Bots this app created) or `all`. A Bot outside the range is 404 to the app, and `model` cannot name
it. "—" in the last column means the default is not decided here.

A grant that holds `bots:chat` also carries a **memory setting** for those conversations: `read`
(the Bot reads its memory and the conversation changes none of it), `read_write` (the conversation
can also become part of the Bot's memory) or `none` (the Bot neither reads nor writes it). The
default is `read` for a grant issued on the user's own machine and `none` for a grant issued to a
third party's product. Only the user changes it.

The table below lists nine entitlements; the ninth is `github.run` (amendment, 2026-12-12; accepted by maintainer buluoray on 2026-12-16, as recorded in https://github.com/kirodotdev/KiroCrew/pull/52595#issuecomment-7778219111). The entitlement `turns.unattended` is in [Installed Apps](#10-installed-apps). The gateway checks the entitlement before the scope: a missing
entitlement is 403 `entitlement_required`, and an entitlement without the scope is 403
`insufficient_scope`.

| Entitlement | What it lets the app do |
|---|---|
| `memory.read` | Request the scope `memory:read` |
| `memory.global` | Let the user turn on the grant's `memory_global`. Recall reads only Global memory, so it needs both `memory.read` and `memory.global` |
| `knowledge.read` | Request the scope `knowledge:read` |
| `workflows.run` | Request the scope `workflows:run` |
| `schedules.manage` | Request the scope `schedules:manage` |
| `notifications.send` | Request the scope `notifications:send` |
| `bots.create` | Hold the scope `bots:create`. Issued only to a grant of kind `installed`, while it holds that scope (amendment, 2026-12-21; accepted by maintainer Bolin Chen on 2026-12-22, as recorded in https://github.com/kirodotdev/KiroCrew/pull/56721#issuecomment-7940580569) |
| `quota.elevated` | Use the elevated quota tier |
| `github.run` | Hold the scope `github:run`. Issued only to a grant of kind `installed`, while it holds that scope (amendment, 2026-12-12; accepted by maintainer buluoray on 2026-12-16, as recorded in https://github.com/kirodotdev/KiroCrew/pull/52595#issuecomment-7778219111) |

**Local entitlements (proposed amendment, 2026-12-07).** Waiting for a maintainer's sign-off; it
replaces the sentence "In phase 1 the only entitlements are local-development ones, which an owner
sets for apps they registered on their own Kiro Crew."

In phase 1 the only entitlements are local ones. An app on the user's machine asks for them,
space separated, in the `entitlements` parameter of `GET /oauth/authorize`; a scope that needs one
may be asked only together with it. The owner gives all, some or none of them in the
`entitlements` field of the decision on that request, and gives none when the field is left out;
one the app did not ask for is 422 `entitlement_not_requested`. A scope that needs an entitlement
is given only with it. The owner can take one back with `PATCH /v1/crew/owner/grants/{id}`, and
the app's next call that needs it is 403 `entitlement_required`; adding one there is 422
`entitlement_not_held`. The access token carries the entitlements as `ent`, and the gateway keeps
only those the grant still holds on each request. Local authorization gives `memory.global` and
`quota.elevated` to no app yet. Review by Kiro starts in phase 2.

#### 3.3 The Responses subset

The rule has three parts:

1. Support what the user's Kiro Crew can do.
2. Refuse with 400 a field that would change what runs or what is stored: `tools` outside the
   manifest, `store: false`, an unsupported tool type, `prompt`.
3. Accept and ignore a field that only tunes generation or does bookkeeping, and list it in the
   response's `crew.ignored_parameters`. OpenAI SDKs and agent frameworks send more fields with each
   release; refusing them would break an app when it upgrades its SDK although Kiro Crew changed
   nothing.

| Field of `POST /v1/responses` | Handling |
|---|---|
| `model` | Required. For a delegated credential: the app's agent, or a Bot the grant allows. Anything else is 404 `model_not_found` |
| `input` | A string, or message items with roles `user`, `assistant`, `developer`, `system` and `input_text` content |
| `input_image`, `input_file` | Phase 2, per agent: reported in capabilities as `input_modalities`. An agent without the modality answers 422 `capability_unavailable`. `input_file` takes only a `file_id` from `POST /v1/files` |
| `function_call_output` | Supported when the agent has the `client_tools` capability |
| `mcp_approval_response` | Owner only: the user's own credential. A delegated credential and the embed credential both get 403 `approval_requires_first_party`; the embed credential answers only through the decision endpoint |
| `instructions` | Appended after the agent's own prompt; never replaces it |
| `conversation`, `previous_response_id` | Either one; both must point to the same conversation. Without either, a new conversation starts |
| `stream` | Server-sent events |
| `background` | Returns `queued` at once; read the result later or follow the event stream |
| `metadata` | At most 16 pairs, as in OpenAI |
| `tools` of type `function` or `mcp` | Must be a subset of the tools in the manifest the user consented to: same name, server URL, parameter schema and approval setting; `always` cannot become `never`. Any mismatch is 403 `tool_not_registered` |
| Other tool types | 400 `unsupported_tool_type` |
| `tool_choice` | `auto` or `none`; any other value is 400 |
| `store` | Only `true`; `false` is 400. Conversations always live in the user's Kiro Crew |
| `text.format` | `text` in phase 1; `json_schema` in phase 2, when the agent reports `structured_output`. Proposed amendment, 2026-12-18, in place of a failed turn with `structured_output_invalid`: the gateway does not rely on the reply's text. It gives the turn's session one tool, `submit_result`, whose input schema is the request's schema, and the prompt tells the agent to call it. Arguments that do not match the schema are answered as the tool's error, so the agent can call again in the same turn. The call runs without asking the owner, an app's turn included: it only hands the result to this turn, so it is the one exception to "every tool call waits for the owner", for that tool on that turn alone. On an engine that does not mark which calls are a sub-agent's, the call is approved as any other tool call of the turn is: in an app's turn it waits until the owner approves it once. An agent whose own spec withholds the kirocrew-core server, or that is given no tools at all, can never call the tool: it reports `structured_output` false and the request is 422 `capability_unavailable`. The answer's `output_text` is the last matching arguments, as JSON, each string redacted as reply text is (a result whose redaction would change a property name or break the schema is answered as the tool's error); the reply's own text is not sent. A turn that ends without a result is asked once more; with still none it is `incomplete`, `incomplete_details.reason` `output_schema_mismatch`, with no output. A turn that runs out of time is `incomplete`, reason `turn_time_limit`, and gives the last matching result when it handed one in. A schema outside the subset the gateway checks (at most 5 levels and 100 properties, and at most 64 KiB of schema and description together, a proposed limit; `oneOf`, `anyOf`, `$ref` and other keywords it cannot check) is 400 `invalid_request` |
| `crew.max_credits` | Amendment, 2026-12-22, accepted by maintainer buluoray on 2026-12-25, as recorded in https://github.com/kirodotdev/KiroCrew/pull/57541#issuecomment-8084440667. A soft cap, above 0, on the credits this request's own turns are billed: the first one, each continuation of it, and a second `json_schema` attempt. **With a cap, an error or a refusal is not retried automatically**: the first failure ends the request as `failed`, with the error and what was billed, and the caller decides whether to send it again. A turn that ended normally with its work unfinished, such as an empty reply or a promise to act with no action, is no error: it is continued as without a cap, until the cap is spent. Exception (amendment, 2027-01-02, accepted by maintainer buluoray on 2027-01-02, as recorded in https://github.com/kirodotdev/KiroCrew/pull/64075#issuecomment-8310655641, not built): item 10 of a Bot's [`behavior`](#a-bot-that-works-by-the-owners-instructions). When a person's message already waits on the session, that message runs in place of most such continuations, as without a cap, and the request is `completed`, its cap spent or not. The engine reports credits when a prompt ends, so a running prompt is not cut and the request can pass the cap by any amount. At the cap the request sends no further prompt; one that still needed one is `incomplete`, `incomplete_details.reason` `budget_exceeded`. What was billed is compared with the cap to nine decimal places: engines bill up to 17 decimals, and a running total is a float whose last digit can move. `usage.credits` is not rounded. It is not a limit on the total cost: what a sub-agent spends, and a sub-agent report, workflow result or wake that comes later, is handled as without a cap, and whatever of it runs is billed and not counted. One exception: a message steered into a prompt the request is already running is part of that prompt, so what it costs counts. Helpers the engine runs inside that prompt and bills with it count toward the cap. (amendment, 2026-12-25, accepted by maintainer buluoray on 2026-12-25, as recorded in https://github.com/kirodotdev/KiroCrew/pull/57541). A finished answer is `completed` over the cap too: read `usage.credits`. An agent whose engine does not report credits answers 422 `capability_unavailable`; when the engine is changed to such a one while the request waits, its next prompt is not sent and the response is `failed`, except that a `json_schema` result already handed in is given and the response is `completed`. Any other field in `crew` is 400 `unsupported_parameter` |
| `reasoning.summary` | Phase 2, off by default. Summaries only, never the raw reasoning |
| `prompt` | 400 `unsupported_parameter`. It points to a prompt template stored at OpenAI, which Kiro Crew cannot fetch |
| `include`, `truncation`, `service_tier`, `user`, `parallel_tool_calls`, `max_tool_calls`, `top_logprobs`, and other OpenAI fields the server does not know | Accepted and ignored; listed in `crew.ignored_parameters` |
| `temperature`, `top_p`, `max_output_tokens` | Accepted and ignored; listed in `crew.ignored_parameters`. The user's Kiro Crew picks the model and the quota |

The Response object carries `id`, `status` (`queued`, `in_progress`, `requires_action`, `completed`,
`failed`, `cancelled`, `incomplete`), `model`, `output`, `error`, `incomplete_details`,
`conversation`, `metadata` and `usage`. `requires_action` means the turn is waiting for the user to
answer an approval; it is not served yet, and such a turn reads `in_progress`. Output items are `message`, `function_call`, `mcp_call` (arguments and output as
summaries only), `mcp_approval_request` and, in phase 2, `reasoning`. `usage` is filled when token
counts are known and is `null` otherwise, never a made-up zero.

The stream sends the standard `response.*` lifecycle, output item, content part, text delta,
function call argument and `response.mcp_call.*` events, plus `error`. Crew-only events use a
`crew.` prefix (for example `crew.notice`); clients skip the ones they do not know. Each event's
`sequence_number` counts within that turn only and feeds
`GET /v1/responses/{id}?stream=true&starting_after=N`.

Tool progress and plan updates are not in this stream. The only tool events in it are the ones
Responses already has, the start and end of an MCP call. The record of each tool call
(`tool.called`, `tool.completed`) and the agent's plan (`plan.updated`) are in the conversation's
event stream only (see [Event stream](#5-event-stream)). A screen that shows the plan while text
streams opens both connections. The reason: this stream stays to events an OpenAI client already
knows, and tool records and plans have to be replayable by cursor after the turn's stream closed.

#### 3.4 Channels and work-ledger boards (proposed amendment, 2026-12-16)

Waiting for a maintainer's sign-off; until then none of it is accepted text. Every operation here is
planned: the gateway serves none of them yet.

A **channel** is a shared, append-only board where several Bots and people talk. A message is never
changed or deleted. A **work-ledger board** is a lead Bot's work ledger (the conductor's ledger that
`/api/work-ledger/*` serves to MCP tools today), opened on the Crew API so an app can show it.

1. **One door.** Crew Chat, the chat server the gateway starts as a subprocess behind it on
   `127.0.0.1`, stores the channels in SQLite (an insert-only events table and one cursor per member)
   and delivers new messages to the Bots through its shim and `deliver.py`. Its own interface is
   internal. An app, the dashboard and a Bot all reach channels only through these Crew API
   operations. The gateway calls the chat server with its own identity.
2. **MCP tools are the same operations.** Each Bot tool maps to one operation (`channel_create` to
   `POST /v1/crew/channels`, `channel_post` to `POST .../messages`, and so on). The tool calls the
   same handler and the same grant check as the HTTP call, so a Bot can do no more than the
   operation allows.
3. **Revocation needs no notice to arrive.** The gateway reads the grant store on every request, an
   MCP call included. Any key the chat server holds to deliver to a Bot is short-lived and renewed by
   the gateway, so a lost notice does not keep a revoked Bot or app in a channel.
4. **Who is woken.** Each Bot member sets `wake` to `mentions` (the default: woken only when a
   message names it in `mentions[]`) or `all` (woken by every message another member posts). A
   member that is not woken costs nothing. Wakes count toward the hourly wake limits of
   `POST /v1/crew/bots/{bot_id}/wake`. A message an app posts carries the app's own text, so
   when it would wake a Bot (a non-empty `mentions[]`, or a member whose `wake` is `all`) the
   app needs `bots:chat` as well as `bots:wake`, and the Bot's turn runs under the rules of
   `bots:chat`: the Bot's own tools and permissions, the grant's memory setting, and, for a
   grant issued to a third party's product, only a Bot whose every tool it runs without asking
   is read-only. A credential that lacks either scope wakes no Bot. The `bots:wake` consent text
   is unchanged: `POST /v1/crew/bots/{bot_id}/wake` still passes only a reference number.
5. **Two streams.** Each channel has its own event stream with an opaque cursor that keeps its
   shape when more than one gateway writes the channel. The same events are also sent on the
   instance stream of `GET /v1/crew/events`. A message event carries a preview, never the full
   text; the full text is read from `GET .../messages/{message_id}`. On a channel stream,
   `410 resync_required` carries `oldest_cursor` and `latest_cursor` instead of `oldest_seq` and
   `latest_seq`.
6. **Approvals.** A tool approval a Bot's channel turn waits on is announced on the channel as
   `approval.requested` and is answered at `POST /v1/crew/owner/approvals/{approval_id}/decision`,
   as any other.
7. **Stop and budget.** Anyone allowed may pause a channel or one Bot in it; only the owner resumes
   or sets a Bot's budget in a channel. A Bot that spends its budget is paused with reason
   `budget_exhausted` after its running turn ends.
8. **Limits.** A Bot may create any number of channels: a channel in which nobody posts runs
   nothing, and its turns are bounded by the wake limits and budgets. An app's grant keeps at
   most 1,000 channels it created, the number artifacts and conversations already use; past
   that, `POST /v1/crew/channels` is 403 `channel_limit_reached`, and closing does not make
   room, because a closed channel is kept. A stored message is at most 64 KiB (a proposal: the
   crew log line limit).
9. **Storage later.** Phase 1 of channels is one gateway on one machine. Sharing a channel across
   machines needs a shared append-only store with one writer per lane. The cursor and the
   operations do not change when the store does.

| Method | Path | Scope | Phase | Purpose |
|---|---|---|---|---|
| GET | `/v1/crew/channels` | `channels:read` | 2 | List channels |
| POST | `/v1/crew/channels` | `channels:write` | 2 | Create a channel |
| GET | `/v1/crew/channels/{channel_id}` | `channels:read` | 2 | Read a channel |
| PATCH | `/v1/crew/channels/{channel_id}` | `channels:write` | 2 | Change a channel's name, purpose, rules or memo |
| POST | `/v1/crew/channels/{channel_id}/close` | `channels:write` | 2 | Close a channel |
| GET | `/v1/crew/channels/{channel_id}/members` | `channels:read` | 2 | List a channel's members |
| POST | `/v1/crew/channels/{channel_id}/members` | `channels:write` | 2 | Add a member |
| PATCH | `/v1/crew/channels/{channel_id}/members/{member_id}` | `channels:write` | 2 | Change a member's role, admin mark or wake setting |
| DELETE | `/v1/crew/channels/{channel_id}/members/{member_id}` | `channels:write` | 2 | Remove a member, or leave |
| POST | `/v1/crew/channels/{channel_id}/members/{member_id}/read` | `channels:write` | 2 | Record how far a member has read |
| POST | `/v1/crew/channels/{channel_id}/messages` | `channels:write` | 2 | Post a message |
| GET | `/v1/crew/channels/{channel_id}/messages` | `channels:read` | 2 | Read messages after a cursor |
| GET | `/v1/crew/channels/{channel_id}/messages/{message_id}` | `channels:read` | 2 | Read one message in full |
| POST | `/v1/crew/channels/{channel_id}/messages/{message_id}/reactions` | `channels:write` | 2 | Add a reaction |
| DELETE | `/v1/crew/channels/{channel_id}/messages/{message_id}/reactions/{emoji}` | `channels:write` | 2 | Remove one's own reaction |
| GET | `/v1/crew/channels/{channel_id}/events` | `channels:read` | 2 | A channel's event stream |
| POST | `/v1/crew/channels/{channel_id}/pause` | `channels:manage` | 2 | Pause a channel |
| POST | `/v1/crew/channels/{channel_id}/members/{member_id}/pause` | `channels:manage` | 2 | Pause one Bot in a channel |
| GET | `/v1/crew/boards` | `work:read` | 2 | List boards |
| GET | `/v1/crew/boards/{board_id}` | `work:read` | 2 | Read a board |
| PATCH | `/v1/crew/boards/{board_id}` | `work:write` | 2 | Change a board's goal |
| GET | `/v1/crew/boards/{board_id}/items` | `work:read` | 2 | List a board's items |
| POST | `/v1/crew/boards/{board_id}/items` | `work:write` | 2 | Create an item |
| GET | `/v1/crew/boards/{board_id}/items/{item_id}` | `work:read` | 2 | Read an item and its history |
| POST | `/v1/crew/boards/{board_id}/items/{item_id}/bind` | machine owner, lead or worker Bot only (no app scope) | 2 | Hand an item to a worker |
| POST | `/v1/crew/boards/{board_id}/items/{item_id}/reports` | machine owner, lead or worker Bot only (no app scope) | 2 | A worker's report |
| POST | `/v1/crew/boards/{board_id}/items/{item_id}/decision` | machine owner, lead or worker Bot only (no app scope) | 2 | The lead's next instruction |
| POST | `/v1/crew/boards/{board_id}/items/{item_id}/verdict` | machine owner, lead or worker Bot only (no app scope) | 2 | Record a check's result |
| POST | `/v1/crew/boards/{board_id}/items/{item_id}/close` | machine owner, lead or worker Bot only (no app scope) | 2 | Close an item |
| GET | `/v1/crew/boards/{board_id}/events` | `work:read` | 2 | A board's event stream |

Owner operations for channels and boards:

| Method | Path | Caller | Phase | Purpose |
|---|---|---|---|---|
| POST | `/v1/crew/owner/channels/pause-all` | owner | 2 | Pause every channel |
| POST | `/v1/crew/owner/channels/{channel_id}/resume` | owner | 2 | Resume a channel |
| POST | `/v1/crew/owner/channels/{channel_id}/members/{member_id}/resume` | owner | 2 | Resume one Bot in a channel |
| PATCH | `/v1/crew/owner/channels/{channel_id}/members/{member_id}/budget` | owner | 2 | Set a Bot's budget in a channel |
| GET | `/v1/crew/owner/channel-invitations` | owner | 3 | Invitations for the owner's Bots |
| POST | `/v1/crew/owner/channel-invitations/{invitation_id}/decision` | owner | 3 | Accept or decline an invitation |
| POST | `/v1/crew/owner/boards/{board_id}/items/{item_id}/steer` | owner | 2 | Tell a worker something |

#### 3.5 Tool call details (amendment, 2026-12-23)

Accepted by maintainer buluoray on 2026-12-23, as recorded in
https://github.com/kirodotdev/KiroCrew/pull/57559#issuecomment-8002341184.

A client that shows the owner's chat needs more of a tool call
than its name and its texts: whether it failed, which files it touched, what it changed. The engines
already say this over the Agent Client Protocol (ACP), so the gateway passes it on, under the names and
values ACP gives it. The fields are added under `crew`; no field changes its meaning, and a top-level
`status` still says whether a call or a turn ended, not how.

| Where | Field | Meaning |
|---|---|---|
| `mcp_call`, in the chat's stream and its items | `crew.tool_call_id` | The engine's id of the call |
| | `crew.kind`, `crew.status` | The kind of tool, and the engine's last status of the call: `pending`, `in_progress`, `completed` or `failed` |
| `mcp_call`, in the stream only | `crew.input`, `crew.input_truncated` | The input object. Null with `input_truncated` true when it is over 1,000,000 bytes of JSON, the limit the input's text form already has, 10,000 keys and values, or 32 levels |
| | `crew.diffs`, `crew.diffs_truncated`, `crew.locations`, `crew.locations_truncated` | The edits (`path`, `old_text`, `new_text`) and the files (`path`, `line`), each up to 262,144 bytes and 1,024 entries a call. An edit past those bytes keeps its path and has null texts; a file past them, or with a path over 4,096 characters, is left out. Edits or files over the limits of `crew.input` cannot be redacted together: the edits then have no texts, and the files are null. The input, the edits and the files share one limit for a turn, 8,388,608 bytes with the approvals' options. Each is weighed on its own, the smallest of a call first, and only one that does not fit is left out; edits then keep their paths while these fit. No other field, item or reply text is cut for them |
| | `crew.output_truncated`, `crew.output_bytes` | Whether the output was cut, and the size of the output text the engine sent, after it is redacted in full, images not counted. The size is null when the engine marked that output as cut |
| The stream's `Response` | `crew.stop_reason` | Why the engine ended the turn, in its own word |
| `mcp_approval_request` in the stream, and the Owner approval | `crew.tool_call_id`, `crew.tool_call_id_truncated`, `crew.options`, `crew.options_truncated` | The call the approval is for, and the options the engine offered (`id`, `kind`, `label`), up to 16,384 bytes. That limit protects the gateway's memory; the largest of 136 lists recorded from 12 engines takes 326 bytes. Past it long labels go first, then other options from the end, and `options_truncated` is true. The first option that allows and the first that rejects always stay, each with the `kind` it is answered as when the engine gave none. When no option can stay, `options` is null with `options_truncated` true, never an empty list. They are for display: an answer is still `allow` or `deny` |
| The Owner approval | `crew.chat` | The chat that raised it, by the id `GET /v1/crew/chats` lists |
| | `crew.marks` | Amendment of 2026-12-31, proposed: what the approval card warns of beside the tool, null for nothing. `safety_flagged`: the engine's own safety check found the call unsafe; `aws_first_use`: the first use of an AWS account and role; `cannot_be_undone`: why the cloud command cannot be undone, or null. A client shows it before it asks for an answer. Why the check flagged a call is not given: those words quote the call, and only the chat's own card shows them |

1. A field the engine did not give is null, and so is every field but `crew.tool_call_id` of a call
   saved before this amendment. Nothing is guessed: a call whose output reads like an error is `failed` only when the
   engine said so. Old chats are not migrated.
   A `_truncated` flag tells what a null means. True: the engine gave it, and some or all of it is left
   out. False: nothing is left out, so a null was never given. Null: the gateway holds no details of the
   call or the request, as in the chat's items, for a call of point 5, or after a restart. A `kind` or a
   `stop_reason` over 64 characters is cut and ends in "…". `output_truncated` is null too when the
   gateway does not know.
   Large data is only in the live stream, not in the history. The stream and its resume read the
   gateway's memory, never the chat's file. A saved row keeps only `kind` and `status`, at most 128 bytes
   more than before; in the chat's items the other fields are null, and `arguments` and `output` still
   give the texts. A client that wants an edit after the turn keeps it from the stream.
   A chat's file reaches its size limits sooner by those few bytes a row: its rotation at 10 MiB, after
   which the older rows are in the archive until it expires, the refusal at 5 MiB to edit an earlier
   message while subagents run, and a Bot's last-words preview from the last 256 KiB.
2. Every text of these fields is redacted in full, whatever the owner's redaction setting, in the
   owner's own dashboard session too. The input, the edits, the files and the options are each redacted
   whole before any part is left out for its size, then value by value, names too. A part the redactor
   cannot settle is replaced by a mark and never sent.
3. A call that was denied, cancelled or interrupted keeps the last status the engine gave it. When the
   gateway itself ended the turn, `crew.stop_reason` is null.
4. Only the machine owner gets these fields. A
   [remote owner credential](#remote-owner-credential) with `approvals:answer` gets those of the
   Owner approval too (accepted amendment, 2026-12-22). `POST /v1/responses` and the routes an app credential
   can call do not have them, and an app reads the feature `tool_call_details` of
   `GET /v1/crew/capabilities` as `false`.
5. A call has the same id in the stream, in the items and on its approval. When two calls of one turn
   have ids that redact to the same text, neither has these details from then on, and an approval raised
   after that names no call. The same holds for a call past the first 512 of its turn, and for one whose
   id is over 1,024 bytes: the gateway tracks no more.
6. An approval's fields are kept in memory only, so they are null after a gateway restart.

#### 3.6 Teammate reads of chats (amendment, 2026-12-23)

Accepted by maintainer buluoray on 2026-12-24, as recorded in
https://github.com/kirodotdev/KiroCrew/pull/58064#issuecomment-8046725755, and by maintainer
Bolin Chen on 2026-12-25, as recorded in
https://github.com/kirodotdev/KiroCrew/pull/58064#issuecomment-8080285062. A person the machine owner let into a Shared Crew sees the
owner's live chats in the dashboard. These rules let a client they use read the same chats.

1. A Shared Crew teammate, a person the machine owner let into this Kiro Crew, may call
   `GET /v1/crew/chats` and `GET /v1/crew/chats/{chat_id}/items`. They are identified as the dashboard
   identifies them, on the same address; no new credential is issued. Every other Crew API route
   answers them as before. `GET /v1/crew/chats/{chat_id}/stream` stays 403 `owner_only`, so a client
   reads the items again for a turn's reply once the turn has ended.
2. A teammate is listed the live chats the dashboard shows them, whoever started them, except an
   incognito or temporary chat, a chat an app owns, a chat a messaging channel started and the
   short-lived chat of an API turn. The machine owner's list and an app's list do not change.
3. A chat that is not listed to the teammate is 404 `not_found`, with the same body as an id that was
   never given out.
4. What a teammate reads is redacted whatever the owner's redaction setting is, each title and each
   saved row on its own. A title that may have been cut before it was saved is null for a teammate:
   one of 80 characters or more, or one that holds an ellipsis character or a redaction placeholder.
5. The [tool call details](#35-tool-call-details-amendment-2026-12-23) are null for a teammate, but
   for `crew.tool_call_id`. The dashboard does not send a teammate these fields. The `output` of a tool
   call is null and its `arguments` are empty for a teammate, whether the call had them or not. Its
   `name` is the tool's recorded name, or `tool`, never the call's title, and the `error` of a refused
   call is `refused` with no reason, because the title of a shell call is its command. So a teammate
   reads which tool was called and whether the call was refused. The dashboard shows them more. Any other text of a tool call
   that holds the gateway's cut mark, `crew.tool_call_id` included, is given as that mark alone.
6. Each request checks again that the caller is still a teammate and that the chat is still listed to
   them. For a teammate who comes through the Kiro relay, the relay decides whether the person still
   has access.
7. These routes only read. This amendment gives a teammate no way to send to, stop, change, close or
   create a chat, or to answer an approval or a question.

### 4. Errors, request id, quota headers, idempotency

#### 4.1 Error shape and codes

One body for every error, shaped like OpenAI's:

```json
{"error": {"type": "permission_error", "code": "insufficient_scope",
           "message": "needs responses:write", "param": null, "request_id": "req_…"}}
```

Every refusal under `/v1/` uses this body, including refusals from middleware (credential checks,
tier checks, rate limits), so a client parses one format. The one exception is
`/v1/chat/completions`: it is frozen as it is, so the refusals it already has keep their shape and
status. The body can carry extra fields:
`entitlement`, `oldest_seq` and `latest_seq` (`oldest_cursor` and `latest_cursor` on a channel or board stream, planned), `retry_after`, `final`, and `limit` (which
concurrency or wake limit was hit).

| HTTP | `type` | `code` | When |
|---|---|---|---|
| 400 | `invalid_request_error` | `invalid_request` | Malformed field |
| 400 | `invalid_request_error` | `unsupported_parameter`, `unsupported_tool_type` | A refused field or tool type |
| 400 | `invalid_request_error` | `model_unavailable`, `model_switch_refused` | Proposed, 2026-12-23: on `PATCH /v1/crew/chats/{chat_id}`, the chat's agent engine does not serve the language model in `llm`, or refused it. `model_unavailable` also on `POST /v1/crew/chats`, for `llm`; no chat is made (amendment, 2027-01-02, accepted by maintainer buluoray on 2027-01-01, as recorded in https://github.com/kirodotdev/KiroCrew/pull/64007#issuecomment-8302197901) |
| 400 | `invalid_request_error` | `invalid_scope` | Owner tier only: the `scopes` of an approval on `POST /v1/crew/owner/grant-requests/{request_id}/decision` are empty, repeat a scope, or name a scope the app did not ask for |
| 400 | `invalid_request_error` | `invalid_answer` | Owner tier only, proposed amendment, 2026-12-23: on `POST /v1/crew/owner/questions/{question_id}/answer`, the answer does not fit the question, which goes on waiting |
| 400 | `invalid_request_error` | `decision_final_unconfirmed`, `decision_answer_invalid` | Owner tier only, amendment, 2027-01-01, accepted by maintainer buluoray on 2027-01-01, as recorded in https://github.com/kirodotdev/KiroCrew/pull/63667#issuecomment-8286269154: on `POST /v1/crew/owner/decision-cards/{card_id}/answer`, the answer is final and `confirm_final` is not `true`, or the card has no such answer; nothing is sent and the card stays open |
| 400 | `invalid_request_error` | `setting_not_available` | Owner tier only, accepted amendment, 2026-12-29: a key sent to `PATCH /v1/crew/owner/settings` is not on the list; `param` names it and nothing is saved |
| 401 | `authentication_error` | `invalid_token` | Missing credential, or a bad signature or expiry. Refresh the token and retry once |
| 401 | `authentication_error` | `token_revoked`, `third_party_disabled` | The grant was revoked, or the user turned off third-party access. Accepted, 2026-12-22: also the grant of a [remote owner credential](#remote-owner-credential) that was paused, renewed or ended while the request was read; the next request gets its own code |
| 401 | `authentication_error` | `stale_session_reauth` | Owner tier only: this first-party session signed in before an owner was configured; sign in again |
| 403 | `permission_error` | `entitlement_required` | The app lacks the entitlement this capability needs; the body's `entitlement` names it. Checked before the scope |
| 403 | `permission_error` | `insufficient_scope` | Missing scope. The user can grant it on the consent page. Accepted, 2026-12-22: also a Bot field or a Bot a [remote owner credential](#remote-owner-credential) may not change, which no scope gives it |
| 403 | `permission_error` | `owner_only` | A delegated, embed or local app credential called an Owner endpoint, or a Public endpoint currently restricted to the owner (`POST /v1/responses`). A valid credential refused by the app API allowlist gets this permission error too, without a `WWW-Authenticate` challenge. Accepted, 2026-12-22: also a [remote owner credential](#remote-owner-credential) on a route outside its list |
| 403 | `permission_error` | `approval_requires_first_party` | A delegated credential tried to answer an approval |
| 403 | `permission_error` | `tool_not_registered` | A tool in the request is not in the grant's manifest |
| 403 | `permission_error` | `command_refused` | Amendment, 2026-12-12, accepted by maintainer buluoray on 2026-12-16, as recorded in https://github.com/kirodotdev/KiroCrew/pull/52595#issuecomment-7778219111: on `POST /v1/crew/github/commands/{command_id}`, the installed App may not run this command now; the body's `reason` says which check refused it |
| 403 | `permission_error` | `connector_definition_changed` | The app's manifest changed its tools or permissions and the user has not consented again. The grant is paused with `pause.by: reconsent` and returns only this code |
| 403 | `permission_error` | `grant_paused` | The grant is paused by the user, by the gateway's monitor, or because the app lost an entitlement. It is 403 and not 429: waiting does not help, and SDKs retry 429 by themselves |
| 403 | `permission_error` | `use_responses_api` | A delegated credential called `/v1/chat/completions` |
| 403 | `permission_error` | `comment_limit_reached` | The artifact holds the most comments it can, and none of the app's own comments can make room. Not 409 or 429: waiting does not help |
| 403 | `permission_error` | `artifact_limit_reached` | Proposed, 2026-12-13: on `POST /v1/crew/artifacts`, the app's grant keeps 1,000 artifacts. A delete makes room. Not 429: waiting does not help |
| 403 | `permission_error` | `schedule_limit_reached` | Proposed, 2026-12-16: on `POST /v1/crew/schedules`, the app's grant keeps 20 schedules. A delete makes room. Not 429: waiting does not help |
| 403 | `permission_error` | `cron_disabled` | Proposed, 2026-12-18: on `POST /v1/crew/schedules`, this machine's policy turns scheduled jobs off (`capabilities.cron`); nothing is written. Not 429: waiting does not help |
| 403 | `permission_error` | `conversation_limit_reached` | On `POST /v1/conversations`: the app's grant keeps 1,000 conversations with no turn in them. A turn in one or a delete makes room. Not 429: waiting does not help |
| 403 | `permission_error` | `file_storage_full` | Proposed, 2026-12-16: on `POST /v1/files`, the grant's files hold 512 MiB, the ceiling of one dashboard upload, each file counting at least 64 KiB. A delete makes room. Not 429: waiting does not help |
| 403 | `permission_error` | `inbound_webhook_limit_reached` | Proposed, 2026-12-25: on `POST /v1/crew/inbound-webhooks`, this Kiro Crew keeps 100 webhook tokens, the dashboard's own limit. A delete makes room. Not 429: waiting does not help |
| 403 | `permission_error` | `channel_limit_reached` | Planned, proposed amendment, 2026-12-16: on `POST /v1/crew/channels`, the app's grant keeps 1,000 channels it created. Not 429: waiting does not help |
| 403 | `permission_error` | `not_bound` | Planned, proposed amendment, 2026-12-16: a worker reported on a work-ledger item it is not bound to |
| 403 | `permission_error` | `lts_gate_closed` | Proposed, 2026-12-28: an LTS build whose Kiro sign-in was lost while it runs refuses every method on every path under `/v1/` until the owner signs in again. `/v1/chat/completions` is refused too, and answers in its own shape |
| 403 | `permission_error` | `locked_by_policy` | Owner tier only, accepted amendment, 2026-12-29: on `PATCH /v1/crew/owner/settings`, this machine's policy does not allow the harness, or this build fixes the setting; nothing is saved |
| 403 | `permission_error` | `origin_not_allowed` | Proposed, 2026-12-23: on `POST /v1/crew/chats`, `POST /v1/crew/chats/{chat_id}/messages`, `POST /v1/crew/chats/{chat_id}/cancel` and the `DELETE` and `POST` under `/v1/crew/chats/{chat_id}/queue`, the `Host` header, or the `Origin` of a request that a bearer token alone does not carry, is not one this Kiro Crew serves. On the web address of an app or of a relayed Crew, and for a request the HTTP server itself refuses, the answer is not this error object (`/cancel` here: amendment, 2026-12-23, accepted by maintainer buluoray on 2026-12-25, as recorded in https://github.com/kirodotdev/KiroCrew/pull/58448#issuecomment-8084420224, and by maintainer Bolin Chen on 2026-12-27, as recorded in https://github.com/kirodotdev/KiroCrew/pull/58448#issuecomment-8137010831). On `POST /v1/crew/chats/{chat_id}/continue` too (amendment, 2027-01-02, accepted by maintainer buluoray on 2027-01-01, as recorded in https://github.com/kirodotdev/KiroCrew/pull/64007#issuecomment-8302197901, not built) |
| 404 | `not_found_error` | `not_found`, `model_not_found` | Missing, or the caller may not know it exists |
| 404 | `not_found_error` | `idempotency_result_gone` | Proposed, 2026-12-03: the first result of this `Idempotency-Key` is no longer kept; it is not run again. Proposed, 2026-12-25: on the two `POST`s under `/v1/crew/inbound-webhooks` it is never kept, since it holds a secret |
| 404 | `not_found_error` | `message_not_waiting` | Amendment, 2026-12-23, accepted by maintainer buluoray on 2026-12-30, as recorded in https://github.com/kirodotdev/KiroCrew/pull/62923#issuecomment-8231503090: on the operations that name a message under `/v1/crew/chats/{chat_id}/queue`, no such message waits: a turn took it, it was taken back, or it was never there. To an app with `chats:write` it also answers a message that waits but that the app did not queue (amendment, 2026-12-31, accepted by maintainer buluoray on 2026-12-31, as recorded in https://github.com/kirodotdev/KiroCrew/pull/63411#issuecomment-8273555400) |
| 404 | `not_found_error` | `decision_card_not_found` | Owner tier only, amendment, 2027-01-01, accepted by maintainer buluoray on 2027-01-01, as recorded in https://github.com/kirodotdev/KiroCrew/pull/63667#issuecomment-8286269154: under `/v1/crew/owner/decision-cards`, no open card has that id, or the card was opened again since, or it names no such picture |
| 405 | `invalid_request_error` | `method_not_supported` | A method this API does not support |
| 409 | `conflict_error` | `response_in_progress` | The conversation already has a turn running |
| 409 | `conflict_error` | `chat_read_only` | Proposed, 2026-12-23: on `POST /v1/crew/chats/{chat_id}/messages` and `POST /v1/crew/chats/{chat_id}/queue/{message_id}/run`, the chat shows a finished record and takes no message |
| 409 | `conflict_error` | `message_already_in_chat` | Amendment, 2026-12-23, accepted by maintainer buluoray on 2026-12-30, as recorded in https://github.com/kirodotdev/KiroCrew/pull/62923#issuecomment-8231503090: on `DELETE /v1/crew/chats/{chat_id}/queue/{message_id}`, the chat already shows the message, among those the gateway holds in memory, so it can no longer be taken back |
| 409 | `conflict_error` | `chat_busy` | Amendment, 2026-12-23, accepted by maintainer buluoray on 2026-12-30, as recorded in https://github.com/kirodotdev/KiroCrew/pull/62923#issuecomment-8231503090, for these three operations; the request can work after `Retry-After` seconds. On `POST /v1/crew/chats/{chat_id}/messages` with `when_busy: queue`, a scheduled job holds the chat's session and the chat has no turn of its own; nothing was sent. On `DELETE /v1/crew/chats/{chat_id}/queue/{message_id}`, the message is being run by `POST /v1/crew/chats/{chat_id}/queue/{message_id}/run`; it was not taken back. On that `POST`, the chat compacts, a typed `/compact` included, a stop is already under way, or the chat changed during the request; no turn of the chat was stopped. It also answers an app with `chats:write`: on `POST /v1/crew/chats/{chat_id}/close`, a turn runs in its chat or a message the owner queued waits there; on that `POST` of run, a turn the app did not start runs, or the owner's steer is being sent to the app's turn; nothing was stopped (amendment, 2026-12-31, accepted by maintainer buluoray on 2026-12-31, as recorded in https://github.com/kirodotdev/KiroCrew/pull/63411#issuecomment-8273555400) |
| 409 | `conflict_error` | `chat_busy` | Amendment, 2027-01-02, accepted by maintainer buluoray on 2027-01-01, as recorded in https://github.com/kirodotdev/KiroCrew/pull/64007#issuecomment-8302197901, not built: on `POST /v1/crew/chats/{chat_id}/continue`, a turn of the chat runs, waits for an approval, waits to be tried again by itself, or is being stopped; no turn was started, and the request can work after `Retry-After` seconds |
| 409 | `conflict_error` | `slot_queue_pending`, `slot_subagents_running`, `slot_approval_pending`, `crew_paused` | Amendment, 2027-01-02, accepted by maintainer buluoray on 2027-01-01, as recorded in https://github.com/kirodotdev/KiroCrew/pull/64007#issuecomment-8302197901, not built: on `POST /v1/crew/chats/{chat_id}/continue`, a message waits in the chat's queue, a sub-agent of the chat works or waits, an approval that a turn waits on is open although no turn runs, or Pause all holds the chat; no turn was started, and the request can work once that is over |
| 409 | `conflict_error` | `slot_empty`, `session_start_repeat`, `app_message_replay_refused`, `chat_read_only` | Amendment, 2027-01-02, accepted by maintainer buluoray on 2027-01-01, as recorded in https://github.com/kirodotdev/KiroCrew/pull/64007#issuecomment-8302197901, not built: on `POST /v1/crew/chats/{chat_id}/continue`, the chat has nothing to continue, its session failed to start twice in a row, its last request came from an app and may not run again, or it only shows a finished record; waiting does not help |
| 409 | `conflict_error` | `chat_closed` | Amendment, 2026-12-31, accepted by maintainer buluoray on 2026-12-31, as recorded in https://github.com/kirodotdev/KiroCrew/pull/63411#issuecomment-8273555400: on `POST /v1/crew/chats/{chat_id}/messages`, an app sends to its own chat after it was closed; nothing is sent |
| 409 | `conflict_error` | `schedule_running` | Proposed, 2026-12-16: on `POST /v1/crew/schedules/{schedule_id}/run`, a run of the schedule has not ended yet |
| 409 | `conflict_error` | `turn_in_flight`, `slot_subagents_running`, `session_rebound` | Proposed, 2026-12-23: on `PATCH /v1/crew/chats/{chat_id}`, a turn or a sub-agent runs in the chat, or something else changed it at the same time; nothing was changed, and the same request can work later |
| 409 | `conflict_error` | `crewmate_harness_unavailable`, `chat_read_only` | Proposed, 2026-12-23: on `PATCH /v1/crew/chats/{chat_id}`, the engine of the Bot's chat cannot run, or the chat has no saved file of its own: it continues another transcript, only shows a saved run, was never saved, or was deleted. Waiting does not help; a new chat that was never saved needs a message first |
| 409 | `conflict_error` | `approval_already_resolved` | Someone answered first; the body's `final` carries the result |
| 409 | `conflict_error` | `question_already_resolved` | Owner tier only, proposed amendment, 2026-12-23: the question no longer waits; the body carries its `state` and, when there is one, `ended_reason` |
| 409 | `conflict_error` | `decision_card_answering`, `decision_card_answered` | Owner tier only, amendment, 2027-01-01, accepted by maintainer buluoray on 2027-01-01, as recorded in https://github.com/kirodotdev/KiroCrew/pull/63667#issuecomment-8286269154: under `/v1/crew/owner/decision-cards`, an answer to the card is being sent, or the chat has another answer to it |
| 409 | `conflict_error` | `changed_since_preview`, `changed_since_apply`, `stale_revision`, `card_busy`, `file_pending_review`, `undo_incomplete` | Proposed, 2026-12-18: on `POST /v1/crew/owner/cards/{card_id}/decision`, what the card changes is no longer what it showed (nothing was written), what it wrote was changed afterwards (its undo is refused), the card was revised after the revision sent, another step of it is running, a step's write waits on a settings-file edit the owner has not reviewed, or an undo ran but what it removes is still there. `file_pending_review` also on `PATCH /v1/crew/owner/settings` (accepted amendment, 2026-12-29), for the same wait; nothing is saved |
| 409 | `conflict_error` | `inbound_webhook_expired` | Proposed, 2026-12-25: on `POST /v1/crew/inbound-webhooks/{webhook_id}/rotate`, its `expires_at` has passed. Nothing is changed; delete it and make another. A retry gains nothing |
| 409 | `conflict_error` | `settings_changed` | Owner tier only, accepted amendment, 2026-12-29: on `PATCH /v1/crew/owner/settings`, a listed setting changed since the `version` sent; read again before you retry. Nothing is saved |
| 409 | `conflict_error` | `config_overlay_owned` | Owner tier only, accepted amendment, 2026-12-29: on `PATCH /v1/crew/owner/settings`, `config.local.json` decides this setting and would override the saved value; nothing is saved |
| 409 | `conflict_error` | `acp_backend_sandbox_refused` | Owner tier only, accepted amendment, 2026-12-29: on `PATCH /v1/crew/owner/settings`, the harness that `agent.acp_backend` would make new sessions use cannot start in this machine's sandbox; nothing is saved |
| 409 | `conflict_error` | `idempotency_key_in_use` | Proposed, 2026-12-03: a request with the same `Idempotency-Key` and the same body is still running; with `Retry-After`. On `POST /v1/responses` the body's `response_id` names the turn once it can be read back |
| 409 | `conflict_error` | `grant_request_already_resolved` | Owner tier only: the grant request named on `POST /v1/crew/owner/grant-requests/{request_id}/decision` was already answered |
| 409 | `conflict_error` | `ambiguous_slug` | Owner tier only, proposed amendment, 2026-12-18: several Bots share the slug in the path of `/v1/crew/owner/bots/{slug}`; the `member` query parameter names the one meant |
| 409 | `conflict_error` | `approval_mode_unset`, `member_pin_mismatch`, `member_binding_missing`, `member_slot_conflict`, `changed_since_apply` | Owner tier only, amendment, 2026-12-23, accepted by maintainer Bolin Chen on 2026-12-24, as recorded in https://github.com/kirodotdev/KiroCrew/pull/57681#issuecomment-8026302713: on `POST /v1/crew/owner/bots/{slug}/wake`, the Bot has no approval mode (`param` is `approval_mode`, the field to set on `PATCH /v1/crew/owner/bots/{slug}`), or its own chat could not be opened: another Bot holds it, its binding is lost, or another session holds its place. `changed_since_apply`: the Bot, its approval mode or its chat changed during the request; send it again. Nothing ran |
| 409 | `conflict_error` | `channel_paused`, `channel_closed` | Planned, proposed amendment, 2026-12-16: a Bot posted in a paused channel, or anyone posted or added a member in a closed one |
| 409 | `conflict_error` | `artifact_conflict` | Proposed, 2026-12-23: on `PATCH /v1/crew/artifacts/{artifact_id}` with `expected_token`, the content changed since the read that gave the token. Nothing was written; read the artifact again |
| 409 | `conflict_error` | `name_taken` | Proposed, 2026-12-16: on `POST /v1/crew/bot-messaging/channels`, a Kiro bot messaging channel of that name exists |
| 409 | `conflict_error` | `bot_file_required`, `invalid_spec` | Owner tier only, amendment, 2026-12-23, accepted by maintainer buluoray on 2026-12-25, as recorded in https://github.com/kirodotdev/KiroCrew/pull/58055#issuecomment-8084295684, and by maintainer bolichen97 on 2026-12-29, as recorded in https://github.com/kirodotdev/KiroCrew/pull/58055#issuecomment-8197126058: on `/v1/crew/owner/bots/{slug}/mcp-servers`, the Bot has no agent file of its own to hold a server, or that file is not a valid agent (a server's `autoApprove` that is not a list of tool names counts) |
| 409 | `conflict_error` | `name_taken`, `stale_revision` | Owner tier only, amendment, 2026-12-29, accepted by maintainer buluoray on 2026-12-30, as recorded in https://github.com/kirodotdev/KiroCrew/pull/62755#issuecomment-8224953918: on a write under `/v1/crew/owner/bots/{slug}/mcp-servers`, the server name is used, or the Bot's file changed since the read. Nothing was written |
| 410 | `resync_required_error` | `resync_required` | The event cursor is stale or untrustworthy; the body carries `oldest_seq` and `latest_seq` |
| 413 | `invalid_request_error` | `payload_too_large` | Input too large |
| 415 | `invalid_request_error` | `unsupported_media_type`, `unsupported_content_encoding` | Proposed, 2026-12-23: on `POST /v1/crew/chats`, `POST /v1/crew/chats/{chat_id}/messages` and `POST /v1/crew/chats/{chat_id}/cancel`, a body whose `Content-Type` is not JSON, or a compressed body; on `PATCH /v1/crew/chats/{chat_id}` (proposed, 2026-12-25: and on the `POST`s under `/v1/crew/inbound-webhooks`), the first only; on `POST /v1/crew/owner/bots/{slug}/wake` (Owner tier; amendment, 2026-12-23, accepted by maintainer Bolin Chen on 2026-12-24, as recorded in https://github.com/kirodotdev/KiroCrew/pull/57681#issuecomment-8026302713), a body not declared `application/json`. (`/cancel` here: amendment, 2026-12-23, accepted by maintainer buluoray on 2026-12-25, as recorded in https://github.com/kirodotdev/KiroCrew/pull/58448#issuecomment-8084420224, and by maintainer Bolin Chen on 2026-12-27, as recorded in https://github.com/kirodotdev/KiroCrew/pull/58448#issuecomment-8137010831). On `POST /v1/crew/owner/questions/{question_id}/answer` too, where the answer to a compressed body is not this error object. On `POST /v1/crew/chats/{chat_id}/continue` too, for both (amendment, 2027-01-02, accepted by maintainer buluoray on 2027-01-01, as recorded in https://github.com/kirodotdev/KiroCrew/pull/64007#issuecomment-8302197901, not built) |
| 422 | `invalid_request_error` | `idempotency_key_reused` | The same `Idempotency-Key` with a different body |
| 422 | `capability_error` | `capability_unavailable` | The agent or this Kiro Crew cannot do it |
| 422 | `invalid_request_error` | `entitlement_not_requested`, `entitlement_not_held` | Owner tier only, proposed amendment, 2026-12-07: a decision gives an entitlement the app did not ask for, or an update adds one the grant does not hold |
| 429 | `rate_limit_error` | `rate_limited` | Too many requests; with `Retry-After` |
| 429 | `rate_limit_error` | `concurrency_limit` | A concurrency limit was hit; `limit` says which: `turns` (running and queued turns are full) or `event_streams` (too many event streams). With `Retry-After` |
| 429 | `rate_limit_error` | `wake_queue_full` | Owner tier only, amendment, 2026-12-23, accepted by maintainer Bolin Chen on 2026-12-24, as recorded in https://github.com/kirodotdev/KiroCrew/pull/57681#issuecomment-8026302713: on `POST /v1/crew/owner/bots/{slug}/wake`, 10 refs already wait for the Bot (`limit` is `waiting_wakes`); they stay. With `Retry-After` |
| 429 | `rate_limit_error` | `quota_exhausted` | The grant's credit quota is used up; `Retry-After` runs until the quota resets |
| 429 | `rate_limit_error` | `notification_limited` | The grant's notification limit is reached; with `Retry-After` |
| 500 | `server_error` | `internal_error` | Gateway error. Retry with the same `Idempotency-Key` |
| 500 | `server_error` | `config_unreadable` | Owner tier only, proposed amendment, 2026-12-23: on `GET /v1/crew/owner/settings`, the settings file could not be read. Also on `PATCH /v1/crew/owner/settings` (accepted amendment, 2026-12-29): nothing is saved, unless the message says the settings were saved and only the read after it failed. The same holds for an `internal_error` there |
| 500 | `server_error` | `config_write_failed` | Owner tier only, accepted amendment, 2026-12-29: on `PATCH /v1/crew/owner/settings`, the settings file could not be written; nothing is saved |
| 503 | `server_error` | `setup_marker_write_failed` | Owner tier only, accepted amendment, 2026-12-29: on `PATCH /v1/crew/owner/settings`, the settings were saved, but the record that first setup is complete was not; read again before you retry |
| 503 | `server_error` | `instance_unavailable` | The user's Kiro Crew is offline |
| 503 | `server_error` | `prune_in_progress` | Proposed, 2026-12-28: the gateway is still tidying the Bot roster after a start, and the request waited 60 seconds for it. This holds every method but `GET`, `HEAD` and `OPTIONS` on every path under `/v1/`, and those three too on `/v1/crew/bots`, `/v1/crew/owner/bots` and every path under them. `/v1/chat/completions` is refused too, and answers in its own shape |
| 503 | `server_error` | `audit_unavailable` | Owner tier only, proposed amendment, 2026-12-18: on `PATCH /v1/crew/owner/bots/{slug}`, a change that gives the Bot more trust could not be recorded, so it was not made. Also on `GET /v1/crew/owner/settings` (proposed amendment, 2026-12-23), when the security event log cannot start. Also on `PATCH /v1/crew/owner/settings` (accepted amendment, 2026-12-29), when the change could not be recorded; nothing is saved |
| 503 | `server_error` | `capabilities_unavailable` | Owner tier only, amendment, 2026-12-23, accepted by maintainer buluoray on 2026-12-25, as recorded in https://github.com/kirodotdev/KiroCrew/pull/58055#issuecomment-8084295684, and by maintainer bolichen97 on 2026-12-29, as recorded in https://github.com/kirodotdev/KiroCrew/pull/58055#issuecomment-8197126058: on `/v1/crew/owner/bots/{slug}/mcp-servers`, the Bot's agent file could not be read |

Both `type` and `code` are open sets: a client treats an unknown `code` by its HTTP status.

Every 401 carries the header `WWW-Authenticate: Bearer error="invalid_token"` (RFC 6750), so a
client can tell "get a new credential" from "no permission".

OpenAI SDKs retry 408, 409, 429 and 5xx by themselves. Three errors gain nothing from that, and a
client turns the retry off or handles them itself:

1. 409 `response_in_progress`: wait for the turn to end (`turn.completed` on the event stream).
2. 403 `grant_paused`: the user has to resume the grant. `GET /v1/crew/grant` gives the reason.
   Accepted amendment, 2026-12-22: a [remote owner credential](#remote-owner-credential) may not read it.
3. 429 `quota_exhausted`: `Retry-After` can be hours; wait for it, not for the SDK's own backoff.

Three results are not HTTP errors:

- `budget_exceeded` is the reason on a turn's result (amendment, 2026-12-22, accepted by maintainer buluoray on 2026-12-25, as recorded in https://github.com/kirodotdev/KiroCrew/pull/57541#issuecomment-8084440667): the
  request's own turns were billed its `crew.max_credits` or more and it still needed another prompt.
  The request returns 200 and the Response object has `status: incomplete`.
- `output_schema_mismatch` is the reason on a turn's result (proposed amendment, 2026-12-18, in
  place of `structured_output_invalid`): a `json_schema` turn that gave no result that matches its
  schema. The request returns 200 and the Response object has `status: incomplete`.
- A tool an app installed into the user's Kiro Crew can be removed, revoked by the app's site or
  paused. The MCP proxy then answers the tool call with a tool result that has `isError: true` and
  the same `type` and `code` pair: `tools_removed`, `tools_revoked_by_app`, `grant_paused` or
  `connector_definition_changed`.

#### 4.2 Request id

Every request has an id. It is returned in `X-Request-Id`, written to the gateway's audit log, and
placed in the error body as `request_id`. An Owner client may supply its own. In the Public tier
the id is assigned in front of the gateway or generated by the gateway; an id a third party sends
is not used as the audit key.

#### 4.3 Quota headers

Every response to a delegated-credential request, success or failure, carries:

| Header | Meaning |
|---|---|
| `X-Crew-Quota-Limit` | The grant's daily credit ceiling |
| `X-Crew-Quota-Remaining` | What is left today, after reservations |
| `X-Crew-Quota-Reset` | When it resets, in Unix seconds |
| `Retry-After` | On a 429: seconds to wait |

The embed-only approval endpoint carries none of these. A turn that stops on a per-turn limit is not
an error: it ends `incomplete` with reason `turn_token_limit`, `tool_call_limit` or
`turn_time_limit`. `GET /v1/crew/capabilities` reports the grant's quota and usage, and
`GET /v1/crew/grant` reports the grant's scopes, status and pause reason.

Rate-limit headers (amendment, 2026-12-16, proposed). `POST /v1/crew/bots/{bot_id}/wake` has two
hourly limits of its own: wakes of one Bot, and the caller's wakes in all. Each 202 and each 429 of
that route carries `X-Crew-RateLimit-Limit`, `X-Crew-RateLimit-Remaining` and
`X-Crew-RateLimit-Reset` (Unix seconds) for the limit with fewer wakes left. They are apart from
`X-Crew-Quota-*`, which stay the daily credit quota.

`POST /v1/crew/owner/bots/{slug}/wake` (amendment, 2026-12-23, accepted by maintainer Bolin Chen on 2026-12-24, as recorded in https://github.com/kirodotdev/KiroCrew/pull/57681#issuecomment-8026302713) carries none of these
headers. Its 429 has `Retry-After`, and `limit` says which limit was reached: `bot_wakes`,
`waiting_wakes` or `turns`.

Request limit (amendment, 2026-12-18, proposed). One grant may make at most 600 requests in any 60
seconds across the routes that serve a delegated credential, `POST /v1/crew/bots/{bot_id}/wake`
left out (it keeps its own limits above). A request is counted once, when it is let in; a refused
request and the owner's own requests are not counted. Accepted amendment, 2026-12-22: for a remote
owner credential every request let in is counted, on an Owner route too ("Remote owner
credential", item 9). Past it the request is `429 rate_limited`
with `Retry-After` and `retry_after`: the seconds until fewer than the grant's number of counted
requests are under 60 seconds old. The counts are kept in memory, so a restart clears them.
`GET /v1/crew/capabilities` reports the number to a delegated credential as
`limits.rate_limit_per_minute`. The number is a proposal:
a client reconnects its event stream after 3 seconds or more and a wait lasts up to 30 seconds, so
ordinary use stays far below it, while an app that calls a route such as
`POST /v1/crew/knowledge/search` in a loop is slowed to it. The owner can lower one grant's number
with `rate_limit_per_minute` on `PATCH /v1/crew/owner/grants/{grant_id}`, to a whole number from 1
to 600, and set it back up to 600 but not above, since 600 is what the grant had at consent. It
holds from the grant's next request. `GET /v1/crew/grant`, `GET /v1/crew/owner/grants` and the
app's `GET /v1/crew/capabilities` report the grant's own number.

#### 4.4 Idempotency-Key

**Every Public POST accepts an `Idempotency-Key` header**, not only the ones that spend credits.
Within one grant, a retry with the same key within 24 hours returns the first result (the same
object id), is not run a second time and is not charged again. The same key with a different body
is 422 `idempotency_key_reused`. The reason for "every": a retried request that creates a schedule
would create two schedules, and deciding POST by POST which ones are safe to repeat is easy to get
wrong.

On `POST /v1/crew/chats/{chat_id}/messages` a retry with the same key within 24 hours never adds a
send of its own, a gateway restart included: the key is on disk before the message is sent. The 202
comes only once the message is saved with the chat. When that is not confirmed within 5 seconds, the
answer is 503 `instance_unavailable`, and it is not known whether the message will reach the agent:
it can still wait in the chat, so the caller retries with the same key. The 5 seconds are a number
we chose and did not measure, so that a request does not hang while a save does. A message that has
to wait in a queue already too long or too large to save whole gets the same 503 at once. When no
answer was kept, after that 503 or because the gateway stopped, a retry with the same key is 202
`accepted` with the first message's id when `GET /v1/crew/chats` still lists the chat and its
saved copy holds it, and otherwise 404 `idempotency_result_gone`: whether the message was sent is not known. It can still wait in the
chat's queue, which the chat's items do not show, so an item that is missing is no reason to send it
with a new key. Within the 24 hours the caller retries with the same key, which looks again and
sends nothing; after them that key is new, and a request with it sends the message. The caller sends
with a new key only once the owner has seen in the dashboard, or the client in the chat's items and
`GET /v1/crew/chats/{chat_id}/queue`, that the chat neither shows the message
nor has it waiting; even then the agent can have read it just before the gateway stopped. A message
still queued when the gateway stops does not run by itself after the restart: it waits in the chat
until the owner sends it in the dashboard, as a message typed there does, or runs it with
`POST /v1/crew/chats/{chat_id}/queue/{message_id}/run`. The one exception is a
Shared Crew gateway with Fair Admission on: there a message that waited in the queue, whatever it waited for, normally runs
after the restart. On any
gateway, when Pause all had stopped the chat's turn and nothing newer waits in the chat, Resume all,
or Continue in that paused worker's chat, also sends the first of the waiting messages. Before a
message that waited through a restart runs, the gateway checks the chat again. It removes the message,
and says so in the chat, when it finds a limit on the chat, such as a chat that is mirrored to a
channel (proposed amendment, 2026-12-23).

`POST /v1/crew/chats/{chat_id}/cancel` does not read the key: `response_id` names the one turn it
may stop. A client reads the feature `chat_cancel` of `GET /v1/crew/capabilities` to know that the
route is there; it is false to an app (amendment, 2026-12-23, accepted by maintainer buluoray on 2026-12-25, as recorded in https://github.com/kirodotdev/KiroCrew/pull/58448#issuecomment-8084420224, and by maintainer Bolin Chen on 2026-12-27, as recorded in https://github.com/kirodotdev/KiroCrew/pull/58448#issuecomment-8137010831).

The features `chat_create`, `chat_cancel`, `chat_close` and `chat_queue` stay false to an app;
an app with `chats:write` does not read them, an exception to reading such a feature to know
that the route is there (amendment, 2026-12-31, accepted by maintainer buluoray on 2026-12-31, as recorded in https://github.com/kirodotdev/KiroCrew/pull/63411#issuecomment-8273555400).

Amendments, 2026-12-03, proposed (the `IdempotencyKey` parameter in `components.yaml` carries the
full text): the owner's keys are apart from every grant's; a key is 1 to 255 printable ASCII
characters; the 24 hours count from the first request's arrival, and only a 2xx answer is kept; a
route's own checks of the caller and the body run first; while the first request runs a retry is
409 `idempotency_key_in_use`, which on `POST /v1/responses` names the turn's `response_id`; a turn
that is no longer kept is 404 `idempotency_result_gone`, and one whose record cannot be read now
is 503; a JSON-answered turn stopped because its caller's connection dropped is a 500, not kept,
so its retry runs a new turn; a JSON answer over 256 KiB is not kept;
one caller keeps at most 10,000 keys at once. `POST /v1/responses/{response_id}/cancel` keeps its
accepted amendment (5): it does not read the key, and a repeated cancel answers the turn's state.
`POST /v1/crew/owner/bots/{slug}/wake` reads the key too (amendment, 2026-12-23, accepted by maintainer Bolin Chen on 2026-12-24, as recorded in https://github.com/kirodotdev/KiroCrew/pull/57681#issuecomment-8026302713), though it
is an Owner route.

Known limit (a note, not an accepted amendment): an older version of Kiro Crew may not know a
key that a newer one kept. After going back to an older version, check whether the first request took
effect before retrying with such a key.

On `POST /v1/crew/chats`, a retry with the same key gets the same chat only within 24 hours of the first
request's arrival and while the gateway has not stopped. After 24 hours the same key makes another chat. A
gateway that stops before it keeps the answer can leave an empty chat, and a retry after the restart makes
another (proposed amendment, 2026-12-23).

On `POST /v1/crew/chats/{chat_id}/continue`, one key continues the chat at most once within its 24
hours, a gateway restart included, and a retry whose first result is not known is 404
`idempotency_result_gone` and starts no turn. `GET /v1/crew/capabilities` reports the route as
`chat_continue`, which is false to an app (amendment, 2027-01-02, accepted by maintainer buluoray on 2027-01-01, as recorded in https://github.com/kirodotdev/KiroCrew/pull/64007#issuecomment-8302197901, not built).

On `POST /v1/crew/bots/{bot_id}/wake`, one key wakes the Bot at most once within its 24 hours, a gateway
restart included: the key is on disk before the turn starts or the ref waits. When the gateway stopped
before it kept the 202, or could not keep it and then restarted, a retry with the same key is 404
`idempotency_result_gone` and starts no turn: whether the wake ran is not known. The app checks the state
of its work, then sends the ref with a new key. A key that cannot be written is 500 `internal_error`:
nothing started, and the same key can be sent again. When the gateway cannot remove the key of a wake it
refused or could not record, a retry with that key can be 404 `idempotency_result_gone` too, though no
turn ran. After a power cut, a key wakes the Bot at most once only where the disk can confirm that the
key's folder was written (amendment, 2026-12-25, accepted by maintainer buluoray on 2026-12-25, as
recorded in https://github.com/kirodotdev/KiroCrew/pull/59433#issuecomment-8084446976).

On `POST /v1/crew/workflows/runs`, one key starts at most one run within its 24 hours, a gateway restart
included: the key and the run's id are on disk before the run starts. When the first request kept no answer,
a retry with the same key is 202 with the run it started, as that run reads then. When the gateway does not
hold that run, the retry is 404 `idempotency_result_gone` and starts none. Whether the run did its work is
not known then: an app's run is not kept across a restart, and the gateway may have stopped just before the
start. The caller checks the state of its work, then sends a new key. An owner's saved task plan is on disk
just before its start: when the gateway stopped in between, or the start failed and the plan could not be
removed, the retry is 202 with that plan. It can read `running`, but does no work until the owner resumes it.
A key that cannot be written is 503 `instance_unavailable`: no run started, and the same key can be sent
again. When the gateway cannot remove the key of a start it refused or that failed, a retry with that key can
be 404 `idempotency_result_gone` too, though no run started. After a power cut, a key starts at most one run
only where the disk can confirm that the key's folder was written (amendment, 2026-12-27, accepted by
maintainer buluoray on 2026-12-27, as recorded in
https://github.com/kirodotdev/KiroCrew/pull/60728#issuecomment-8127971519).

On `POST /v1/crew/schedules/{schedule_id}/run`, one key starts at most one run of the schedule within its 24
hours, a gateway restart included: the key and the id of the run's `Response` are on disk before the run
starts. When the first request kept no answer, a retry with the same key is 202 with that first run's
`response` while the gateway holds the run or its `Response`, also after the schedule is deleted. When the
gateway holds neither, the retry is 404 `idempotency_result_gone`. Neither retry starts a run. After that 404
it is not known whether the run did its work: the gateway may have stopped just before the start, or before
it kept the `Response`. The caller checks the state of its work, then sends a new key. A `Response` that
cannot be read right now is 503 `instance_unavailable`, and the key keeps its result. A key that cannot be
written is 503 `instance_unavailable` too: no run started, and the same key can be sent again. The caller's
access, the schedule and whether it is running are judged again once the key is written, and a refusal starts
nothing and frees the key. When the gateway cannot remove the key of a run it refused, a retry with that key
can be 404 `idempotency_result_gone` too, though no run started. After a power cut, a key starts at most one
run only where the disk can confirm that the key's folder was written (amendment, 2026-12-27, accepted by
maintainer buluoray on 2026-12-27, as recorded in
https://github.com/kirodotdev/KiroCrew/pull/60879#issuecomment-8133277159).

On the two `POST`s under `/v1/crew/inbound-webhooks` the answer holds a token, so the gateway keeps that
the key's request ran and never the answer. A retry with the same key within 24 hours changes nothing and is
404 `idempotency_result_gone`: the caller finds the webhook in the list and rotates it, with a new key. A
gateway that stops before the first request ends can leave a webhook whose token nobody has, and a retry
after the restart makes another (proposed amendment, 2026-12-25).

### 5. Event stream

`GET /v1/crew/events` serves two kinds of stream with one cursor rule:

| Stream | Request | Contents |
|---|---|---|
| Conversation stream | `?conversation={id}&since={c}` | Every event of one conversation |
| Instance stream | `?since={c}` | Events that belong to no conversation (a new conversation, a revoked grant, a notice, a Bot's reply to a wake), plus a hint per conversation that it has new events |
| Chat stream (chat event stream amendment, 2026-12-15, proposed) | `?chat={chat_id}&since={c}` | Machine owner only: one dashboard chat's turn starts, tool calls, plan updates, approvals and turn ends, as ids and state words; the stream starts the first time it is opened, and a chat the list does not show is an unknown id |

```json
{"seq": 43, "event_id": "evt_…", "type": "approval.requested",
 "conversation": "conv_…", "response": "resp_…", "created_at": 1761822000,
 "data": {"approval_id": "apr_…", "tool": "docs.publish", "reason": "Publish the document"}}
```

Event types: `conversation.created`, `conversation.updated`, `turn.started`, `message.created`,
`tool.called`, `tool.completed`, `plan.updated`, `approval.requested`, `approval.decided`,
`turn.completed`, `grant.revoked`, `notice`, `bot.reply`, `bot.turn.completed`. The set is open.
Events carry ids, not message bodies; bodies are read from `/v1/conversations/{id}/items` under the
same permission check.

**Chat turn events** (amendment, 2026-12-10; accepted by maintainer rayrayxu on 2026-12-11).

1. `chat.turn.completed` is sent on the instance stream when a turn ends in one of the user's
   dashboard chats. Its `conversation` and `response` are null, and `data` holds `chat`, the
   `chat_…` id that `GET /v1/crew/chats` lists for that chat, `turn`, the turn's number in the
   chat, and `result`, one of `completed`, `cancelled`, `failed` and `incomplete`, the words
   `turn.completed` uses. It carries no title, message text, tool, model or person.
2. A caller receives it only for a chat that `GET /v1/crew/chats` lists to that caller when the
   turn ends: the machine owner, and an app credential whose grant holds `chats:list`. The event
   never names a chat the list leaves out. An app's own chat, made with `chats:write`, is an
   exception to items 1, 2 and 3: it sends the event on no instance stream, while item 7's App Kit
   frame is unchanged (10.3 item 1, amendment, 2026-12-31, accepted by maintainer buluoray on 2026-12-31, as recorded in https://github.com/kirodotdev/KiroCrew/pull/63411#issuecomment-8273555400).
3. It is sent once for every turn that started, however the turn ends: the agent finished, a
   person or an app stopped it, it failed, or its reply was cut at a limit. A turn has started
   once the gateway opened it in the chat's crew log, just before it sent the prompt to the
   agent. A message the gateway refused, expired, cancelled or dropped before its turn started
   sends no event: the sender learns that from its own send call. A tool approval the turn
   waits on does not end it. Two turns that run one after the other, a queued message starting
   the second, send two events, in the order the turns ran.
4. It is sent after the turn's reply is stored, so a read of the chat through the gateway made on
   the event returns that reply. For a turn that was stopped or failed, that is the part of the
   reply written before it ended, and a turn stopped before it wrote any reply has none. The
   promise is about a read through the gateway, not about the gateway's files on disk.
5. A turn that a gateway shutdown or a crash cuts off sends no event, because its reply may not
   be stored. After the restart the chat reads as interrupted, and a client reads
   `GET /v1/crew/chats` again when its stream reconnects.
6. A client treats a `result` word it does not know as a turn that ended for a reason it cannot
   name.
7. The App Kit WebSocket carries the same turn end as the frame `chat.turn.completed`, with
   `slot`, `turn` and `result`, to an app whose `permissions.events` lets it see that chat. The
   gateway makes both from one event. Each layer numbers the turn as that layer already does:
   the frame's `turn` is the chat's turn generation, the number `chat_done` carries, and the
   event's `data.turn` is the turn's number in the chat, which a restart does not change.

**Chat turn event delivery** (amendment, 2026-12-11; accepted by maintainer rayrayxu on 2026-12-12).

1. An app credential reads its own grant's instance stream with `GET /v1/crew/events` and no
   `conversation`, when its grant holds `chats:list`. The stream is numbered for that grant alone.
   A credential that does not hold `chats:list` is answered `403 insufficient_scope` there.
2. `chat.turn.completed` is written to the stream of every grant that may list the chat when the
   turn ends, and to the machine owner's stream. A grant that is paused when the turn ends is not
   sent it; after a resume, the app reads `GET /v1/crew/chats`. An app's own chat, made with
   `chats:write`, is an exception to this item and to item 6: no stream is written for it (10.3
   item 1, amendment, 2026-12-31, accepted by maintainer buluoray on 2026-12-31, as recorded in https://github.com/kirodotdev/KiroCrew/pull/63411#issuecomment-8273555400).
3. `data.turn` is the turn's number in the chat's own log. It increases with each turn of a chat and
   is not consecutive: a turn that wrote more rows moves it further, so a client does no arithmetic
   on it. A turn that regenerates an earlier reply carries the number of the turn it repeats.
4. A turn of `POST /v1/responses` or `POST /v1/chat/completions` sends `turn.completed` on its
   conversation stream and never `chat.turn.completed`.
5. Two kinds of stop can leave a turn's event unwritten, and in both the readers are told. A
   gateway that stops without its shutdown step, after it opened a reader's instance stream,
   leaves that stream broken for the gateway that starts next; the gateway opens the owner's
   stream and that of every grant that may list chats soon after it starts, a grant's when the
   grant is made, and each stream before it writes a turn's event there. A shutdown that cannot
   write a queued event within its wait (at most 1 second) leaves the same streams broken. In both cases, from the first read after the
   restart, a cursor older than the stop is answered `410 resync_required`, until the reader reads
   `GET /v1/crew/chats` again and continues from `latest_seq`. So a turn that ended just before
   such a stop, whose event was never written, is not missed. A turn that ends after the shutdown
   step began counts as one the shutdown cut off (item 5 of "Chat turn events"): its event may be
   missing, and a client reads `GET /v1/crew/chats` again when its stream reconnects.
6. While the gateway cannot read its grant record, a grant's instance stream is not written and the
   grant is not told: a turn that ends then reaches the owner's stream alone. Once the record can
   be read again, an app that needs certainty reads `GET /v1/crew/chats`.
7. The gateway checks that a chat is still open when its turn ends, and then writes the event. A
   chat closed between that check and the write can still be named by that one event, so a client
   ignores a `chat.turn.completed` whose `chat` is not in its latest read of `GET /v1/crew/chats`,
   or reads the list again.
8. A grant's instance stream is deleted after the grant is revoked, and after an expired grant is
   dropped from the grant record, which happens when the gateway next writes that record or starts.
   The grant's credential is refused from then on, so no reader can read the stream again.

Tool and plan events use four status words, the same ones ACP uses: `pending`, `in_progress`,
`completed`, `failed`. `tool.called` and `tool.completed` share one `call_id`; `tool.completed`
carries the status and never the tool's returned content. `plan.updated` carries the agent's whole
task list each time, and the client replaces its copy.

| Rule | Meaning |
|---|---|
| `seq` | Strictly increasing within one stream. A conversation stream is numbered per conversation; the instance stream is numbered separately for each grant, so an app cannot read the user's activity elsewhere from the numbers. Numbers can still be skipped: a skipped number is an event this caller may not see. A client stores and sends back `seq` and does no arithmetic on it |
| `event_id` | Globally unique. Deduplicate across reconnects and replays by it |
| `since=c` | Every visible event with `seq > c`, in order |
| No `since` | Only events from now on |
| `c` older than retained, inside a truncated range, or beyond the newest `seq` | 410 `resync_required` with `oldest_seq` and `latest_seq` |
| Delivery | An event is stored before it is sent, so a client may see an event twice but never misses a visible event: one it is allowed to see. A skipped `seq` number is not a missed event |
| Slow client | Disconnected rather than dropping events; it reconnects with its cursor |
| Filtering | On the server only, by the scopes held: `conversations:read` gets the events of the grant's conversations, `instance:read` the instance-level notices sent to the grant, `bots:wake` the Bot events of the turns the grant woke |
| Retention | Stored responses, the event index, resolved approvals, uploaded files and monitor decisions are kept 30 days by default (a proposal); the owner can set 1 to 365 days. Past it, a cursor gets 410 and a response 404 |

**SSE.** With `Accept: text/event-stream`, each message's `id:` is the `seq` and `event:` is the
type, so the browser's `Last-Event-ID` on reconnect is the cursor. A comment line every 15 seconds
keeps an idle connection alive. Without SSE, the endpoint returns paged JSON
(`{"events": [...], "latest_seq": N, "has_more": bool}`, `limit` up to 1000, `limit=0` returns only
`latest_seq`) with optional long polling (`wait`, up to 30 seconds). One user, one Kiro Crew and one
grant may hold at most 10 stream connections in total, and the whole instance has a configurable
ceiling of 100 by default (both proposals); past either, 429 `concurrency_limit` with
`limit: event_streams`.

**Resume after a 410**, in this order so nothing is missed: take `S = latest_seq` from the 410 body,
read the current state (conversation items, `GET /v1/crew/approvals?state=pending`), replay from
`since=S`, and drop what was already seen by id.

### 6. Approvals

An approval is the user's Kiro Crew pausing before a tool call until a person says yes.

| Rule | Meaning |
|---|---|
| **A delegated credential can never answer an approval** | The app writes the prompt, and it either chooses the tools or, with `bots:chat`, sets a Bot's own tools to work; if it could approve, it would approve itself. Answering through `mcp_approval_response` or the decision endpoint returns 403 `approval_requires_first_party` |
| Public answer path | `POST /v1/crew/approvals/{id}/decision` with `{"decision": "allow" \| "deny"}`. Accepts only the embed credential, for its one conversation. This is the embed credential's only way to answer |
| Owner answer paths | The Owner approval endpoint with `allow`, `deny` or `allow_always`, and `mcp_approval_response` in `/v1/responses`. The reused route's `reject_once` is written in the contract as `deny` with `scope: once` |
| Visibility | Every caller that can read the conversation sees `mcp_approval_request` and `approval.requested`, so an app can tell the user why a turn is waiting. The turn's status is `requires_action` meanwhile (not served yet: it reads `in_progress`) |
| Approval page address | A proposal ([Q6](#open-questions)): the `mcp_approval_request` item and the Approval object carry `approval_url`, a page under the Kiro Crew host name that shows this one approval. An app that has only a backend cannot answer, but it can hand this address to the user |
| First answer wins | A later answer gets 409 `approval_already_resolved` with the final result |
| Id | `apr_` plus 128 random bits, unique across the instance; the gateway finds the conversation from the id |
| Durable | Stored before it is announced; survives a gateway restart |
| States | `pending`, `allowed`, `denied`, `expired`. When a turn is cancelled, its waiting approval becomes `expired` with reason `turn_cancelled` |
| Timeout | Unanswered after 4 minutes 30 seconds, the gateway answers `deny` and records `expired` with reason `timeout`. The limit sits under the 5 minutes after which the engine drops a pending request. The turn itself goes on |

**Questions without a dashboard** (proposed amendment, 2026-12-23).

Waiting for a maintainer's sign-off. A turn can wait on the person in two more ways than an
approval: a question card the agent asks with a tool call, and a form or a link. An MCP server sends
those; on some engines the agent asks its own question as a form too. Only the dashboard could show
them, so on a gateway with no dashboard open the card never opened and the form waited until its time
ran out. The owner's own client can now show them and answer them.

| Method | Path | What it does |
|---|---|---|
| GET | `/v1/crew/owner/questions` | The questions in one state, `pending` when none is named, oldest first; of one chat with `chat` |
| GET | `/v1/crew/owner/questions/{question_id}` | One question |
| POST | `/v1/crew/owner/questions/{question_id}/answer` | Answers it: `{"action": "accept", "answers": {"q1": "…"}}` for a card, `{"action": "accept", "content": {…}}` for a form, `{"action": "accept"}` for a link, `{"action": "decline"}` or `{"action": "cancel"}` for any |

1. Only the machine owner lists, reads and answers questions. An app credential gets 403
   `owner_only`, is sent no question event, and reads the feature `mid_turn_question` of
   `GET /v1/crew/capabilities` as `false`: the app writes the prompt, so it could answer itself.
2. Only a question of a chat `GET /v1/crew/chats` lists is shown. One of any other chat is not in the
   list, answers 404 by its id, sends no event, and opens no card for an API client. A chat that was
   closed or hidden is no longer listed, so its questions are 404 too.
3. The first valid answer wins, from here or from the dashboard. A later one gets 409
   `question_already_resolved` with `state` and `ended_reason`. An answer that does not fit the
   question gets 400 `invalid_answer`, and the question goes on waiting.
4. Proposed amendment: a question card opens only when someone can see it. With no dashboard open,
   that means one thing: the machine owner read the whole pending list, in one request, in the last
   60 seconds. A client that answers questions sends `GET /v1/crew/owner/questions?limit=100` every
   20 to 30 seconds. The read counts when it has no `chat` and no `after` and its answer holds the
   whole list (`has_more` is `false`). It counts once the answer was sent. These do not count: a
   `HEAD`, a read with `chat`, a page of a longer list (the last page too), a read of ended questions
   or of one question, a refused read, an answer whose client left before all of it was sent, and an
   open event stream or `wait`.
   One answer holds at most 100 questions. While more than 100 wait, no read counts. So, at most 60
   seconds after the last read that did, no new question card opens without a dashboard: the tool
   call is told at once that nobody can answer, and does not wait. The questions already waiting are
   not affected: they are read page by page and answered as before. Once 100 or fewer wait, one read
   counts again.
   60 seconds is a chosen number, not a measured one. It survives one missed read. When the client
   stops, a card can still open for at most 60 more seconds. A card already open waits until it is
   answered or expires, whatever the client does. A form and a link wait whether or not the list was
   read.
5. Two events tell when to read, and do not count as a read. A client skips an event type it does not
   know. The events are `question.requested` with `question_id` and `kind`, and
   `question.resolved` with `question_id`, `state` and, when there is one, `ended_reason`. The owner's
   instance stream carries both with `chat`. The chat's own stream carries both with `turn` while a
   turn runs. They hold ids and state words, never the question, the link or the answer. A chat that
   was hidden while its question waited gets no `question.resolved`: `chat.closed` says it left the
   list. A chat that was only closed still gets it on the owner's instance stream.
6. An answer is never given back, by a read or an event, and is in no log line or audit row. A link is
   given only by the two GET routes and only while its question waits. A client shows the MCP server's
   name and the link's host before it opens a link, and never opens one by itself.
7. Questions are kept in memory only, with the 1,000 that ended last (a proposal). A gateway restart ends the
   tool calls that asked, so an id from before it is 404. When a gateway stops while a question
   waits, the streams that announced it answer 410 `resync_required` after the restart.
8. Not covered: a turn of `POST /v1/responses`, whose chat the list leaves out; the question
   card kiro-cli draws itself, which no tool call waits on; and the card that asks before a browser
   step runs (`js`, `cdp`, `http_get`, `upload`). That card approves a step, so it stays with the
   dashboard: no read of the list opens it, and with no dashboard open a step that needs it is refused.

**Decision cards without the dashboard** (amendment, 2027-01-01, accepted by maintainer buluoray on 2027-01-01, as recorded in https://github.com/kirodotdev/KiroCrew/pull/63667#issuecomment-8286269154).

A decision card is a Bot's
question with one to four answers ([RFC: Decision cards](rfc-decision-cards.md)). Only the dashboard
can show one. With these routes the owner can read and answer the cards from a client of their own.
They are not the change cards of `/v1/crew/owner/cards`.

| Method | Path | What it does |
|---|---|---|
| GET | `/v1/crew/owner/decision-cards` | The open cards of every Bot, oldest first |
| GET | `/v1/crew/owner/decision-cards/{card_id}` | One open card, with its page and its drawings |
| GET | `/v1/crew/owner/decision-cards/{card_id}/pictures/{name}` | One picture file the card names |
| POST | `/v1/crew/owner/decision-cards/{card_id}/answer` | Answers it |

*Who*

1. Only the machine owner lists, reads and answers decision cards here. A Shared Crew
   teammate, an app credential and a remote owner credential get 403 `owner_only` before a card is
   read, and are sent no decision-card event. A teammate goes on answering cards in the dashboard.

*Read*

2. The list holds every Bot's cards that wait for an answer, in the list envelope, with
   `limit` (1 to 100, 20 when left out) and `after`. A card is listed also while its Bot's chat is not
   open, so `GET /v1/crew/chats` may not show the chat its `chat` names.
3. A card carries `id`, `object` (`decision_card`), `open_id`, `chat`, `bot`, `kind`,
   `title`, `answers`, `has_page`, `created_at` and `expires_at`, and `subtitle`, `chart`, `big`,
   `images` and `look` when it has them. Each answer carries `id`, `label`, `recommended`, `final` and
   `has_picture`, and `effect` and `hint` when it has them.
4. A read of one card adds `page` (`html` and `drawn`), `art` and `answer_pictures` when
   the card has them. The picture route gives only a file that this open card names.
5. A read of a card that is unknown, a draft its Bot has not opened yet, answered,
   withdrawn or expired is 404 `decision_card_not_found`. While its answer is being sent, or waits in
   the chat's queue, the card is in no list and a read is 409 `decision_card_answering`.

*Draw*

6. Everything but `page.html` is plain data or an image. A client shows an SVG of `art`
   or of an answer's picture as an image, never as markup of its own page.
7. `page.html` is a whole document with a content policy of its own, and it holds no link
   to press. A browser that keeps that policy runs no script of the page, asks nothing of the network
   for it and sends no form.
8. A client still shows `page.html` only in a locked frame or web view that runs no
   script, loads nothing and follows no link. A client that cannot do so leaves the page out and says
   that the card has a page it does not show.

*Answer*

9. The body holds `chat` and `open_id` as the card gave them, and one `action`:
   `{"action": "choose", "answer_id": "…"}`, `{"action": "reply", "text": "…"}` or
   `{"action": "decline"}`.
10. The answer goes through the code the dashboard's answer goes through, on the caller's
    own verified request. So both get the same checks and leave the same message in the Bot's chat.
11. When the Bot's chat is not open in the gateway, the route opens it first, and only for
    a card that still waits.
12. An answer with `final` true needs `"confirm_final": true`. Without it the request is
    400 `decision_final_unconfirmed`, nothing is sent and the card stays open. A client sets the field
    only after the person confirmed that answer in a step of its own.
13. `when_busy` is `steer` (when left out) or `queue`, as on
    `POST /v1/crew/chats/{chat_id}/messages`. `steer` joins a running turn only where the dashboard's
    answer may; else the answer waits in the chat's queue.
14. The first answer wins, from here or from the dashboard. Another one sends nothing. It is
    409 `decision_card_answering` while the first is being sent, 409 `decision_card_answered` while the
    first is among the chat's loaded messages or in its queue, and 404 later.
15. The same answer sent again for the same `open_id` is 200 with `"already": true` and
    sends nothing, while the gateway has the answer among the chat's loaded messages or in its queue.
    Later it is 404 and sends nothing either. So a client that got no reply sends the same body again, and
    after a 404 looks for the answer in the chat's items. `Idempotency-Key` is not read.
16. A 200 is `{"object": "decision_card.answer", "card_id": "…", "state": "answered",
    "already": false}`. It is sent once the answer is saved, and says nothing of what the Bot does
    with it.
17. An answer is a message in that Bot's own chat, never the answer to a tool approval, a
    permission prompt or a question. The command cards of the dashboard's tray are never in this list. A
    tool approval stays on `/v1/crew/owner/approvals`.

*Events*

18. The owner's instance stream carries `decision_card.requested` with `chat`, `card_id`
    and `open_id` when a card joins the list, and `decision_card.resolved` with the same and `state`
    when it leaves. They hold ids and a state word, never a text of the card, an answer or a person.
19. `state` is `answered` (also for a declined card), `withdrawn` (also when the card's chat
    was deleted) or `expired`. A client reads a word it does not know as no longer open.
20. A card whose answer could not be sent, or was dropped before the Bot read it, joins the
    list again, and `decision_card.requested` is sent again, perhaps with a new `open_id`. A client
    creates or replaces the card by `card_id`.
21. A client reads the list each time it connects and again after 410 `resync_required`.
    There is no push notification: a client that is not connected learns of a card when it connects.

*Who answered*

22. In `GET /v1/crew/chats/{chat_id}/items` the machine owner reads `crew.decision_card`
    on the message that answered a card: `card_id`, `open_id`, `title`, `action`, `answer_id`, `label`
    and `answered_by`. Its texts pass the same redaction as the message's own.
23. `answered_by` is the person the gateway recorded as the message's author (`id` and
    `name`), or `null` when it recorded none. It gives nobody a right to answer, and does not say which
    client was used.

*Off, and cost*

24. The feature `decision_cards` of `GET /v1/crew/capabilities` is `true` only to the
    machine owner and only while the `decision_cards` Feature Preview is on. While it is off, the four
    routes answer the owner 422 `capability_unavailable`, the stored cards are not read and no event is
    sent. `crew.decision_card` stays, as part of the chat's history.
25. A list or a read opens no chat file. In a chat that is open and was saved since it was
    opened, what an answer reads and writes does not grow with the chat. In any other chat, an answer
    costs what opening that chat and answering in the dashboard cost.

### 7. Webhooks

Webhooks are phase 3. The callback address comes **only** from `callbacks.webhook_url` in the app's
manifest, the one the user consented to. The API only selects event types: `POST /v1/crew/webhooks`
takes `{"events": [...]}` and no URL. The first event types are `turn.completed`,
`approval.requested` and `grant.revoked`.
Callbacks carry ids, never content; the app reads content through the API. Subscriptions are
deleted with their grant and are not retried after that.

Each callback is a `POST` with a JSON body (`id`, `type`, `created_at`, `grant_id`, `conversation`,
`response`) and two headers:

| Header | Value |
|---|---|
| `X-Crew-Timestamp` | Send time in Unix seconds |
| `X-Crew-Signature` | `sha256=<hex>`, where `<hex>` is the lowercase hex HMAC-SHA256 of `timestamp + "." + raw_body` under the app's webhook secret; `timestamp` is the `X-Crew-Timestamp` value and `raw_body` the exact request body |

Receivers recompute the signature over the raw body, compare in constant time, and reject a
timestamp older than 5 minutes. Any non-2xx answer counts as one failed delivery. The gateway sends
only to public addresses and does not follow redirects. The webhook secret is issued once when the
app is registered and can be rotated; how it is issued is out of scope for this RFC.

### 8. Owner tier

Every Owner endpoint is under `/v1/crew/owner/`. The tier has two kinds of endpoint:

1. **New operations**, defined in full in `crew-owner.yaml`. There are 11: seven for grants and
   connectors, four for capability bundles.
2. **Wrappers**: an existing `/api/*` route gets a `/v1/crew/owner/*` path over the same handler and
   the same data. A wrapper is not a new operation and is not counted in the 11.

The 11 new operations all need `grants:manage`, which only the user's own credential holds:

| Method | Path | Phase | Purpose |
|---|---|---|---|
| GET | `/v1/crew/owner/grants` | 1a | List grants: which app, which scopes, when consented, last used, usage |
| DELETE | `/v1/crew/owner/grants/{id}` | 1a | Revoke a grant. The user can disconnect an app from the first day |
| PATCH | `/v1/crew/owner/grants/{id}` | 2 | Tighten only: lower the quota, remove Bots, lower limits, pause |
| POST | `/v1/crew/owner/grants/{id}/resume` | 2 | Resume a paused or throttled grant |
| GET | `/v1/crew/owner/grants/{id}/decisions` | 2 | Read the monitor's decisions for this grant |
| GET | `/v1/crew/owner/connectors` | 2 | List the app manifests the user consented to |
| GET | `/v1/crew/owner/connectors/{client_id}` | 2 | Read one manifest and its hash |
| GET | `/v1/crew/owner/bundles` | 2 | List capability bundles that came from apps |
| GET | `/v1/crew/owner/bundles/{id}` | 2 | Read one bundle, with the grants a removal would disconnect |
| PATCH | `/v1/crew/owner/bundles/{id}` | 2 | Change a bundle's settings: each tool's approval, and the plan approval switch |
| DELETE | `/v1/crew/owner/bundles/{id}` | 2 | Disconnect the app from this Kiro Crew: revokes every grant that references the bundle |

A **capability bundle** is what an app installs into the user's Kiro Crew when the user consents:
one agent, its MCP servers, skills and client tools. It has no Public endpoint; it follows the
consent and the grant.

Grant states are `active`, `throttled`, `paused` and `revoked`. A paused grant records `pause.by`:
`monitor` (the gateway paused it automatically), `user`, `reconsent` (it waits for the user to agree
to a changed manifest) or `entitlement` (the app lost an entitlement; the grant resumes by itself
when it is back). A grant also carries its Bot range, its wake limits, `notify_per_hour` (default
10) and `memory_global` (default `false`), which `memory:read` needs before
`/v1/crew/memory/recall` answers. Its `kind` is `remote` (issued by the Kiro authorization service)
or `local` (local authorization, issued by this gateway).

**The one wrapper so far** is the Bot roster. In the contract its path is `GET /v1/crew/owner/bots`,
and it wraps `GET /api/members` from the same handler. The response keeps the `members` field
of `/api/members`, the body it wraps unchanged ([Q7](#open-questions)). It is the Owner view of the same roster the Public `GET /v1/crew/bots`
projects:

| | Owner roster | Public `GET /v1/crew/bots` |
|---|---|---|
| Caller | The owner's own client | A third-party app with a delegated credential |
| Bots listed | Every global Bot | Only the grant's Bot range |
| Each row | Name, private chat binding and its last line, configuration, live state | Only id, name, description, avatar, status (`idle` or `busy`) and `has_goal` |
| Private chat, briefing, rules | The last line of the private chat is present | Never |

**Waking a Bot in its own chat** (amendment, 2026-12-23; accepted by maintainer Bolin Chen on 2026-12-24, as recorded in https://github.com/kirodotdev/KiroCrew/pull/57681#issuecomment-8026302713). `POST /v1/crew/owner/bots/{slug}/wake` lets a program of the owner's on the same machine
tell a Bot there is work for it. It wraps no route, and the 11 new operations below do not count it.
The Public wake, its text and the App SDK's wake are unchanged. The route is a preview until the
sign-off, and can be withdrawn.

| | `POST /v1/crew/owner/bots/{slug}/wake` | `POST /v1/crew/bots/{bot_id}/wake` |
|---|---|---|
| Caller | The machine owner alone, on this machine; every app credential, and a request a proxy or the relay forwarded, is 403 `owner_only` | An app with `bots:wake`, or the owner |
| Runs in | The Bot's own chat, opened if it is not open | A session of its own |
| Memory | Read and written. Exception (amendment, 2027-01-02, accepted by maintainer buluoray on 2027-01-02, as recorded in https://github.com/kirodotdev/KiroCrew/pull/64075#issuecomment-8310655641, not built): neither with `memory: false` in the Bot's [`behavior`](#a-bot-that-works-by-the-owners-instructions) | Read only, with the same exception |
| Tools | The Bot's approval mode; none set is 409 `approval_mode_unset`. Exception (amendment, 2027-01-02, accepted by maintainer buluoray on 2027-01-02, as recorded in https://github.com/kirodotdev/KiroCrew/pull/64075#issuecomment-8310655641, not built): a tool that the file of a helper of the Bot's [`behavior`](#a-bot-that-works-by-the-owners-instructions) approves beforehand runs without asking in that helper, in every mode | Every call asks |
| A second wake while the Bot is busy | Waits, up to 10 refs; one turn takes them all | Replaces the one that waits |

1. The body is `ref` alone. The gateway writes every other word the Bot reads, and that text says
   the work is not a message from the owner: it cannot approve a tool or change a setting.
2. A stopped or paused Bot answers `queued`. A paused Bot's refs run after Resume; a Bot that a
   person stopped runs them after the next turn in its chat. The Bot, its approval mode
   and its chat are checked again before the turn starts and when a Bot's settings change. A ref whose
   Bot, approval mode or chat is gone by then ends `cancelled` and runs nothing. While the Bot is
   busy, a ref whose Bot or approval mode is gone ends when the gateway reads that, and a mode set
   back later does not run it; one whose chat is closed ends at once (amendment, 2026-12-28,
   accepted by maintainer Bolin Chen on 2026-12-29, as recorded in
   https://github.com/kirodotdev/KiroCrew/pull/61900#issuecomment-8197125343). A turn that has started runs to its end: an
   approval mode cleared meanwhile does not stop it, and the next wake is 409. A Bot with no approval
   mode runs its tools without asking, so clearing the mode does not hold the rest of that turn back.
   To stop it at once, the owner presses Stop in the chat. The turn uses the approval mode its chat
   has now. A mode set with `PATCH /v1/crew/owner/bots/{slug}` reaches an open chat at once; one
   written into `config.json` by hand (or into `config.local.json`, which wins where it names the
   mode) reaches it by its next turn when it is stricter than the mode the chat runs on, counted from
   the owner's Apply on a machine that holds hand edits. A looser one, or a mode cleared by hand,
   leaves an open chat on the mode it has (amendment, 2026-12-28, accepted by maintainer
   Bolin Chen on 2026-12-29, as recorded in
   https://github.com/kirodotdev/KiroCrew/pull/61900#issuecomment-8197125343).
3. The refs wait where an App's wakes wait, under a name no App can have, and the same delivery
   takes them. An App's refs and the owner's never share a turn; what has waited longer goes first.
4. Each ref ends with one `bot.turn.completed` on the owner's instance stream. The turn's end is not
   the end of the work: workers it started may still run. The event does not say what the turn used.
   A failed wake is not tried again. The program sends it again with a new `Idempotency-Key`; what the
   turn already did is not undone, so it checks the state of the work first. When the gateway
   continues a turn that did not fail, for example after it compacted the context, the ref ends once
   the continuation has run. A continuation that a pause holds back does not run, and the ref ends
   `incomplete`; after a Stop or a close it ends `cancelled`. When a pause stops the wake's own turn,
   the ref ends `cancelled`. A turn that waits for an approval or an answer, or is compacting its
   context, can go on through a pause, and the ref then ends with that turn's result. Resume normally
   continues a stopped turn in the chat, as Continue does after a Stop; a message queued meanwhile
   runs instead. No second event is sent. So after `cancelled`, too, the program checks the state of
   the work before it sends the ref again.
5. Limits: 20 wakes of one Bot in any 5 minutes, and 10 waiting refs. They are the App SDK's wake
   limits, counted apart from every App's, and guard against a program that wakes in a loop. Both
   are proposals with no measured data behind them. They are not a spend cap; a wake has none.
6. The waiting refs are in memory. A restart loses them, and the owner's stream then answers 410
   `resync_required`. A kept `Idempotency-Key` still answers its first 202 and runs nothing, so a
   wake sent again needs a new key. When the gateway stopped after it recorded the key and before it
   kept the answer, or could not keep the answer and then restarted, a retry with the same key is
   404 `idempotency_result_gone` and runs nothing: whether the wake ran is not known. The program
   checks the state of the work, then sends the ref with a new key. When the gateway stopped before
   it recorded the key, nothing was queued, and the same key runs (amendment, 2026-12-24; accepted by maintainer Bolin Chen on 2026-12-24, as recorded in https://github.com/kirodotdev/KiroCrew/pull/57681#issuecomment-8047871783).
7. Checks in front of the route (`Host`, cross-site, compressed body, relay) still answer in the
   gateway's older shapes, not the contract's error body. The route's description lists each one.

Amendment, 2027-01-01, accepted by maintainer buluoray on 2027-01-01, as recorded in
https://github.com/kirodotdev/KiroCrew/pull/63634#issuecomment-8286368525; not built yet: a
[remote owner credential](#remote-owner-credential) with `bots:wake` may call the Owner route too,
through the entry port, for the Bots it made. "Waking and restarting its own Bots" there says what
differs. Every other forwarded request stays 403 `owner_only`.

**What a wake used** (amendment, 2026-12-27, accepted by maintainer buluoray on 2026-12-27, as
recorded in https://github.com/kirodotdev/KiroCrew/pull/60827#issuecomment-8132690549). This
replaces "The event does not say what the turn used" in item 4 above.

1. When the wake's turn ran, each of its `bot.turn.completed` events on the owner's stream carries
   `turn_refs`: every ref that turn took, in order.
2. `usage` is on the event of the first ref in `turn_refs` alone, so a sum over the events counts
   each turn once. When that event has no `usage`, what the turn used is not known; it is not 0. Each
   figure in it is whole or left out. It is left out when one of the wake's own turns did not report
   all of it, when the engine did not end one of them itself (a stall, a time limit, a Stop it did not
   answer), and when a person stops the wake while one continuation runs and another waits.
3. `usage` holds what the engine reported for the wake's own turn and its continuations. Workers the
   Bot started are not in it. Claude Code's token counts leave out the sub-agents it runs itself, here
   and on the dashboard. A message the owner typed into the turn is in it. Credits the engine reports
   between two turns count in the one that runs next, as on the dashboard. `credits` is left out, not
   null, when the engine reported none.
4. `model` is the model that served the turn, never the one that was only asked for; after a
   continuation, the last one. `engine` is the harness that ran it, in the words of the Bot's
   `acp_backend`, or `claude_code` when that is the machine's provider. `engine_version` is the
   version it reported when it started; for a harness reached through an adapter, the adapter's
   version. Each is left out when it is not known. `model` is also left out when the engine chose it
   and did not say which, when the engine takes a model only as it starts and never confirms it, and
   when the engine did not end the turn itself.
5. The gateway keeps these fields beside the stream and adds them to the event when it is read. When
   they cannot be read, or the oldest of them were dropped to keep to a size limit, the event comes
   without them, and no reader is told to resync for that. A gateway older than this amendment gives
   the same events without these fields: a downgrade loses no event, and after an upgrade the fields
   are there again. A gateway that meets a field here that it does not know leaves out that field
   alone.

**What the workers of a wake used** (amendment, 2027-01-01, accepted by maintainer buluoray on 2027-01-01,
as recorded in https://github.com/kirodotdev/KiroCrew/pull/63664#issuecomment-8286146519). It adds
to "What a wake used" and changes none of its sentences.

1. In the answer of `GET /v1/crew/owner/bots/{slug}/goals`, `spend` gets `wakes`, `wakes_omitted`
   and `no_wake_credits`. `wakes` has one row for each wake of
   `POST /v1/crew/owner/bots/{slug}/wake` that has a work item (item 4), from its first item on and
   until the gateway drops it (item 8). `wake_ref` is the first ref in that turn's `turn_refs`; a
   program that sent another of them looks there for it. Wakes of one caller with the same first ref
   share one row. Only the machine owner can start such a wake; if a remote owner credential is
   allowed to later, its wakes never share a row with the owner's. A new ref each time keeps two
   turns apart; refs that start one turn share the row of the first, and a program counts that row
   once. The three fields are not there while `spend` is null or its `status` is `pending`, or when
   the gateway could not read what runs now. The program then reads again later.
2. `credits` is the sum of what the engine reported for the workers on the wake's items: their
   turns, the sub-agents they started, and the gateway's own model calls for them, such as a title.
   Each is counted once, for the item its worker was last bound to when it ended. The wake's own
   turn is not in it; that is `usage` on `bot.turn.completed`. The two can be added without counting
   anything twice. `credits` is left out, not 0, when nothing was reported.
3. `unreported` counts the turns, runs and calls of item 2 that ended without a credit figure. The
   sum is a lower bound, also when `unreported` is 0. Examples of what is not counted: a sub-agent
   that another sub-agent started, the agents of a workflow, a sub-agent of the Bot itself, a worker
   on another machine, a worker that the Bot did not bind to a work item and what a worker used
   before it was bound, a turn that a restart cut, and a figure that the gateway could not copy.
4. A work item belongs to a wake when the Bot creates it in the wake's own turn, or in a turn that
   was started only by reports from workers of that wake. A turn of the patrol that watches the
   Bot's work board counts as such a turn when, at its first change to the board, every open item
   there belongs to that wake; one that had to wait in the queue does not count. A continuation
   counts as the turn it continues. When the gateway cannot tell the wake, the item belongs to none.
   An item that a worker creates belongs to the wake of that worker. The spending of a bound worker
   whose item belongs to no wake, or to an app's wake, is in `no_wake_credits`, which is left out
   when nothing was reported.
5. `open_items` counts the wake's items on the Bot's own board that are not closed. `running` says
   whether, now, one of its workers on this machine is at work or has a sub-agent, a workflow, a
   background job, a monitor or a loop with a limit that still goes on, or a turn of the Bot for
   this wake runs. It is also true when the gateway cannot tell whether a worker is at work.
   `open_items` 0 and `running` false, after the event of every wake with this ref, say that the
   gateway sees nothing of it going on. They do not prove the end. They do not show an item that is
   open on a worker's own board while nobody works on it, a worker on another machine, a worker with
   no work item, a worker that waits for a usage limit to reset, for a resource it subscribed to or
   for the next round of a loop that has no limit, a report that the Bot has not read yet, or what
   the Bot's own chat left running. The Bot can open more work later, and a person can write to a
   worker. A turn or a run is counted when it ends, and its figure can come a moment later.
6. No turn of the Bot after the wake's own turn and its continuations is in either figure. That is
   so for the turns in which it reads its workers' reports, and for the patrol's turns.
7. This is a reading, not a spend cap. Nothing stops when a number is reached.
8. The gateway keeps the 200 refs that had work last. A ref whose `open_items` is not 0 is never
   dropped, so there can be more than 200. Each drop adds one to `wakes_omitted`; a ref that is
   dropped twice counts twice. The list of a Bot's workers on the dashboard has a field of the same
   name with another meaning: the ended wakes of `POST /v1/crew/bots/{bot_id}/wake` that the list no
   longer keeps. The credits of a dropped ref, with any that come later, are in `no_wake_credits`;
   its `unreported` is not kept. A dropped ref that gets a new item starts a new row from nothing,
   and what comes after that is in the new row. 200 is a proposal with no measured data behind it.
   An item from before this amendment is built belongs to no wake, and spending from before then can
   be missing from `no_wake_credits`.
9. `wakes` and `no_wake_credits` need not add up to `spend.credits`. That total lets a closed task's
   figure go when its board has more than 40 tasks; these figures keep it. `partial` is about that
   total alone.
10. The machine owner gets these fields, and so does a remote owner credential with `owner:read`,
    which then also sees the owner's wake refs. `GET /api/members/{slug}/goals` is the same handler:
    it gives the machine owner the same fields and leaves them out for a Shared Crew teammate. An
    app does not get them.

**Candidates for more wrappers.** The route inventory assigns 96 existing routes (distinct method
and path) to the Owner tier: conversations, approvals, events, models, Bots, memory, schedules,
artifacts, workflows, notifications, instances, sign-in, and `/v1/chat/completions`. They are
listed with their source in `x-crew-reused-routes` of `crew-owner.yaml` and marked experimental.
They are candidates, not a promise. A route is wrapped only when one of three callers really needs
it:

1. The official app: answering approvals, the Bot roster, grant management.
2. The command line: status, version, upgrade.
3. The multi-instance console: `/v1/crew/owner/instance/*`.

Chat is not in that list. The official app and the dashboard's chat page use the Public
`/v1/responses`, conversations and events, the same endpoints a third party gets.

**Routes outside the 59.** The gateway has more entry points than the 59 operations above. They are
listed here so the count is not read as "everything the gateway exposes":

| Routes | What they do | Who can call | Phase | Specification |
|---|---|---|---|---|
| `/v1/crew/owner/instance/*` | Control plane: health, configuration, upgrade and rollback, start and stop | The owner | 3 | No OpenAPI yet |
| The wrapped Owner route for the Bot roster | Wraps `GET /api/members` | The owner | 1b | In `crew-owner.yaml` |
| Local authorization: `GET /oauth/authorize`, `POST /oauth/token`, `POST /oauth/revoke`, `GET /.well-known/oauth-authorization-server` on the local gateway | A client on the same machine asks for a grant | Programs on the same machine; consent needs the host owner's credential through the Owner API | 1a | No OpenAPI; parameters follow OAuth 2.1 and RFC 8414 |
| The owner's side of local authorization: `GET /v1/crew/owner/grant-requests`, `POST /v1/crew/owner/grant-requests/{request_id}/decision` (amendment, 2026-11-19) | The host owner lists the waiting grant requests and approves or denies one | Host-owner credential, including authenticated remote access; Shared Crew teammates and app credentials get 403 `owner_only`. Rule 5 of this RFC (the Owner tier is for the owner only) already requires this | 1a | In `crew-owner.yaml` (amendment) |
| Reading one request and ending a local grant: `GET /v1/crew/owner/grant-requests/{request_id}`, `DELETE /v1/crew/owner/grants/{id}` for a grant made through local authorization (amendment, 2026-11-20; accepted by a maintainer on 2026-12-02) | The host owner reads how one request was answered and which grant it led to, and revokes that grant | Host-owner credential; Shared Crew teammates and app credentials get 403 `owner_only`, by rule 5 | 1a | In `crew-owner.yaml` (amendment) |
| Tool approvals without a dashboard: `GET /v1/crew/owner/approvals`, `GET /v1/crew/owner/approvals/{approval_id}`, `POST /v1/crew/owner/approvals/{approval_id}/decision` (amendment, 2026-11-20; accepted by a maintainer on 2026-11-24, as recorded in [#42226](https://github.com/kirodotdev/KiroCrew/issues/42226)) | The host owner lists tool approvals, reads one and answers one with `allow` or `deny`. Each request gets one `apr_` id. The id, its state, its times, why it expired (`expired_reason`) and its session are kept on disk; the tool's name, the reason the tool gave and its arguments are not (amendment, 2026-11-24; accepted by a maintainer on 2026-11-25, on [#41999](https://github.com/kirodotdev/KiroCrew/pull/41999#issuecomment-7154845995)). After a restart an old approval is still there to read. A row still `pending` on disk reads `expired` with reason `gateway_restart`, whether its request was still waiting or had ended without its ending being written. An ending written to the file keeps its state. Neither can be answered. A one-request `POST /v1/responses` turn is not recorded for restart recovery. `POST /api/restart` and Slack's `/kirocrew restart` record other chat slots with a running turn before closing sessions. `POST /api/restart` remains available on a headless gateway under its existing caller checks. Plain `kirocrew restart` uses the service manager or stops the gateway and starts a replacement; it does not write this record. `kirocrew restart --when-idle` checks and holds idle admission before using that same CLI restart path; it does not record running turns. `POST /api/update` arms an update for the next start without restarting the gateway. Scheduled update checks stage a managed-venv update or announce an update without restarting the gateway. On the next start, with or without a dashboard, the gateway reads and deletes the restart record it finds, and resumes only from a valid one no older than 30 minutes. It attempts to resume the recorded chats through Resume-all, subject to that path's eligibility checks and refusals. Without a valid record, this startup recovery path resumes no chats. If a resumed chat needs another tool approval, the first Owner route that observes it gives it a new `apr_` id. The old pending approval stays `expired` with reason `gateway_restart` and cannot be answered. The host owner finds the new approval through `GET /v1/crew/owner/approvals`, using its `conversation` query parameter to select the same session key returned in the approval's `conversation` response field. Where this differs from the States row of the Approvals table: when the turn that waited is cancelled, the approval reads `expired` with reason `timeout`, not `turn_cancelled`; when a Stop rejects a chat turn's own waiting prompt, it reads `denied`. Only one of the two approval paths records that a turn was cancelled, and reporting `turn_cancelled` on both needs a change to the shared `interaction_coordinator`, which a later PR makes. Proposed and not in this amendment: the Timeout row's limit of 4 minutes 30 seconds (these routes set no limit of their own; a request keeps the wait the gateway already gives it), an approval that stays answerable across a gateway restart, a pointer from an old approval to the request that asks again, `allow_always`, an answer from a Shared Crew teammate, `expires_at`, the `final` field of the 409 body, and `conv_` ids (`conversation` is the session's key until the conversation operations exist) | Host-owner credential, including authenticated remote access; Shared Crew teammates, app credentials and loopback internal callers get 403 `owner_only` | 1a | In `crew-owner.yaml` (amendment) |
| Questions without a dashboard: `GET /v1/crew/owner/questions`, `GET /v1/crew/owner/questions/{question_id}`, `POST /v1/crew/owner/questions/{question_id}/answer` (proposed amendment, 2026-12-23) | The host owner lists the questions the chats wait on, reads one and answers one ("Questions without a dashboard" in section 6) | Host-owner credential; Shared Crew teammates and app credentials get 403 `owner_only`, by rule 5 | 1b | In `crew-owner.yaml` (amendment) |
| Decision cards without the dashboard: `GET /v1/crew/owner/decision-cards`, `GET /v1/crew/owner/decision-cards/{card_id}`, `GET /v1/crew/owner/decision-cards/{card_id}/pictures/{name}`, `POST /v1/crew/owner/decision-cards/{card_id}/answer` (amendment, 2027-01-01, accepted by maintainer buluoray on 2027-01-01, as recorded in https://github.com/kirodotdev/KiroCrew/pull/63667#issuecomment-8286269154) | The host owner lists the open decision cards, reads one and answers one ("Decision cards without the dashboard" in section 6) | Host-owner credential; Shared Crew teammates, app credentials and remote owner credentials get 403 `owner_only`, by rule 5 | 1b | In `crew-owner.yaml` (amendment) |
| Embed page: `GET /embed` and its sign-in routes | The embedded page where the user signs in and answers approvals; `/embed?approval=<id>` shows one approval. Proposed amendment, 2026-12-16, for an app of local authorization in phase 1a: the page signs in through a small window on the gateway's own address, `GET /embed/sign-in?approval=<id>`, where the host owner's own sign-in lets the page answer the approvals of that one conversation for 15 minutes; the window is a static page that names neither the app nor the tool; its `POST /embed/sign-in`, made with that sign-in, gives a one-time code (with no sign-in, the window asks the owner to sign in to the dashboard and try again), which it passes to the page with `postMessage` aimed at the gateway's own origin; the page trades it for the embed credential at `POST /embed/session`, keeps it in its own memory and sends it in the `X-Crew-Embed-Credential` header, never in a cookie (a cookie of a loopback host is sent to every port of that host, an app's own server included), and reads the waiting approval (tool, reason, arguments) at `GET /embed/approval?id=<id>`. The page sends a Deny itself; an Allow is confirmed in another small window, `GET /embed/confirm?approval=<id>`, which no page can frame, so the app cannot cover the button; an approval whose arguments were cut is shown with how much was kept, and its Allow is refused (403 `approval_requires_dashboard`), so the owner allows it on the dashboard. Only a direct request from the same machine is served, the page may be framed only by a page on this machine (a loopback address, `kirocrew.localhost`, or an installed app's own `<app>.apps.localhost` origin), and the credential stops working when its grant does. Until a maintainer accepts this amendment, `POST /v1/crew/approvals/{approval_id}/decision` is labelled preview | Reachable without a token; reads no conversation data. The sign-in window's code needs the host owner's own sign-in, and the approval read needs the embed credential | 2 (the routes in the amendment: 1a) | No OpenAPI yet |
| Site connection: `GET /connect/start`, `GET /connect/callback` | Connects the user's account at an app's site when the app's MCP server needs it | Reachable without a token; accepts only a one-time code and `state` | 2 | No OpenAPI yet |
| `POST /v1/chat/completions` | Frozen transition route | The owner and local apps | Exists today | Not specified here |
| Gateway settings without a dashboard: `GET /v1/crew/owner/settings` (proposed amendment, 2026-12-23) | Reads the gateway-wide settings on a fixed list, each with the value the gateway loads, its saved value, which file sets it and whether it waits for a restart | Host-owner credential, including authenticated remote access; Shared Crew teammates and app credentials get 403 `owner_only` | 1b, preview | In `crew-owner.yaml` |
| Changing gateway settings without a dashboard: `PATCH /v1/crew/owner/settings` (accepted amendment, 2026-12-29) | Changes one or more of the settings `GET /v1/crew/owner/settings` reads, in one write: all of them are saved, or none is. That read then also gives the `version` a change must send, whether each setting can be changed and when a change takes effect | Host-owner credential, including authenticated remote access; Shared Crew teammates and app credentials get 403 `owner_only`. From another machine, the owner's dashboard sign-in on the gateway's own port can make this change, and an `owner_remote` credential cannot: it gets 403 `owner_only` | 1b, preview | In `crew-owner.yaml` |
| Every other `/api/*` route | Internal | The gateway and the dashboard | — | None |

The routes that are reachable without a token need a specification as detailed as the `/v1`
operations before phase 2 starts ([Q8](#open-questions)).

**Gateway settings (proposed amendment, 2026-12-23).** Waiting for a maintainer's sign-off. An
owner whose gateway has no dashboard can read these settings and no others: `agent.model`,
`agent.fallback_model`, `agent.acp_backend`, `agent.max_subagents`, `cron.max_workers`,
`agent.log_level` and `timezone`.

1. The list is closed. Sign-in, credentials, listeners, sandboxing, approval modes, deny rules,
   policy, MCP servers and commands stay off it.
2. `value` is what the gateway loads. When a file names a harness this machine's policy denies,
   `value` is the harness that new sessions use, and `saved` still says what `config.json`
   holds. `value` does not say that this harness is installed or signed in. When the policy denies every harness, `value` is null: no session can start.
3. A setting that `config.local.json` sets is reported with `source: local_override`. A value
   that waits for a restart is reported with `restart_pending: true`. A change made to a file by
   hand that waits for the owner's review is not in use, and is not reported.
4. A client reads the feature `gateway_settings` of `GET /v1/crew/capabilities` to know that the
   route is there; it is false to an app.

**Changing gateway settings (amendment, 2026-12-29, accepted by maintainer buluoray on 2026-12-29,
as recorded in https://github.com/kirodotdev/KiroCrew/pull/62327#issuecomment-8193195683).**
An owner whose gateway has no dashboard can also change the seven settings above, and
no others, with `PATCH /v1/crew/owner/settings`.

1. Any other key is refused with 400 `setting_not_available`, and its value is never returned. A
   setting that widens what an agent may do without asking stays off the list.
2. A change passes the checks the dashboard makes for the same setting, is saved through the same
   locked write, and is recorded in the same security event log. All the settings sent are saved
   in one write, or none is.
3. The read gives a `version`, and a change sends it back. When a listed setting was changed
   since, the answer is 409 `settings_changed` and nothing is saved.
4. A setting that `config.local.json` decides is 409 `config_overlay_owned`. A harness this
   machine's policy does not allow, or a setting this build fixes, is 403 `locked_by_policy`. A
   harness that cannot start in this machine's sandbox is 409 `acp_backend_sandbox_refused`. An
   empty `agent.acp_backend` is judged as the harness new sessions would then use.
5. A setting that needs a restart is saved and reported with `restart_pending: true`. The gateway
   does not restart by itself. A new chat uses a new
   harness or model, and so does the next turn of a `POST /v1/responses` conversation, unless a
   more specific setting decides it. An open chat that picked its own keeps it. Another open chat
   can move to the new one, at its next turn or when its engine session next starts. A Bot that
   cannot use the new harness runs on KAS.
6. The read also gives, for each setting, `writable` (false when a change would be refused
   whatever its value) and `takes_effect`, and for `agent.acp_backend` the `choices` this
   machine's policy allows.
7. A client reads the feature `gateway_settings_change` of `GET /v1/crew/capabilities` to know
   that it can change them; it is false to an app.

**Local authorization: how the app waits for the owner** (amendment, 2026-11-19; accepted by a
maintainer on 2026-12-02, except the last sentence, "Proposals to be confirmed", which stays
proposed).

A machine that runs Kiro Crew as a server often has no browser, and the owner answers some time
after the app asks. So `GET /oauth/authorize` never grants by itself:

1. The first call records a grant request and answers that it waits: 202 with `request_id`,
   `user_code`, `expires_at` and `interval` for a program that accepts `application/json`, else a
   page that reloads.
2. The owner approves or denies the request through the Owner route
   `POST /v1/crew/owner/grant-requests/{request_id}/decision`, with or without a dashboard. A
   consent page in the dashboard is planned; no page answers a request today. The owner can
   narrow the requested scopes, never widen them. An app credential cannot answer a request.
3. The app asks again with `request_id` and the same parameters, no sooner than `interval`
   seconds. Once the owner answered, the gateway redirects to the app's loopback `redirect_uri`
   with a one-time code, or with `error=access_denied`.

The four routes answer only a request made directly from this machine; one that arrives through
the relay or another entry gets 404. Each request and grant stores a `namespace` field, fixed to
`default`. The access token is a JWT with `typ` `kiro-crew-local+jwt`, valid 5 minutes. The two Owner routes the owner answers through are added to `crew-owner.yaml` with this amendment; they are not counted in the 59. Proposals
to be confirmed: a request waits 10 minutes, a code lives 60 seconds, a refresh token expires
after 24 hours unused and 7 days in all, and at most 5 requests wait per `client_id` and 20 in all.

**Local authorization: what the owner reads and ends** (amendment, 2026-11-20; accepted by a
maintainer on 2026-12-02, except three sentences in item 2 that stay proposed: the ones that begin
"The app is expected to send", "Unlike the other scopes" and "The grants list returns"):

1. `GET /v1/crew/owner/grant-requests/{request_id}` returns one request, answered or not. It is
   added to `crew-owner.yaml` and is not counted in the 59. The request stays readable until it
   and its code have expired, or for as long as the grant it led to exists; after that it is 404.
2. A `GrantRequest` also carries `decided_at`, `decided_by` (the kind of caller, never a token),
   `granted_scopes` (only when approved) and `grant_id` (set once the app redeemed its code).
   It carries `requested_bots` too: the Bot ids the app asked to use. The app sends the
   repeated query parameter `bots` to `GET /oauth/authorize`, one Bot per occurrence,
   for example `bots=dr.%20eggbot&bots=helper`. The app is expected to send the exact model
   `id` from `GET /v1/models`, with no splitting. Values follow
   `kiro_crew.members.is_dispatchable_member_name` and its `MEMBER_NAME_MAX_CHARS` length
   limit; duplicates are refused with `invalid_request`. Asking checks format only and
   never checks existence, so its answer does not disclose which Bots exist. Malformed
   `bots` gives 400 `invalid_request` even with an invalid `scope`. Asking again requires
   the same `bots` values in the same order. `MAX_REQUESTED_BOTS` is the chosen bound
   for one request and one decision, set equal to `crew_teams.TEAM_MEMBERS_MAX` (500),
   the largest Bot list the product keeps elsewhere. The request must fit aiohttp's
   8190-byte request line. The decision body must fit 4 KiB (`_BODY_MAX`); a `bots` list
   that does not fit gives 400 `invalid_request`, and the owner gives a shorter list.
   The `bots` JSON array in the owner's
   `POST /v1/crew/owner/grant-requests/{request_id}/decision` request body follows the same
   name, length, duplicate and count rules. After the body's size, `decision` and `scopes`
   form (each 400 `invalid_request`), the handler checks the request before any Bot check
   (404 `not_found` if unknown or expired; 409 `grant_request_already_resolved` if answered),
   then checks that the array is a subset of `requested_bots`, then reads the Bot roster.
   Each name must be a Bot in that read. When an approval gives at least one Bot,
   unreadable configuration or a degraded Bot roster gives 503 `instance_unavailable`
   without recording a decision; an approval that gives none, and a deny, do not read
   the roster. After a whole config file cannot be read or parsed, this refusal lasts
   until the gateway restarts, even if the file is repaired, because the whole-config
   degraded marker stays for the life of the process. A single `agents` entry dropped
   by validation marks the roster degraded for that load, so even healthy Bots cannot
   be approved from that read.
   The request carries `granted_bots`, and the grant stores them as `bots` with
   `mode: selected`. An app that omits the query parameter asks for no Bot; an approval
   that omits the body field gives no Bot. Explicit `null` gives 400 `invalid_request`
   ("bots must be a list of strings"). A deny ignores `bots`. Unlike the other scopes, a Bot is never given by default; `bots:chat` is not given by default either. Records without Bot fields read as none. The grants list returns the owner's recorded Bot selection; `GET /v1/crew/bots`, `GET /v1/models` and `POST /v1/responses` hold an app credential to it.
3. `DELETE /v1/crew/owner/grants/{id}`, already in this RFC, is served for grants made through
   local authorization. Every token under the grant is refused from the next request. A second
   call answers the same 200 until the grant's own expiry, then 404. Such a grant has no outside
   issuer, so nothing is sent over the control channel.
4. `GET /v1/crew/owner/grants`, already in this RFC, is served for grants made through local
   authorization (amendment, 2026-11-24; accepted by a maintainer on 2026-12-02). It lists the
   grants that work now, oldest first, paged with `after` and `limit`. A revoked or expired grant
   is not listed, under any `status`; neither is one whose refresh token has run out unused,
   because it can mint no token again. An `after` that names no grant in the list, one revoked
   since the last page included, is 400 `invalid_request`; the caller starts again from the
   first page. A row carries `id`, `object`, `kind` (`local`), `namespace`,
   `client_id`, `app.name` (as the app reported it), `app.icon_url` (null), `scopes`, `bots`
   (the owner's recorded selection), `status`, `created_at` (when the app redeemed its code and
   the grant began, not when the owner approved) and `expires_at`, and no token. Last use, usage
   and quota are not kept for such a grant and are left out.

**Entry port: the Crew API for a reverse proxy on the same machine** (amendment, 2026-11-24;
accepted by maintainer buluoray on 2026-11-24, on
[#42027](https://github.com/kirodotdev/KiroCrew/pull/42027)).

What it is. A headless gateway listens on loopback only, so a caller on another machine
reaches it through a reverse proxy that the deployer runs on the gateway's machine.
`dashboard.entry_port` names a second port for that proxy. It is `0`, off, by default. When set, the regular or
headless gateway binds it on `127.0.0.1`, and on `[::1]` when the machine has an IPv6
loopback; no setting changes the address. The API-only server does not open it. On
Windows each entry listener has a listener guard (`dashboard/listener_guard.py`). When a
guard cannot rebind its listener, the gateway closes the entry port, keeps serving on
loopback, and reports a warning.
The gateway does not start, configure or ship the proxy.

Who can reach what through it:

1. Registered Crew API routes only. Any other path is 404; a wrong method on a registered
   route is 405.
2. `Authorization: Bearer` only, verified by the same code as on the gateway's own port. A
   cookie or a query token is not a credential there, and a request with no bearer is 401.
3. No Owner route (`/v1/crew/owner/*`): 403. Approvals and grants are answered on the machine.
   Accepted, 2026-12-22: except the routes listed for a
   [remote owner credential](#remote-owner-credential), to that credential alone. Grants stay on
   the machine.
4. An app token from local authorization is 401 on any other route, because that token is
   honoured only on a request made directly from this machine.
5. The proxy must send a `Host` that names loopback, else 400. A request that carries a header
   which authenticates a process on this machine is 400.

Arriving on the entry port gives a caller no identity or scope beyond its bearer. Two checks
from the gateway's own port do not apply there. The tailnet login allowlist is not read,
because no header from the proxy names a caller. The address pin does not tell `127.0.0.1`
and `[::1]` apart, because both are the same proxy.

Why the socket decides, and not a header. A proxy on the same machine connects from loopback,
which is what a program on this machine looks like. A header that marks a request as forwarded
is missing when the proxy is set up wrong, and the request then reads as local. So a request
came through the entry because of the port it arrived on, which the gateway reads from its own
socket. Such a request is never treated as a direct local request, whatever headers it carries
or lacks, and no header from the proxy names the caller: the bearer does.

The setting is changed in the config file or with `kirocrew config set`. The settings route,
`PATCH /api/config/kirocrew`, does not change it.

The Kiro relay is a separate path with its own rules and is outside this amendment.

**A Bot's MCP servers** (amendment, 2026-12-23; accepted by maintainer buluoray on 2026-12-25, as recorded in https://github.com/kirodotdev/KiroCrew/pull/58055#issuecomment-8084295684, and by maintainer bolichen97 on 2026-12-29, as recorded in https://github.com/kirodotdev/KiroCrew/pull/58055#issuecomment-8197126058). An owner who runs a gateway with no
dashboard can read the tools a Bot has:

| Method | Path | Phase | Purpose |
|---|---|---|---|
| GET | `/v1/crew/owner/bots/{slug}/mcp-servers` | 1b | List the servers the Bot's own agent file adds, each with its status |
| GET | `/v1/crew/owner/bots/{slug}/mcp-servers/{server}` | 1b | Read one |

1. A server is a command this machine runs, or a URL. Only the machine owner may call these routes,
   because a server's definition says what program runs here. An app, a teammate, the entry port and an
   internal caller get 403 `owner_only`. `HEAD` answers as `GET` does.
2. No answer, error or log line carries the value of an environment variable or a header. A read says
   for each name whether it is set and where it is kept (`stored_in`): `agent_file`, the Bot's file;
   `app_registration`, the registration of the enabled app that brought the server, which the
   worker starts it from; or `vault`. A client treats a value it does not know as an unknown
   source. A credential in an argument or a URL cannot
   always be recognized, so secrets belong in `env` and `headers`.
3. A file whose server holds `autoApprove` as anything but a list of tool names is 409 `invalid_spec`,
   the code a list holding anything but a name already gets. It is never read as a list of letters.
4. The servers reach the Bot's worker sessions, not the Bot's own chat, as in the dashboard. A
   `POST /v1/responses` turn that names the Bot runs in the Bot's chat session, so it does not have them.
   - Exception (amendment, 2027-01-02, accepted by maintainer buluoray on 2027-01-02, as recorded in https://github.com/kirodotdev/KiroCrew/pull/64075#issuecomment-8310655641, not built): for a Bot with `behavior`, the servers that its
     `tools` name reach the Bot's own chat too, and so a turn that runs in it or names the Bot. See
     [A Bot that works by the owner's instructions](#a-bot-that-works-by-the-owners-instructions).
5. A status is `disabled` or `not_checked`. Values will be added, so a client treats one it does not know
   as not known. `not_checked` does not mean the server works: no route here tries a server.

Adding, changing and removing a server are in the next amendment.

The feature `owner_bot_mcp_servers` of `GET /v1/crew/capabilities` says the routes are served; an app
reads it as `false`.

**Changing a Bot's MCP servers** (amendment, 2026-12-29, accepted by maintainer buluoray on 2026-12-30, as recorded in https://github.com/kirodotdev/KiroCrew/pull/62755#issuecomment-8224953918). The same owner can give a Bot a
tool, change it and take it away. The numbers go on from the list above:

| Method | Path | Phase | Purpose |
|---|---|---|---|
| POST | `/v1/crew/owner/bots/{slug}/mcp-servers` | 1b | Add one |
| PATCH | `/v1/crew/owner/bots/{slug}/mcp-servers/{server}` | 1b | Change one |
| DELETE | `/v1/crew/owner/bots/{slug}/mcp-servers/{server}` | 1b | Remove one |

6. Adding a server lets this machine run a command. The three writes are for the machine owner alone,
   as the reads are. No scope of a remote owner credential opens them. An add or a change is recorded in
   the audit log first, and is not made when it cannot be recorded (503 `audit_unavailable`). A removal is
   made even when it cannot be recorded, and the two reads answer then too, so a broken log never keeps a
   program running.
7. A write goes through the save behind the Bot's Capabilities page: the same checks and the same file,
   the Bot's own agent file. It does not write `mcp.json`.
8. `PATCH` leaves an absent field as it is and removes a field sent as `null`. `env` and `headers` merge by
   name, and `null` removes that name. A server has a command or a URL, not both, and cannot be renamed. An
   enabled app says how its own server starts, so only `disabled`, `disabledTools` and `autoApprove` of that
   one can be sent.
9. `DELETE` answers 200 with `stopped` true only when every worker of the Bot that ran at the removal is
   known to have ended and the MCP gateway does not share the server. Otherwise it answers 202 with
   `stopped` false: the server has left the file and may still run. A busy worker keeps it until its turn
   ends. The MCP gateway that sessions share keeps it until nothing has used it for
   `mcp_gateway.idle_timeout_secs`. A session that was already closing before the removal is not counted.
   Both answers give the new `revision`.
   - Exception (amendment, 2027-01-02, accepted by maintainer buluoray on 2027-01-02, as recorded in https://github.com/kirodotdev/KiroCrew/pull/64075#issuecomment-8310655641, not built): for a Bot with
     [`behavior`](#a-bot-that-works-by-the-owners-instructions), its own chat and its other conversations
     count as workers here and in item 11.
10. `autoApprove` is the list of the server's tools that run without asking. A `PATCH` that sends it
    replaces every approval of that server in the file. A pattern that can cover other servers too stays. A
    write lists in `newly_auto_approved` each approval the file gives the server now and did not give it
    before, so none widens unseen. Calling the route is the owner's confirmation. The policy can refuse an
    approval, and always does for a server that an app starts. The write is then made without it and lists
    it in `withheld_approvals`.
   - Exception (amendment, 2027-01-02, accepted by maintainer buluoray on 2027-01-02, as recorded in https://github.com/kirodotdev/KiroCrew/pull/64075#issuecomment-8310655641, not built): for a Bot with
     [`behavior`](#a-bot-that-works-by-the-owners-instructions), this list counts for the Bot's workers
     only. In a turn of the Bot, a call of such a tool comes to Crew's own approval step, as item 7 there says.
11. A write reloads the Bot's running workers onto the new file: a busy one after its turn ends, an idle
    one at once. The answer waits up to 20 seconds for the idle ones. `pending_workers` counts those that
    still have their old session when the answer leaves, not one whose session is gone and whose process is
    still ending. A worker with no chat that is starting at that moment is counted and can keep the old
    file until its session ends. `gateway_restart_required` is true when a shared server needs a restart to
    change.
12. The values of `env` and `headers` are write only. No answer, error, log or audit line carries them. A
    credential in an argument or a URL cannot always be recognized, as sentence 2 says. The audit line
    holds the Bot, the server name and the action. The values stay in the Bot's file, which only the
    machine owner's account can read. While the MCP gateway shares the server it keeps a copy that only that
    account can read, and a copy can stay after a removal until the gateway next starts. A `secret://`
    reference to the vault is stored as the reference.
   - Correction (amendment, 2027-01-02, accepted by maintainer buluoray on 2027-01-02, as recorded in https://github.com/kirodotdev/KiroCrew/pull/64075#issuecomment-8310655641): a session can hold a copy of its own too. One that was left
     behind can stay until a start of the gateway 7 days or more after it was written, for a Bot with or without
     [`behavior`](#a-bot-that-works-by-the-owners-instructions).
13. A write sends the `revision` of the last read, `DELETE` in the query. Of two changes on one revision, one
    is made and the other is 409 `stale_revision`. `POST` accepts `Idempotency-Key`, so a resent add is not
    made twice. If the gateway stops before it answers, the key is not kept: the resent add then runs as a
    new one, and its `revision` is checked again.
14. A name already used, by the Bot, by the workers' own agent or by an enabled app, is 409 `name_taken`. A
    body or a file that would be too large is 413 `payload_too_large`. A body not sent as
    `application/json` is 415 `unsupported_media_type`.
15. A file that is not a valid agent is 409 `invalid_spec` on a write too, `DELETE` included. The message
    names the field at fault, when one field is, and never its value. Nothing is written.

The feature `owner_bot_mcp_servers_change` of `GET /v1/crew/capabilities` says the writes are served; an app
reads it as `false`.

#### A Bot that works by the owner's instructions

Amendment, 2027-01-02, accepted by maintainer buluoray on 2027-01-02, as recorded in https://github.com/kirodotdev/KiroCrew/pull/64075#issuecomment-8310655641. Not built: nothing below is served, and a request that sends
`behavior` is 400 `invalid_request` today. An owner who automates a gateway can have a Bot whose own chat
works by the owner's instructions in place of Crew's, and only with the tools that the owner lists. The Bot
keeps its chat, its memory, its wakes, its health and its restart.

`PUT` and `PATCH /v1/crew/owner/bots/{slug}` take one more optional field, `behavior`:

| Field of `behavior` | When left out | Meaning |
|---|---|---|
| `instructions` | Required | How the Bot works and answers, at most 32,000 characters, within the body limit of the route (a proposal: about half of the 65,000 that a Bot's fixed context may hold) |
| `tools` | `[]` | Every tool the Bot's own chat has |
| `keep` | `["identity"]` | The sections of Crew's own text that stay |
| `memory` | `true` | Whether the Bot's memory is used |
| `helpers` | `[]` | The agents that the Bot may start as sub-agents |

`PUT` sets it only when it makes the Bot. For a Bot that is there, `PUT` writes nothing and answers
`created: false`, as it does for every field; `PATCH` changes it.

Below, a turn of the Bot is a turn in its own chat or in another conversation with the Bot, whoever starts it:
the owner, a teammate, an app, its wake included, or a remote owner credential. `behavior` holds for all of
these. It does not hold for the Bot's worker sessions, for a schedule that runs in a session of its own, for a
workflow or a task, or for a sub-agent that another agent starts as this Bot. These stay as they are, with
Crew's instructions and tools; only item 9 reaches them.

1. A Bot without `behavior` gets the text and the tools it gets today. `behavior: null` takes the setting
   away and brings Crew's own instructions and tools back.
2. `instructions` take the place of Crew's own instructions on how a Bot works and replies, the reply style
   and the Bot's Focus included. They are sent where Crew's are: when an engine session starts or is resumed,
   and after the context was compacted. Crew's own are left out of every turn, a reminder of the reply style
   included.
3. Four things are always sent: a short safety text of Crew's, the owner's permanent rules for the Bot, the
   marks that tell the request from other content, and the date. A turn that the gateway starts by itself,
   such as a wake, a report or a patrol of open work, says what happened and what it cannot approve, and
   carries none of Crew's instructions on how to work. The permanent rules outrank `instructions`.
4. `keep` names the sections that stay, such as `identity` (the Bot's name and role) and `goals`. `[]` keeps
   none; the Bot then does not know its own name. A section that a later version adds stays out until `keep`
   names it. Only a text about safety or approval is added without being named.
5. `tools` is the complete list for the turns of the Bot. Each entry is one tool of a server (`@server/tool`) or
   one built-in tool of the engine, but not the engine's own sub-agent tool (400 `invalid_request`). Crew adds
   no other tool and no other server, in a later version either. A `POST /v1/responses` turn that asks for
   `json_schema` needs Crew's result tool in the list; without it the answer is 422 `capability_unavailable`.
   With an empty list the Bot has no tool in them. A shell or a file tool is there only when the list names it.
6. A section in `keep` brings no tool with it. The answer lists in `missing_tools` the tools that a kept
   section or `memory` would use and that `tools` does not name.
7. `behavior` adds no approval and takes none away. In each turn a call of a listed tool is asked about and
   answered as a call in such a turn is today. `autoApprove` in the Bot's file stays what it is today, an
   approval for the Bot's workers: it does not count in a turn of the Bot, and Crew does not give it to the
   engine there, so a call of such a tool comes to Crew's own approval step. An engine on which Crew cannot
   keep this is 422 `capability_unavailable`. The denied commands, the policy, the sandbox and the masking of
   credentials apply as they do without `behavior`. So do the limits in the Bot's own file: a server or a tool
   that is switched off or excluded, a permission rule, a tool setting and a hook. `tools` does not give back
   what one of them takes away.
8. A turn that an app or a remote owner credential starts with the Bot has the listed tools too. Who answers
   its calls does not change. For an app that is the owner, or the list of the App's own `turns.unattended`
   that the owner approved, where that list counts today; an entry of it also runs a listed tool of the Bot's
   own server when the names are the same. For a remote owner credential it is as its own section says. In a
   turn in which the chat's Trust setting may not answer for the owner today, the Bot starts, continues and
   steers no helper. What a turn may not hand to another session, workflow or schedule today, it may not hand
   on when `tools` names the tool for it either.
9. With `memory: false` Crew does not use the Bot's memory: it puts none of it into a session that runs on it,
   its memory tools neither read it nor write to it there, and it makes none from such a session later. That
   covers the Bot's chats, a wake in them included, its workers and its sub-agents alike, because each session
   records whose memory it runs on. The Bot can still open workers when `tools` names the tool for it. What is
   stored is kept, and is used again when `memory` is `true`. The history of its chats and its knowledge
   library are not its memory: who can search them today still can. The Bot's own chat can only with a tool
   that `tools` names, and a helper only with one that its own file gives it. A worker can, as today, and so
   can another session of the owner's that has such a tool. The owner takes the search tools from the workers
   with `excludedTools` in the Bot's agent file, which then holds for the Bot's own chat too; no field here
   does it. A shell or a file tool can still read the files of the memory and of the chats where it can read
   them today. Where a grant has a memory setting of its own, the stricter of the two holds.
10. A turn whose tools ran and that the engine then ended by itself without text after the last tool has ended
    normally, unless the context was compacted during it. Crew does not ask the Bot for a closing reply. This
    is an exception to the sentence on an empty reply at `crew.max_credits`. Any other turn without text is
    handled as today.
11. `helpers` names agents from the gateway's own machine, each by its full name and not by a pattern. A name
    means the file in the owner's own agents folder, never one in a project folder. A name that is a Bot's
    when it is saved is 400 `invalid_request`; a Bot made later with that name changes nothing. As sub-agents
    the Bot can start, continue or steer only these, and only when `tools` names the tool that starts a
    sub-agent. A helper runs by its own file. When that file lets it start sub-agents, it can start only those
    that `helpers` names. Crew adds no server and no tool to it, and of its own text only what item 3 names.
    It has the tools that its file gives it, a shell included, and a tool that the file approves beforehand
    runs without asking, as for every sub-agent. When the file cannot be read, or the engine that would run it
    cannot keep other tools out, the helper does not start and the Bot is told why. The rest of item 7 and
    item 3 hold for it too. A restart of the Bot ends it. A Stop of the turn does not, as today. A
    `POST /v1/responses` turn of a remote owner credential starts no helper, as it starts no Crew sub-agent today.
12. Only the machine owner sets `behavior`, as with the writes of a Bot's MCP servers. An app and a teammate get
    403 `owner_only`. A remote owner credential gets 403 `insufficient_scope`, on a Bot it made too, and its
    read of the Bot leaves `behavior` and `behavior_error` out. No list of Bots carries the two. A credential
    that deletes a Bot it made deletes its `behavior` too, and a Bot it makes again has none. A change is
    recorded in the audit log first, and is not made when it cannot be recorded (503 `audit_unavailable`).
13. A change ends no turn: the running one ends on what it started with. The next turn, one that already
    waited included, runs on the new instructions and tools in a new engine session. That session is given the
    earlier messages of its conversation and Crew does not send the old instructions again; an earlier message
    or a summary can still repeat them. While a helper runs, the Bot keeps its old session and the change
    waits until the helper ends, as today, because a new session would end the helper. All this holds for the Bot's own chat
    and for each other conversation with the Bot. In the Bot's own chat a restart of the Bot applies the change
    at once.
14. In a turn of the Bot, Crew never falls back to its own instructions or tools. A request that cannot be
    applied saves nothing: a field that is not valid is 400 `invalid_request`, and an engine that cannot keep
    its built-in tools out is 422 `capability_unavailable`. When a stored `behavior` cannot be read, is not
    valid or can no longer be applied, for example after the Bot's engine was changed, no turn of the Bot
    starts. A new wake and a `POST /v1/responses` turn are answered 422 `capability_unavailable`, a wake that
    waited ends `failed`, and the chat says why. `behavior_error` in the owner's read of the Bot and in its
    `health` gives the reason. This ends with a valid `behavior` or with `null`, and no other save removes the
    stored value. A listed tool whose server is missing or does not answer is left out, and nothing takes its
    place. A gateway older than this amendment does not know the field: after a downgrade the Bot runs on Crew's
    own instructions and tools.
15. `GET /v1/crew/owner/bots/{slug}` returns `behavior` to the machine owner. The Bot's page in the dashboard
    says that the Bot works by the owner's instructions. To the machine owner alone it shows them, with a
    control that brings the default back.
16. When the gateway starts, the step that moves a Bot from an agent file to Crew's own agent leaves a Bot
    with `behavior` alone. While `behavior` is set, the file that `kiro_agent` names adds no text to the turns
    of the Bot, and no tool that `tools` does not name. A file that the engine loads by itself from the Bot's
    folder, such as `AGENTS.md`, still reaches the Bot, as today.
17. The machine owner can read what a turn ran on. `bot.turn.completed` on the owner's stream says so beside
    `model`, and `health` says so for the Bot's engine session: `agent`, the agent that the engine ran, and
    `instructions`, `owner` or `crew`. Each is left out when it is not known. They come from the session that
    ran, not from the settings. A remote owner credential does not get these two or `behavior_error`.
18. `behavior` holds no server, model or effort. `PATCH` takes `model` and `reasoning_effort` already, and
    they apply to the Bot's own chat from its next turn, or once its running sub-agents have ended. A turn
    that no person sent keeps the effort for background turns when one is set. The Bot's servers, each with
    its own address and headers, are kept with the routes under "Changing a Bot's MCP servers" above, and
    `tools` says which of their tools the Bot has. A Bot without an agent file of its own gets 409
    `bot_file_required` from them, as today. A change made there reaches the turns of the Bot as item 13 says,
    with the conversation kept, and without a restart of the gateway unless the answer says
    `gateway_restart_required`. A running turn keeps the old value of a header until it ends, except that
    sessions which share an engine process can get the new one earlier. An idle session ends at once, as a
    worker's does today; one with a running helper is not idle. The copy that Crew keeps for a session is
    removed when the last session that uses it ends. A copy that was left behind, for example by a failed
    start, can stay on this machine, readable by the owner's account alone, until a start of the gateway 7
    days or more after it was written. Item 12 of those routes says when a shared server's copy goes. A
    restart of the Bot ends the use of an old token in the Bot's own chat only. To end every use at once, the
    owner ends the token where it was made.

A condition for the code: an engine accepts `behavior` only after a run on that real engine, not on a stand-in
for it, has shown that it keeps to the list. In the run the model calls tools that `tools` does not name: one of
a server that is not listed, another one of a listed server, and a shell. None of them runs, with YOLO on too, in
a new session and in a resumed one. The run for the default engine is part of CI: the pinned version of the real
engine with a local stand-in for the model service, as in `test/kas_real/`, without a sign-in. Any other engine
that can be selected, such as Claude Code or Codex, needs an account. The author of the change that lets it
accept `behavior` does that run on a throwaway gateway, and its pull request gives the version of the engine,
the calls and the result. An engine without such a run answers 422 `capability_unavailable`, as in item 14.

The OpenAPI documents keep today's text until the change that builds this.

The feature `owner_bot_behavior` of `GET /v1/crew/capabilities` says the field is served; an app reads it as
`false`.

#### Remote owner credential

Accepted amendment, 2026-12-25: accepted 2026-12-25 by Ray (https://github.com/kirodotdev/KiroCrew/pull/57195#issuecomment-8045944177) and Bolin (https://github.com/kirodotdev/KiroCrew/pull/57195#issuecomment-8080285507). The owner's own automation may run on another
machine and manage a gateway that has no dashboard. Today it can run turns through the entry
port and answer nothing, because every Owner route is 403 there.

1. **What it is.** A grant of kind `owner_remote`: a name, a list of scopes and an end (30 days
   when left out, at most 90). It is the owner's own, is never given to an app, and no app can
   ask for one.
2. **Who makes one.** The host owner, on the gateway's own machine only
   (`POST /v1/crew/owner/grants` from a direct local request, or
   `kirocrew grants create-remote` in a terminal). It cannot make, extend or change a grant.
3. **How it is used.** Its secret is shown once and kept as a digest. The program trades it at
   `POST /v1/crew/token` for a 5-minute token, which is honoured on the entry port only.
4. **What it reaches.** The routes below, by scope. Any other route, one added later included,
   is 403 `owner_only`: every route of the owner's chats is one, so it opens no chat with
   `POST /v1/crew/chats`. A listed route whose scope it lacks is 403 `insufficient_scope`.

   | Scope | Routes |
   |---|---|
   | `responses:write` | `POST /v1/responses`; `GET /v1/responses/{response_id}`, its `input_items` and its `cancel`, for its own turns; `GET /v1/models` |
   | `approvals:answer` | `GET /v1/crew/owner/approvals`, `GET /v1/crew/owner/approvals/{approval_id}`, `POST /v1/crew/owner/approvals/{approval_id}/decision` |
   | `bots:manage` | `GET`, `PUT`, `PATCH` and `DELETE /v1/crew/owner/bots/{slug}` |
   | `owner:read` | `GET /v1/crew/owner/bots`, `GET /v1/crew/owner/bots/{slug}` and its `goals`, `GET /v1/crew/info` |
   | `bots:restart` | `POST /v1/crew/owner/bots/{slug}/restart`, `GET /v1/crew/owner/bots/{slug}/health` |

   For this credential the table replaces the scopes that
   [The Public endpoints](#31-the-public-endpoints) names for the same routes.

5. **Bots.** It sets `display_name`, `description`, `model` and `approval_mode` alone, and
   `approval_mode` only to `normal`, which a create must name. Any other field is 403. It changes
   and deletes only the Bots it made, which carry its grant id in `source` on
   `GET /v1/crew/owner/bots/{slug}`; the roster shows them as `package`.
6. **Renewal.** The host owner renews it on the gateway's own machine
   (`POST /v1/crew/owner/grants/{grant_id}/renew`, or `kirocrew grants renew-remote`). It keeps
   its id, name and scopes, so its Bots and turns stay its own, and gets a new secret and a new
   end. The old secret and the tokens made with it are refused from the next request; a running
   turn goes on. An expired grant can be renewed, a revoked one cannot.
7. **Its end.** A revoke, a pause or the grant's own end refuses the next request, a token
   already given included, and stops its running turns. No Crew work of theirs goes on after
   them; a shell command that was allowed can do what the owner's shell can.
8. **The record.** Every use writes an audit row that names the grant, its name and the route.
9. **What it may do is written when it is made.** Its scopes and the table of 4 say it, and no
   route repeats it: `GET /v1/crew/capabilities` is 403 `owner_only`. It reads the version from
   `GET /v1/crew/info`. Its limits are 600 requests in any 60 seconds, or fewer when the owner
   lowers the number, and 102,400 bytes (100 KB) for the prompt of one turn, with `instructions`
   and the conversation's earlier turns counted. It uploads no file, so an `input_file` part is 422 `capability_unavailable`.

A turn it starts runs as a turn of the owner and follows the owner's Trust and YOLO as every
other session of the owner's does. It opens in the Bot's approval mode, which is `trust` when none
is set. With neither Trust nor YOLO on, a call that reaches Kiro Crew's approval step waits for an
answer. A command of the class held for a person asks on every call, and only the dashboard can
allow it. The credential itself cannot turn on Trust or YOLO, change a Bot to a mode other than
`normal`, or save an answer for later calls. As in the owner's own turns, a tool the agent's
configuration lets the engine run by itself and a tool a hook approves run without asking.

The risk the owner takes: while YOLO is on, whoever holds this credential can have nearly every
tool used without asking, and on a Bot in `trust` every ordinary tool. `responses:write` alone is
enough. That can include running commands and reading files, so what the Bot can read may leave
the machine. Give a credential the fewest scopes and the shortest time that do, and revoke it when
it is no longer used. The command that makes a credential says so before the owner confirms.
Such a turn cannot start a Crew sub-agent, a workflow or a task, cannot create or control other
sessions, and cannot schedule work for later: each would go on after a revoke.
A call that tries is answered `remote_credential_caller`. What the engine itself starts
for the turn ends with it.
A credential that holds both `responses:write` and `approvals:answer` can allow the tools
of its own turns. `approvals:answer` also answers the start of a sub-agent or a workflow in the
owner's own chats, once a dashboard or Slack could show it; with neither, the start is refused. What
it let start goes on after a revoke. The command that makes one says so. Give both to a program that runs with nobody
at the gateway. Without `approvals:answer` only the owner can answer: the turn waits at most
`agent.tool_approval_timeout_secs` (600 seconds when unset, less when the turn has less time left),
then the tool is declined, the approval reads `expired` and the turn goes on without the tool. When
the turn has too little time left to wait at all, the tool is declined at once and no approval is
listed.

**Waking and restarting its own Bots** (amendment, 2027-01-01, accepted by maintainer buluoray on
2027-01-01, as recorded in
https://github.com/kirodotdev/KiroCrew/pull/63634#issuecomment-8286368525). `bots:restart` is
built. `bots:wake` is not built yet: no credential can hold it, and the wake route and the event
stream answer this credential 403 `owner_only`. A program of the owner's in another container or on
another machine can make a Bot, see whether it is stuck and restart it, but it cannot wake it.

1. **Two more scopes.**
   - `bots:wake`: `POST /v1/crew/owner/bots/{slug}/wake`, `GET /v1/crew/owner/bots/{slug}/health`, and
     `GET /v1/crew/events` for its own instance stream.
   - `bots:restart`: `POST /v1/crew/owner/bots/{slug}/restart` and
     `GET /v1/crew/owner/bots/{slug}/health`.

   Each is given only together with `bots:manage`; a create that names one without it is 400
   `invalid_request`. A credential made before does not gain them, and a renewal does not add them:
   the host owner makes a new credential. They open no route under `mcp-servers`.
2. **Only the Bots it made.** On these routes any other Bot is 403 `insufficient_scope`. A new
   credential has a new id, so it does not reach the Bots an older one made.
3. **A wake** is the one that "Waking a Bot in its own chat" describes, with these differences:
   - Its refs wait under a name of their own. They never share a turn with the owner's refs, an App's
     or another credential's. The limits of 20 wakes in any 5 minutes and 10 waiting refs are counted
     for each credential and Bot.
   - Whether the credential works, holds the scope and made the Bot is checked again before the turn
     starts. A ref that fails the check ends `cancelled` and runs nothing.
   - The `bot.turn.completed` of a ref goes to the credential's instance stream, not to the owner's.
   - A turn that has started does not always run to its end: item 6 stops it.
4. **Its events.** The credential reads its own instance stream alone. A `chat` or `conversation`
   parameter is 403 `owner_only`. An open stream ends when the access token it was opened with ends, and
   when the credential stops working or is renewed. The program then connects again with a new token.
   After the gateway starts again, an old position is answered 410 `resync_required` when the stop lost
   a ref that waited or ran, or when the gateway stopped without its shutdown step. After any other stop
   the position goes on working.
   The stream is deleted after a revoke, so the program does not read the end of a ref that the revoke
   cancelled.
5. **What the woken Bot may do.** The turn follows the Bot's approval mode and the owner's Trust and
   YOLO, as above. It can open workers and give them work, and its workers can start Crew sub-agents.
   So can a Bot whose own chat may start them today. The start of a sub-agent asks for the approval it
   asks for today. A turn of `POST /v1/responses` can do neither. Item 6 stops all of them.
   - Except for a background job of the engine (below), what item 6 does not stop, they cannot start.
     They are refused the same tools as a turn of `POST /v1/responses` (`LEAVES_WORK` in
     `src/kiro_crew/remote_turn.py`), such as the ones for a workflow, a task, a schedule, a monitor, a
     resource subscription, a hook, a webhook or a pod. The only exceptions are the tools for Crew
     sub-agents and for the Bot's own workers. They cannot release a worker or hand it to another
     session. Such a call is refused, and the refusal names the remote credential as the reason. As
     today, they cannot control a session outside the Bot and its workers.
   - They can start a background job of the engine, such as a shell command. Item 6 stops it too when
     the engine lets the gateway stop one: the default engine does, Claude Code and Codex do not today.
     With those two, the job can go on until it ends. Its end starts no turn.
   - This limit covers the turns of the Bot's chat, all the Bot's workers and every sub-agent of that
     chat and of those workers. It starts with the credential's first wake of the Bot and ends
     when item 6 has been applied. It is not for the woken turn alone, because a worker's report starts
     a new turn.
   - It does not cover a turn that the owner starts by sending a message in the Bot's chat, until text
     from anyone else enters that turn. A worker or a sub-agent that such a turn started is covered: a
     limited turn could give it work too.
   - Amendment, 2027-01-02, accepted by maintainer buluoray on 2027-01-02, as recorded in https://github.com/kirodotdev/KiroCrew/pull/64075#issuecomment-8310655641, not built: a Bot with `helpers` in its
     [`behavior`](#a-bot-that-works-by-the-owners-instructions) can start those sub-agents from its own chat
     in such a turn. This limit and item 6 cover them as they cover every sub-agent of that chat.
   - A schedule that the owner made for the Bot runs as before. While the Bot is paused, a schedule
     that runs as this Bot alone is skipped, as with every Pause.
6. **When the credential ends.** A revoke, a pause or the credential's own end cancels its waiting
   refs, which run nothing, and pauses each Bot that it woke. This is the Pause of the Bot's profile,
   and it stops more than that Pause does:
   - It stops the turns of the Bot and of its workers, one that the owner started included. The
     approvals that a turn waits for are declined and its questions withdrawn; a turn that is
     compacting its context is stopped after that. A Pause on the profile lets a turn go on that waits
     for an approval or an answer, or is compacting.
   - It stops every sub-agent of the Bot and of its workers, one that waits to start and one that
     another sub-agent started included.

   Only what the owner typed stays, with one exception, described below. In the chats of the Bot and of
   its workers, these are void: every other queued message, every worker report that the Bot has
   not read, every other stopped turn, and what an earlier Pause had stopped. Resume runs none of it.
   - What the owner typed is known by a mark that the gateway itself puts on the message, never by its
     text. A message without that mark is void, whoever sent it.
   - Before it stops anything, the gateway writes to disk that the credential ended and which queued
     messages the owner typed. A restart in the middle changes nothing: what is void does not run after
     it. A message that the owner typed before an earlier start of the gateway has lost its mark. When
     the end finds it still queued, it is void too.
   - Resume continues a stopped turn that the owner's message had started. There are exceptions, and for
     these the owner sends the message again: a turn that was waiting for an approval or an answer, one
     that was compacting its context, one that text from anyone else had entered, one that Resume or a
     restart had itself continued, and one that was cut when the gateway stopped.
   - The owner's answer to a decision card has no such mark today. So an answer that waits in the queue is
     void, and its card opens again. A turn that an answer started is void too.
   - The exception: a wake of the owner's own program on the gateway's machine or of an App that still
     waits stays, and runs after Resume. It is a request of its own sender. The gateway knows the sender
     by the name under which it keeps the wake, and asks again before the turn starts whether that
     sender may wake the Bot. A wake whose sender it cannot tell is void. So is one that was running.
     The gateway's own notices to the Bot, such as the one after an upgrade, also stay. They carry no
     work of the credential.
   - What arrives while the Bot is paused, and the owner did not type, is dropped at Resume and counted
     in a further row. When the gateway started again meanwhile, a message from that time, the owner's
     included, is not dropped and not sent: it waits in the chat until the owner sends it.
   - The cost: work that the owner had the Bot give to a worker, and that is not finished, is void too.
     The gateway cannot tell it from the credential's work.

   The Bot shows as paused. When something was dropped, a row in the Bot's own chat says that the
   credential ended and how many messages, reports and turns were dropped, so that the owner can ask for
   the work again. It does not count the cancelled refs or the sub-agents. The Sessions page shows that
   row too, and one more that says why the Bot was paused. Neither row starts a turn. A closed chat gets
   none.

   The Bot's work goes on only when the owner resumes the Bot: with Resume in the dashboard or, on a
   gateway without one, with a new command on the gateway's own machine,
   `kirocrew grants resume-bot`. An agent's shell is refused that command, as it is refused
   `kirocrew grants create-remote`. The credential cannot resume the Bot, and resuming or renewing the
   credential does not. The owner can also press Continue in one worker's own chat, which continues that
   worker alone. This can continue a void turn too, because the owner asks for it.

   Until everything above has stopped, Resume is answered 503 `still_stopping`, and the owner tries
   again. The gateway goes on trying to stop what is left. If something never stops, the owner restarts
   the gateway.

   An end that passed while the gateway was down is applied when the gateway starts. A renewal before
   the end stops nothing. As item 7 of the accepted list above says, a shell command that was allowed
   can do what the owner's shell can, so a process it left running can go on.
7. **A restart** means what it means for the owner, so it stops a turn that the owner started in that
   Bot too.
   - Exception (amendment, 2027-01-02, accepted by maintainer buluoray on 2027-01-02, as recorded in https://github.com/kirodotdev/KiroCrew/pull/64075#issuecomment-8310655641, not built): `bots:restart` also allows `conversation: new`
     (8.2), for a credential that was made before this amendment too.
8. **The risk the owner takes.** `bots:wake` alone is enough to have tools used without asking: nearly
   every tool while YOLO is on, and every ordinary tool on a Bot in `trust`. That can include running
   commands and reading files. A credential that also holds `approvals:answer` can wake a Bot and then
   allow the tools it asks for. The command that makes a credential says both before the owner
   confirms.
   - Amendment, 2027-01-02, accepted by maintainer buluoray on 2027-01-02, as recorded in https://github.com/kirodotdev/KiroCrew/pull/64075#issuecomment-8310655641, not built: on a Bot with `helpers` in its
     [`behavior`](#a-bot-that-works-by-the-owners-instructions), a turn that the credential woke can
     start, continue and steer those sub-agents. A tool that a helper's own file approves beforehand, a
     shell included, then runs without asking, also when the Bot is not in `trust` and YOLO is off. The
     start asks for the approval it asks for today. The command that makes a credential says this too.
9. **What its wakes used.** When "What the workers of a wake used" above is built, a wake of this
   credential gets a row there too. The row names the credential in `grant_id`; a row of the owner's own
   wake has no such field. As item 1 there says, the two never share a row: an equal ref of the owner
   and of a credential gives two rows.

#### 8.1 A Bot that is stuck (amendment, 2026-12-23)

Accepted by maintainer rayrayxu on 2026-12-24, as recorded in
https://github.com/kirodotdev/KiroCrew/pull/58004#issuecomment-8042325870, and, for the
sentence on the engine's own sub-agents in item 4, on 2026-12-25, as recorded in
https://github.com/kirodotdev/KiroCrew/pull/58004#issuecomment-8084440262. Accepted by maintainer
Bolin Chen on 2026-12-27, as recorded in
https://github.com/kirodotdev/KiroCrew/pull/58004#issuecomment-8137011300.

`GET /v1/crew/owner/bots/{slug}/health` tells the owner whether the Bot's own chat is moving. It
answers the state of the chat, the state of its engine, how many messages are queued and, while a turn
runs, when the turn started, when something last happened in it and what it waits for: an approval, an answer to a question, its workers, a timer
it set, a rate limit, a retry, the engine, or nothing.

1. `stalled` is the verdict the dashboard's session health already gives: no progress for
   `stall_after_seconds`. The API adds no second threshold. A turn that waits for a person is never
   `stalled`.
2. `GET /v1/crew/owner/bots/{slug}` keeps its body.
3. No event tells a change of this answer yet: a client reads it when it wants to know. An event
   for it is a follow-up (#58489).
4. `status` is `running` while a turn runs. It is `idle` only when no turn runs and no Kiro Crew
   sub-agent or workflow of the chat runs, waits to start or still hands back its result; this is asked the
   way the dashboard's Reload session asks it. When one of those runs or cannot be ruled out, `status` is
   `unknown`, never `idle`. The engine's own background sub-agents make `status` `unknown` when the
   gateway knows of them. It does not know of all of them, so `idle` does not rule them out (#58270
   tracks how the owner sees them). `engine` is `unknown` when the engine could not be asked.

   The same rule holds for every field: what could not be read, or has no record yet, is `unknown`
   (`queued` is `null`), never `idle` or `0`. That is so when the Bot's chat record cannot be read, and
   when the gateway has started again and has not brought the chat back yet. A client treats `unknown`,
   and any value it does not know, as "work may be running": it does not end or replace the Bot's session
   on that answer, reads again later, or has the owner look at the chat on the dashboard.
5. The API shows a stuck Bot and does not end the turn. The owner does that on the dashboard: Stop if a
   turn runs, then Reload session. Reload session is refused while a turn runs.

After the gateway dies. This was measured on a real gateway that was ended with SIGKILL while a Bot's
turn ran.

6. No terminal event is sent for that turn, because nothing is left to send it.
7. After the gateway starts again the turn does not read as running: `health` answers `unknown` until
   the chat is brought back, then `idle` with no `turn`, and the chat's row in `GET /v1/crew/chats` is `idle`. The transcript holds a row that says the
   turn was interrupted.
8. The owner's instance stream may answer `410 resync_required` to an old cursor. The caller then reads
   `health` and the transcript and goes on from `latest_seq`.
9. The message is not sent again. The next message starts a new engine session.

It is the machine owner's alone; an app reads the feature `bot_health` of `GET /v1/crew/capabilities`
as `false`.

Amendment, 2027-01-01, accepted by maintainer buluoray on 2027-01-01, as recorded in
https://github.com/kirodotdev/KiroCrew/pull/63634#issuecomment-8286368525; built for
`bots:restart`, not yet for `bots:wake`: a
[remote owner credential](#remote-owner-credential) with `bots:wake` or `bots:restart` may read it
for the Bots it made.

#### 8.2 Restarting a stuck Bot (amendment, 2026-12-24)

Accepted by maintainer rayrayxu and by maintainer Bolin Chen on 2026-12-28, as recorded in
https://github.com/kirodotdev/KiroCrew/issues/61669#issuecomment-8168234728.

`POST /v1/crew/owner/bots/{slug}/restart` does for the owner what Stop and then Reload session do on
the dashboard. It keeps the same conversation and gives it another engine process; the Bot remembers
what was said.

Exception (amendment, 2027-01-02, accepted by maintainer buluoray on 2027-01-02, as recorded in https://github.com/kirodotdev/KiroCrew/pull/64075#issuecomment-8310655641, not built). The body may hold `conversation`. `keep`, the
default, is the restart described here. `new` starts an empty conversation in the same chat:

- The Bot no longer has what was said before. Its memory, its settings and its chat's address stay, and the
  owner can still read the earlier messages in the chat. The report of a sub-agent of the old
  conversation, stopped by this restart or ended before it, is kept and is not given to the new conversation.
  What a worker reports is, a report that already waits included. When the answer has `replaced: false`, the
  old conversation is kept.
- With `new`, a new engine that cannot start right away is no error, unlike in item 4: the old conversation is
  gone by then, so the answer is 200 with `replaced: true`, the engine is tried again with the chat's next
  turn, and `health` shows that it did not start.
- A message that already waits in the chat's queue belongs to the old conversation. The answer is then
  409 `slot_queue_pending`, nothing is stopped and the conversation is kept. A message that arrives during
  the restart runs after it, in the new conversation, or in the old one when the answer has
  `replaced: false`. So does a wake that waits: it is not in that queue.
- A remote owner credential with `bots:restart` may send it for the Bots it made, a credential that was made
  before this amendment included.
- Today any field in the body is 400 `invalid_request`.

1. A running turn is stopped the way the dashboard's Stop stops it: its approvals are rejected and
   its questions withdrawn. An engine that does not answer the cancel in time is ended hard, and the
   chat's queue is kept. A file the engine was writing when it was ended can be left half written;
   the restart does not undo or finish it. Then the old engine is ended right away. The new one
   starts right away too when it can, or else with the chat's next turn, as it always does when the
   Bot has its own memory. An engine that other chats share keeps running for them; the Bot gets
   another one. The answer is `200` with `stopped`, `replaced: true` and `queued`.
2. Messages that arrive during the restart wait in the chat's queue and run after it, once each. A
   message, schedule or wake that arrives after the stop and before the reload can start its own
   turn; then the answer is `409 turn_started` with `replaced: false`, and `stopped: true` when the
   restart stopped a turn (`false` when none was running): the engine was not replaced. The client
   then calls restart again; that call stops the new turn. After the restart stops a turn, a wake
   waits and runs after the restart. After the owner's own Stop, before or during the restart, a
   wake waits until the chat's next turn has ended.
3. Background work does not hold a restart back:
   - Everything the Bot runs inside its engine stops. A background job is not started again; it is
     listed as ended with an unknown outcome. A command that the engine no longer controls, such as
     one put in the background with `&`, can go on. An engine workflow goes on at the chat's next
     turn, or can go on without a break when other chats share the engine.
   - Kiro Crew sub-agents of the chat, running or waiting to start, are stopped. What each one wrote
     is kept, and the Bot gets its report.
   - The Bot's worker chats, Kiro Crew workflows and schedules go on.

   The sub-agents are stopped before the engine is replaced, so they can be stopped even when the
   answer is an error with `replaced: false`.
4. In every answer, `stopped` says whether this restart stopped a turn: with no turn running when it
   was called, it is `false`. Nothing is replaced, and the answer says so with `stopped` and
   `replaced: false`, when:
   - the chat is compacting its context: `409 compacting`, and the client tries again after it;
   - the Stop is refused: `409 stop_refused`, with the Stop's own code in `stop_code`;
   - the turn the restart stopped has not ended by the time a Stop waits for it:
     `409 turn_not_stopped` with `stopped: false`;
   - the engine is busy with work that is not a turn: `409 engine_busy`, and the client tries again
     later;
   - the Reload fails for another reason: `restart_failed`, with the Reload's own status (`500` when
     the new engine could not start). The client reads `health` and tries the restart again later;
     if it keeps failing, the owner looks at the chat on the dashboard.
5. A second restart while one runs is `409 restart_in_progress`. A Bot with no chat yet is
   `409 no_chat`. A chat that cannot be read yet, such as one the gateway has not brought back after it
   started again, is `409 bot_state_unknown`: the client tries again later. A paused Bot stays
   paused, and its queue stays held.
6. However the restart ends, failed or cancelled, the queue goes on afterwards unless the owner
   paused the Bot.

It is the machine owner's alone.

Amendment, 2027-01-01, accepted by maintainer buluoray on 2027-01-01, as recorded in
https://github.com/kirodotdev/KiroCrew/pull/63634#issuecomment-8286368525: a
[remote owner credential](#remote-owner-credential) with `bots:restart` may call it for the Bots it
made.

### 9. Versioning and compatibility

| Level | Where | Changes when |
|---|---|---|
| Major | The path, `/v1/` | Only for a breaking change; `/v1/` is served for at least 24 months after `/v2/` is released (proposal, not final) |
| Minor | The `Crew-API-Version` request header; the response header of the same name carries the server's version | Each addition. The request header only declares which minor version the client was written for |

The minor version is the Crew API's own number and has nothing to do with the version of the Kiro
Crew package.

Rules inside `/v1`:

1. Within a major version the server only adds: endpoints, optional fields, event types, enum
   values, error codes.
2. It never removes or renames a field, changes a type or meaning, makes an optional field required,
   changes a default, or moves an error code to a different HTTP status.
3. The server never refuses a request because the declared minor version is old. A client written
   for 1.0 works against every 1.N server, and `/v1` has no "version too old" error.
4. A client that sends no `Crew-API-Version` header gets 1.0 behaviour. Existing OpenAI clients
   never send the header, and what they get must not move when the server upgrades.
5. When a client declares a minor version, the server may leave out optional fields that are newer
   than that version. Nothing else changes.
6. When a client declares a minor version higher than the server's, the server answers as usual and
   reports its own version in the response header.
7. Clients ignore unknown fields, skip unknown event types, treat unknown enum values as "other",
   and treat unknown error codes by HTTP status.

Deprecation periods are calendar time:

| What | Shortest time from deprecation to removal | Notice |
|---|---|---|
| Public | Nothing is removed inside `/v1`. A deprecated item keeps working until `/v1` as a whole shuts down | A `Deprecation` header on the response, and the replacement written in the contract |
| Public operations marked preview (phase 1b) | 12 months (proposal, not final) | Same |
| `/v1` as a whole | 24 months after `/v2` is released (proposal, not final) | Same, plus a `Sunset` header with the shutdown date |
| Owner | 3 months (proposal, not final; [Q4](#open-questions)) | Same; marked experimental in the SDK |

These periods are proposals without usage data behind them. Their one basis: third-party apps
release about once a quarter, so 12 months lets an app follow in two or three releases, and 24
months gives an app nobody maintains time to be taken down.

The server side of the Crew API is not one cloud service. Each user's Kiro Crew upgrades on its
own, so one app's backend faces many versions at once. The client side therefore has rules too:

1. A client probes features and does not compare version numbers. After connecting it calls
   `GET /v1/crew/capabilities` and decides from `features` and `agents`. `api_version.current` is
   for display and troubleshooting. Accepted amendment, 2026-12-22: a remote owner credential is
   refused there; what it may do is written when it is made, and it reads the version from `GET /v1/crew/info`.
2. Using a feature the server lacks returns 422 `capability_unavailable` (the endpoint exists but
   this Kiro Crew cannot do it) or 404 `not_found` (this version has no such endpoint). Neither is
   retried.
3. A client at 1.N can connect to a Kiro Crew at any 1.M.

`GET /v1/crew/capabilities` reports the server's version, features, per-agent abilities, limits,
retention and the grant's quota. A feature reported as `false` answers 422
`capability_unavailable` instead of degrading silently. The gateway never reports a capability it
cannot confirm.

**`/v1/chat/completions` is frozen** as an Owner transition route for the user's own clients and
local apps. It stays as it is and gets no new features. A delegated credential calling it gets 403
`use_responses_api`.

### 10. Installed Apps

**Installed Apps** (amendment, 2026-12-10; accepted by a maintainer on 2026-12-10, as recorded
in [#50485](https://github.com/kirodotdev/KiroCrew/pull/50485), except the 12-month period in
10.4, which stays proposed). Three parts of this section are built, behind the
`installed_app_crew_api` feature preview: the installed-App credential of 10.2
(`src/kiro_crew/apps/crew_api_grant.py`), item 2 of 10.3, unattended turns
(`src/kiro_crew/dashboard/crew_api_unattended.py`), and item 3 of 10.3, GitHub commands
(`src/kiro_crew/dashboard/crew_api_github_commands.py`). The GitHub commands operation, its scope
`github:run` and its entitlement `github.run` are in
[The Public endpoints](#31-the-public-endpoints),
[Scopes and entitlements](#32-scopes-and-entitlements) and the OpenAPI drafts, and the
entitlement `turns.unattended` is in the OpenAPI drafts. The rest of this section is not built,
and none of the other scopes, entitlements and operations it names is in them. An exception:
`chats:write` of 10.3 item 1 is in 3.2 and the OpenAPI drafts (amendment, 2026-12-31, accepted by maintainer buluoray on 2026-12-31, as recorded in https://github.com/kirodotdev/KiroCrew/pull/63411#issuecomment-8273555400; the RFC sentences are accepted, and the detail in the OpenAPI drafts is a refinement of them that is still proposed).

There is one contract for every program that is not the gateway itself: the Crew API. An App
installed in a Kiro Crew is a client of this contract, like a program outside the gateway. App
Kit, the toolkit Apps are built with, is a layer on top of the contract: its `ctx` services and
its SDK hooks call Crew API operations. App Kit also keeps what is not a call to the gateway:
code that runs inside the gateway, and the way an App's pages appear in the dashboard.

#### 10.1 What an installed App uses today

Today an installed App reaches the gateway through App Kit alone. It calls `/api/*` routes with
an app token, or calls `ctx` services from code that runs in the gateway. Those routes are
Internal (see [Three tiers](#2-three-tiers)), so nothing in this contract covers them. An app
token is refused on every `/v1` route except the frozen `/v1/chat/completions`, where it reaches
only the App's own chats. A chat an App Kit surface opened is not reachable with a grant's
credential, `chats:write` included (amendment, 2026-12-31, accepted by maintainer buluoray on 2026-12-31, as recorded in https://github.com/kirodotdev/KiroCrew/pull/63411#issuecomment-8273555400). An App that runs unattended
work, such as one that turns new issues into pull requests on a team's shared Kiro Crew,
depends on these App Kit surfaces:

| App Kit surface | What the App does with it |
|---|---|
| Chat slots (`permissions.chatSlots`, `ctx.chat_slots`) | Opens work chats the owner can see in the dashboard, sends to them, stops, archives and reads them, files them in folders and tags them |
| Unattended turns (`permissions.workerAutoApprove`, `permissions.unattended`) | Runs the tool calls of its own chats and tasks with nobody watching: on its own worker chats under a grant of at most 24 hours, and in its own tasks only for tools on the task's list. The owner approves the permission at install, and it never goes above the approval-mode policy |
| GitHub CLI (`permissions.githubCli`, `ctx.github_cli`) | Has the gateway run `gh` commands from a fixed catalog with the person's `gh` login; the App never receives the token |
| Slack (`permissions.slack`, `ctx.slack`) | Posts and edits its own messages in the channels the owner set up, and links a thread to one of its chats |
| The gateway's HTTP application (`ctx.http_app`, given to an App with a `routes` hook) | Serves its own routes and background work from inside the gateway |
| Storage, configuration and pages | Keeps its own data, reads the settings the owner gave it, and shows its own pages |

Until each surface has a Crew API operation, the App Kit surface is what such an App relies on.
It is kept working as it is, and is changed only as App Kit's own seam level says (see 10.4).

#### 10.2 The installed-App credential

1. When the owner turns an installed App on, the gateway creates a grant for it. The grant's
   kind is `installed`. The gateway sets the kind; no request can choose it.
2. The App's consent is its install: the scopes and entitlements of the grant are the ones its
   manifest declares and the owner approved at install, or later on the App's page. A
   permission an update adds is not in the grant until the owner approves it.
3. The gateway hands the grant's access token to the App's backend, to its pages and to its
   `ctx`. The token is never written where the App's agents can read it.
4. Turning the App off pauses the grant. Removing the App revokes it. The owner sees, pauses and
   revokes it on the same Owner routes as any other grant.
5. The token is judged like any delegated credential: tier, binding, entitlement, then scope
   (see [Three tiers](#2-three-tiers)). It reaches only what its own grant created.
6. **Installed-only entitlements** (amendment, 2026-12-10; accepted by a maintainer on
   2026-12-10, as recorded in [#50485](https://github.com/kirodotdev/KiroCrew/pull/50485)). Some scopes are issued only to a grant
   of kind `installed`. Each scope that only a grant of kind `installed` may hold needs an
   entitlement that is issued only to such a grant: `turns.unattended` for unattended turns,
   `github.run` for `github:run` and `bots.create` for `bots:create` (the last: amendment,
   2026-12-21; accepted by maintainer Bolin Chen on 2026-12-22, as recorded in
   https://github.com/kirodotdev/KiroCrew/pull/56721#issuecomment-7940580569). A grant of any other kind that asks for one is refused it at
   consent. A request that needs one and lacks it is answered 403 `entitlement_required`, with
   the entitlement named in the body, as for any entitlement (see
   [Scopes and entitlements](#32-scopes-and-entitlements)).

#### 10.3 First operations

The first operations an installed App needs, in this order:

1. **Visible work chats** (amendment, 2026-12-31, accepted by maintainer buluoray on 2026-12-31, as recorded in https://github.com/kirodotdev/KiroCrew/pull/63411#issuecomment-8273555400; it replaces this item as accepted on
   2026-12-10, in which `POST /v1/conversations` took an optional `crew.chat` object). An app whose
   grant holds `chats:write` creates a chat in the owner's dashboard with `POST /v1/crew/chats`,
   naming its title and the Bot the chat runs on, one the grant may run. The chat is filed in a
   folder named after the app. The chat belongs to the grant that created it, not to the app's
   name: a new grant of the same app does not reach it. The app reaches only the chats its grant
   created this way; any other chat id, including one an App Kit surface opened for the same App,
   is answered as an unknown id. On its own chat the app sends messages, reads the turns it
   started, cancels them, sees and takes back the messages it queued, runs one of them now, and
   closes the chat, as the route table says. On `/v1/crew/chats` only the app reaches its chats;
   the owner uses them in the dashboard. `POST /v1/conversations` takes no `crew.chat`, and
   amendment (2), 2026-11-26, on `POST /v1/conversations` in `crew-public.yaml` is unchanged.

   Every turn in an app's chat runs as a turn of that app's grant, including one the owner starts
   by typing there: each tool call that acts waits for the owner (the engine does not wait when it
   only reads tool names and descriptions to find a tool, an exception to "the one exception" in
   item 2 and to (2) of the amendments, 2026-12-03, on `POST /v1/responses`), and the chat's
   approval mode, the tools the owner chose to always allow and the owner's earlier approvals in
   the chat do not answer it.
   Only in a turn the app started does `turns.unattended` (item 2) run a listed tool without
   asking. `chats:write` is not only an installed App's: the grant of an app that is not installed
   can hold it too. `turns.unattended` is an installed App's only, so in the chat of an app that is
   not installed every call that acts waits for the owner. The list a turn of the app runs is the
   part the owner approved for the App's own chats, not the part for the App's Bots. A turn the
   owner starts in the chat is a turn of the grant, yet the list never runs in it: an exception to
   10.3 item 2. A message the app sends while another turn runs waits in the chat's queue; it
   never joins that turn.

   No Crew API instance event is sent for an app's chat: no `chat.created`, `chat.updated`,
   `chat.closed`, `chat.turn.started` or `chat.turn.completed`, on the stream of the app's grant,
   of any other grant or of the machine owner, whether or not the grant holds `chats:list`. This
   is an exception to items 1, 2 and 3 of "Chat turn events" (amendment, 2026-12-10), to items 2
   and 6 of "Chat turn event delivery" (amendment, 2026-12-11) and to the chat list events, which
   follow those rules. On `/v1/crew/chats` the machine owner does not reach an app's chat either.
   The app learns that its turn ended from that turn's stream, while its grant works. The App Kit
   frame `chat.turn.completed` follows item 7 of "Chat turn events" unchanged: an App whose
   `permissions.events` holds `slots:all` (or `*`) gets it for an app's chat as for any other, and
   no other App does, since `slots:user` does not cover a chat an app made (amendment, 2026-12-31, accepted by maintainer buluoray on 2026-12-31, as recorded in https://github.com/kirodotdev/KiroCrew/pull/63411#issuecomment-8273555400).

   The app's items and stream hold only the turns it started: its own messages, the replies, and
   those turns' tool calls with their input and output. They leave out the owner's messages in the
   chat and the turns the owner starts. A message the app queues never shares a turn with the
   owner's messages. When the owner steers into a turn the app started, the turn is the owner's
   from then on: `turns.unattended` stops running listed tools without asking, including for a call
   already waiting. The app sees its part of that turn from before the steer and nothing after, and
   its stream ends with `response.incomplete` and its items stop where the steer joined; neither
   waits, and items carry no separate mark. Any other message steered into the app's turn makes it
   the owner's the same way. A call asked while a steer is being sent waits for the owner, even if
   the steer is then refused. While the steer is being sent, the app cannot cancel the turn or run
   one of its queued messages now; once a refused steer is taken back, it can again. A turn whose
   reply grows past what the app's stream holds ends for the app there: its stream ends
   `incomplete`, and its items hold what the turn wrote until then, a little more than the stream
   sent, and nothing after, with no separate mark. From there the turn is the owner's, as after a
   steer. The Bot has the whole chat, so a reply to the app may repeat what the owner wrote there
   (amendment, 2026-12-31, accepted by maintainer buluoray on 2026-12-31, as recorded in https://github.com/kirodotdev/KiroCrew/pull/63411#issuecomment-8273555400).

   The chat's turns, the ones the owner starts there included, do not read the Bot's guide files
   and do not work in the Bot's folder; their memory comes from the Bot's own memory store, as the
   grant's memory setting allows. For the guide files this is an exception to "its rules apply" in
   the `bots:chat` entry of `x-crew-scopes` in `crew-public.yaml` (amendment, 2026-12-31, accepted by maintainer buluoray on 2026-12-31, as recorded in https://github.com/kirodotdev/KiroCrew/pull/63411#issuecomment-8273555400).

   One part of the grant's memory setting does not apply to the app's chat: whatever the setting,
   the owner and that app can read the chat, and it stays open in the owner's dashboard after a
   restart. The Bot's memory, the search of earlier chats and what is learned from the chat follow
   the setting as in any other chat. The chat's session still runs in the mode the setting names
   (`read` incognito, `none` temporary, `read_write` persistent), but the chat is kept and read
   whatever that mode: an exception to what that mode does to any other chat (amendment, 2026-12-31, accepted by maintainer buluoray on 2026-12-31, as recorded in https://github.com/kirodotdev/KiroCrew/pull/63411#issuecomment-8273555400).

   While the owner has paused the grant, or turned the App off, no turn runs in the chat, the
   owner's included, and the app's requests are refused; the turn that was running stops. The owner
   who types there is told why and what to do: "This app is paused, so this chat can't run turns
   now. Resume it with kirocrew grants resume GRANT_ID to keep going.", with the id of the chat's
   grant in place of `GRANT_ID`, or, when an installed App's grant stops for a reason other than
   the owner's pause, such as its App or its feature preview being off, "This app is off. Turn on
   "Let installed Apps chat with your Bots" in Settings > Developer > Feature previews and
   try again. If it is still off, enable the App in Apps, turning it off first if it is on.
   Scheduled jobs of the App that you deleted will come back." Turning the preview on is enough
   when only the preview is off. The App step is for a grant that turning the App off paused: an
   enable made while that preview is off resumes nothing, and turning the preview on later does
   not resume such a grant. Turning an App off forgets which of its scheduled jobs the owner
   deleted, so the next enable registers them again, and the text says so. When the App's folder
   is gone, or the grant was made for an earlier install of the App, neither step helps: the
   grant is revoked, by the enable or at the gateway's next start, and the chat then answers as
   for a revoked grant. An owner who paused an installed App's grant gets the first text:
   enabling the App does not end that pause. Messages that wait in the chat, the app's included,
   stay in its queue and do not run. After the resume they still wait there and do not run by themselves: the owner sends one from the chat in the dashboard, and the
   app runs one of its own with `POST /v1/crew/chats/{chat_id}/queue/{message_id}/run`. Once the
   grant is resumed the chat works again. When the grant is revoked, or the App is uninstalled, the
   turn running in the chat stops, whoever started it, and its waiting approvals are refused. When
   the grant runs out, that does not stop the turn running then: it can run to its end, each tool
   call that acts waits for the owner, and the app's requests are refused. The gateway still stops
   that turn when it next stops the turns of grants that no longer work, for example after another
   app gives up its grant or the owner changes a grant's Bots. Whether the grant is revoked,
   runs out or the App is uninstalled, the messages the app queued are taken back, and the messages
   the owner queued stay in the queue for the owner and do not run; this happens before any of them
   would run, and holds after a restart. An owner who sends one of them while the grant is paused,
   off, revoked or run out is told why, and it stays in the queue. While the gateway cannot read
   the grant's record, no waiting message in the chat runs. When the owner takes the chat's Bot off
   a grant that still works, no turn runs in the chat: each message waiting there, the owner's and
   the app's, leaves the queue when its turn would start, and that turn ends on a row saying the
   chat runs only as a Bot the grant allows. The turn running when the Bot is taken off is not
   stopped. The chat stays in the owner's dashboard, its history readable, and runs no further
   turn; the owner can copy it into a new chat of their own, which carries neither the grant nor
   the chat's approvals and is filed where a new chat of theirs goes (amendment, 2026-12-31, accepted by maintainer buluoray on 2026-12-31, as recorded in https://github.com/kirodotdev/KiroCrew/pull/63411#issuecomment-8273555400).

   The app closes its chat only while no turn runs and nothing the owner queued waits there;
   otherwise the answer is 409 `chat_busy` and nothing is stopped. When the owner closes the chat,
   the app's sends are refused with 409 `chat_closed` once the close is saved (404 `not_found`
   while it runs), and the app cannot open it again. After
   either side closes it, the chat leaves the app's list, its items, queue and stream answer the
   app 404, a send answers 409 `chat_closed`, and a close answers that it is already closed. When
   the app closes it, the chat also leaves the owner's sidebar (amendment, 2026-12-31, accepted by maintainer buluoray on 2026-12-31, as recorded in https://github.com/kirodotdev/KiroCrew/pull/63411#issuecomment-8273555400).
2. **Unattended turns.** The entitlement `turns.unattended`, issued only to a grant of kind
   `installed`, holds a list of tools the owner approved. A turn of that grant runs a tool call
   on the list without asking; any other call waits for the owner as before. The approval-mode
   policy and the owner's security policy still apply, and an App still never answers an
   approval. In an app's own chat (item 1), only a turn the app started runs the list; a turn the
   owner starts there waits for the owner on every call that acts (amendment, 2026-12-31, accepted by maintainer buluoray on 2026-12-31, as recorded in https://github.com/kirodotdev/KiroCrew/pull/63411#issuecomment-8273555400).

   **The exception to "every tool call waits"** (amendment, 2026-12-10; accepted by a maintainer
   on 2026-12-10, as recorded in [#50485](https://github.com/kirodotdev/KiroCrew/pull/50485)). Two earlier texts say a grant's
   turn never runs a tool call unasked, and both keep holding
   for every grant that is not of kind `installed`. Amendment (2), 2026-12-03, on
   `POST /v1/responses` in `crew-public.yaml` reads: "Every tool call in it waits for the
   owner's answer". This RFC's Status says of a turn a local app credential runs: "that turn
   takes none of the gateway's auto-approvals". With this amendment, a turn of a grant of kind
   `installed` that holds `turns.unattended` is the one exception, and only for a call on that
   grant's list. The OpenAPI text changes in the change that builds `turns.unattended`.

   **An App's turns on its own Bots** (amendment, 2026-12-22, accepted by maintainer
   buluoray on 2026-12-23, as recorded in
   https://github.com/kirodotdev/KiroCrew/pull/57202#issuecomment-8005210820; two later edits
   accepted by maintainer bolichen97 on 2026-12-25, as recorded in
   https://github.com/kirodotdev/KiroCrew/pull/57202#issuecomment-8057591645; the decision is in
   [#56788](https://github.com/kirodotdev/KiroCrew/issues/56788#issuecomment-7962971496)).
   An App can also run a turn on a Bot it created, with `ctx.members.run`. That turn runs a tool call
   without asking when the call is on the `turns.unattended` list of the App's own grant of kind
   `installed`. The gateway applies the checks it applies to a Crew API turn of that grant,
   through the same code:

   - It reads the grant, the App and the list again for every call.
   - A governance check it cannot run refuses the call.
   - It writes the audit row before it approves the call. When it cannot write the row, the call
     waits for the owner.
   - When the owner pauses or revokes the grant, turns the App off or takes a tool off the list,
     the list no longer runs that tool: the next call only the list would have run waits for
     the owner.
   - The App's page tells the owner, and no App credential, which Bots the part covers: the ones
     the App created, and any it creates later.

   The owner approves this apart from the App's own chats. The gateway stores which of the two
   an approval covers and decides from that, never from a version number. An install shows both.
   It approves the part for the App's own chats as it does today for everything an App declares,
   and the part for the App's Bots only where its prompt listed it. When the owner already trusts
   the App, or allows all third-party Apps, a new install opens no prompt: the part for the App's
   own chats is approved as today, and the part for its Bots waits for the owner in the App page's
   existing approval of new permissions.
   An approval given before this amendment covers the App's own chats and stays in force; the
   part for the App's Bots waits for the owner in the App page's existing approval of new
   permissions. Until then such a call asks the owner, as before.

   A call that is not on the list waits for the owner, as before. So does a call that a held Bot
   limit, a person-only rule or the operator's `confirm_tools` names, or that one of the owner's
   own hooks blocks. The approval-mode policy and the owner's security policy still apply, and
   an App still never answers an approval. This covers only a Bot the App itself created: a turn
   on a Bot the owner made is not covered. With this amendment, "a turn of a grant of kind
   `installed`" in the paragraph above includes such a turn.
3. **GitHub commands.** `POST /v1/crew/github/commands/{command_id}` runs one command from the
   gateway's fixed catalog that the grant holds, with the scope `github:run`, issued only to a
   grant of kind `installed`. The answer carries the exit code and the redacted output, never a
   token.

Schedules, workflows and helper Bots in [The Public endpoints](#31-the-public-endpoints) serve a
grant of kind `installed` when they are built. Slack messages, the App's configuration and
inbound events follow as their own operations.

#### 10.4 Moving App Kit onto the contract

Proposed amendment (2026-12-18): the `installed_app_crew_api` Feature Preview, which carries
10.2 and items 2 and 3 of 10.3, is on by default (its owner approved this on 2026-12-18), and
the owner can still turn it off. The steps below ship behind a Feature Preview of their own.

Every step of this section ships behind one Feature Preview that is off by default. While it is
off, an installed App works exactly as before: the gateway creates no grant for it, and its
`ctx` services and the `/api/*` routes it calls run their existing code. The Feature Preview is
removed only after installed Apps have been shown to keep working with it on.

1. A `ctx` service whose capability has a Crew API operation calls that operation's code inside
   the gateway. Its name and its arguments do not change.
2. When an `/api/*` route an App uses has a Crew API operation, the route keeps answering an
   app token, with a `Deprecation` header that names the operation, for at least 12 months
   (proposal, not final). Its one basis is the 12 months a preview operation gets in
   [Versioning](#9-versioning-and-compatibility): an App's author follows in two or three
   releases.
3. Each step raises App Kit's seam level, so an App can tell what its host offers.
4. Staying in App Kit, on purpose: code that runs inside the gateway (an App's hooks), the way
   an App's pages appear in the dashboard, an App's own storage, and the helper functions of
   its backend. None of them is a call to the gateway.
5. Never in the Crew API: answering an approval in a chat of the owner. App Kit's
   `permissions.sessionApproval` stays an App Kit permission the owner grants at install, and
   no Crew API scope carries it.

## Security considerations

- **Fail closed on identity.** An unknown credential kind, a non-Public endpoint, a resource from
  another grant, a missing entitlement or a missing scope is refused before any handler runs.
- **No self-approval.** A delegated credential cannot answer approvals by construction.
- **No existence leaks.** Resources outside the grant answer 404, not 403. The instance stream is
  numbered per grant, so sequence numbers do not show activity elsewhere.
- **Content stays in the user's Kiro Crew.** Events and webhooks carry ids, never message bodies.
  Search queries travel in request bodies, not URLs.
- **Two gates on sensitive capabilities.** Memory recall, knowledge search, schedules, workflows and
  notifications need an entitlement the app holds and a scope the user granted. A conversation with
  a Bot (`bots:chat`) has no entitlement: the user ticks the scope and each Bot by hand, and the
  grant's memory setting says whether the Bot reads its memory.
- **Chat titles (proposed amendment, 2026-12-06).** A chat's title is written from its first
  messages and can name its topic. `chats:list` returns titles only while the grant's `chat_titles`
  is on, and the consent page says so. An exception: an app's own chat (`chats:write`, 10.3 item
  1) carries its title, to that app, whatever that setting (amendment, 2026-12-31, accepted by maintainer buluoray on 2026-12-31, as recorded in https://github.com/kirodotdev/KiroCrew/pull/63411#issuecomment-8273555400).
- **Residual risk.** What an app lets the agent read (memory, knowledge, tool output) can flow to
  that app's own tools. `memory:read` and `knowledge:read` therefore never reach a Bot's private
  memory, and no scope lets an app write memory directly. A conversation with a Bot (`bots:chat`) is
  the one place a Bot's memory can reach an app: the Bot reads it and may repeat it in its answer.
  The consent page says so, the grant's memory setting controls it, and for a grant issued to a
  third party's product it is off unless the user turns it on. With the memory setting
  `read_write`, such a conversation can also become part of the Bot's memory; that setting is never
  the default. An exception to "the one place": an app's own chat (`chats:write`, 10.3 item 1) is
  a second place, under the same memory setting, and there the Bot can also repeat what the owner
  wrote in the chat, whatever that setting (amendment, 2026-12-31, accepted by maintainer buluoray on 2026-12-31, as recorded in https://github.com/kirodotdev/KiroCrew/pull/63411#issuecomment-8273555400).

## Alternatives considered

| Question | Chosen | Not chosen | Why |
|---|---|---|---|
| Compatible surface | OpenAI Responses subset | Chat Completions; a new API only | Responses has conversations, tool calls and approval items; Chat Completions has none of them |
| Stream shape | The stream of one turn follows the Responses subset; everything else is Kiro Crew's own event stream, `/v1/crew/events` | An ACP-shaped stream to third parties; the shape of another vendor's model API; only our own event set | ACP assumes the other side is the user's own interface, which answers approvals and can read files; a third-party app can do neither. ACP's remote transport is still a proposal. The gateway already turns each engine's ACP into its own events, so sending ACP out would save no conversion. With the Responses shape, a language the SDK does not cover can use an existing OpenAI client as transport |
| Tool progress and plan updates | Only on the event stream | Extra `crew.*` events in the turn's stream | The turn's stream stays to events an OpenAI client knows; these records must be replayable by cursor after a disconnect |
| Unsupported fields | Refuse with 400 what changes what runs or what is stored; ignore what only tunes generation, and list it | Ignore all; refuse all | Ignoring silently hides that a field had no effect, so ignored fields are listed; refusing all breaks an app each time it upgrades its OpenAI SDK |
| A client on an old minor version | Never refused inside `/v1` | Compatible with the previous minor version only, then 400 | Each user's Kiro Crew upgrades on its own; a version floor would break live apps within weeks |
| Existing `/api/*` routes | Internal by default, promoted with a reason | Freeze them as the contract | The dashboard depends on them in many places; freezing would stop it changing |
| Where Owner endpoints live | All under `/v1/crew/owner/` | Mixed with Public under `/v1/crew/`, told apart by a per-endpoint list | The path tells the tier; middleware and anything in front of the gateway can refuse by prefix |
| SDK packaging | One package, four entry points | Two packages; one entry point | One version number; the boundary is on the server anyway |
| Capability bundles | No Public endpoint; they follow the consent and the grant, with settings in Owner | A separate install endpoint | Two life cycles would drift apart; a delegated credential stands for the app and must not install things by itself |
| Listing conversations | `GET /v1/conversations` | `/v1/crew/conversations` | No clash with OpenAI's paths; one fewer path to learn |
| Cursor | One increasing integer per stream; the instance stream numbered per grant | An opaque string; a timestamp; one numbering shared by all callers | Readable, comparable, and maps onto SSE `Last-Event-ID`. A shared numbering would show an app how active the user is elsewhere |
| Stale cursor | 410 `resync_required` | Silently replay from the oldest | A silent replay lets the client think nothing was missed |
| Slow client | Disconnect it | Drop events | The contract promises no missed visible event |
| Minor version | A request header | The path; a query parameter | URLs stay stable across minor versions |
| Webhook address | Only from the consented manifest | Set through the API | An API-set address would let an app redirect callbacks the user never agreed to |
| Approval answers in Public | Embed credential only | Delegated credentials too | An app could otherwise approve its own tool calls |

## Open questions

| # | Question | Leaning |
|---|---|---|
| Q1 | How a conversation stream's `seq` stays continuous when one conversation runs on several engine sessions in turn | The event layer keeps the mapping; the crew log format does not change. The contract stays the same either way: one increasing integer per stream |
| Q2 | How these drafts and a second draft of this API, which is not in this repository, become one specification | Merge operation by operation into one file kept in this repository; the count of 59 changes with it |
| Q3 | Minor version format | Integer, `1.N` |
| Q4 | The Owner tier's compatibility promise | Three months from deprecation to removal (proposal, not final); experimental in the SDK |
| Q5 | Whether a dashboard session that is not the owner's may use the Owner tier | No. What such a session needs goes through the Public tier with its own credential; until then it keeps using `/api/*`. Exception (amendment, 2026-12-23): a Shared Crew teammate's dashboard session may call the two chat reads in section 3.6. |
| Q6 | How a user answers an approval when the app has only a backend: the `approval_url` field, a reminder to the owner over the gateway's existing Web Push, and making the engine's 5-minute limit configurable | Do all three, in phase 2 |
| Q7 | Owner naming: everything under `/v1/crew/owner/`, the resource called `bots` in both tiers, and which existing routes are worth wrapping | Decided: the Bot roster is `GET /v1/crew/owner/bots`, because the contract, the `BotRoster` schema and the Public tier already call the resource `bots`; `members` is the dashboard's internal name. Still leaning: wrap only what the three callers in [Owner tier](#8-owner-tier) need |
| Q8 | The periods in [Versioning](#9-versioning-and-compatibility) (12 months for preview operations, 24 months for `/v1`), how old a Kiro Crew the contract tests cover (proposal: releases of the last 12 months), and who specifies the routes that are reachable without a token | All proposals without usage data |
| Q9 | Helper Bot templates and the per-grant cap | At most 16 helper Bots per grant (proposal) |
| Q10 | Whether the stream shape in [Public API](#3-public-api) stands: Responses subset for a turn, Kiro Crew's own event stream for the rest, no ACP-shaped stream to third parties | Yes |
| Q11 | Whether to declare compatibility with the Open Responses specification, which wants vendor extensions named with a `crew:` prefix where this RFC writes `crew.` | Change the prefix now, while no app depends on it; decide on the declaration after checking the whole specification |
| Q12 | Whether `bots:chat` is ever checked by default on the consent page | No. It hands an app a Bot's tools, so the user ticks the scope and each Bot by hand |
| Q13 | Who holds the names `@kiro/crew` and `kirocrew-client`, and whether they are published from this repository | The Kiro team holds both; this repository's CI publishes them |
| Q14 | Which real clients the compatibility check pins besides `openai-python` and `openai-node` | The two agent frameworks third parties use most |

## Appendix: the OpenAPI drafts

| File | Contents |
|---|---|
| [`crew-public.yaml`](assets/crew-api/crew-public.yaml) | The 49 Public operations: request and response schemas, examples, security and scope, entitlement, phase, error responses, SSE event lists, and the `webhooks` callback |
| [`crew-owner.yaml`](assets/crew-api/crew-owner.yaml) | The 11 new Owner operations in full, the one wrapped route, and the 96 candidate routes as a list |
| [`components.yaml`](assets/crew-api/components.yaml) | The error body, pagination, the Response object, stream and instance events, quota headers, `Idempotency-Key`, request id, webhook signature headers, tool errors |
| [`redocly.yaml`](assets/crew-api/redocly.yaml) | Lint configuration; run `npx @redocly/cli lint` in that directory |

Each operation carries `x-crew-tier`, `x-crew-scope`, `x-crew-phase`, `x-crew-reuses` (existing code
it can build on), `x-crew-coverage` and, where they apply, `x-crew-entitlement`,
`x-crew-stability` (`preview` for phase 1b) and `x-crew-depends-on` (an open question above).
