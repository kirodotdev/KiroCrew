---
title: A user provider list on the Strands harness — own keys and base URLs, many providers, switch per chat
summary: "Accepted 2026-12-14 by maintainer iamwhatever, who merged [#52937](https://github.com/kirodotdev/KiroCrew/pull/52937). Landed: [#52974](https://github.com/kirodotdev/KiroCrew/pull/52974) (pins) and [#52984](https://github.com/kirodotdev/KiroCrew/pull/52984) (engine side). In flight: [#53262](https://github.com/kirodotdev/KiroCrew/pull/53262) (the provider list, card, picker and Test connection). Verified at `72ed34965c`: Strands takes one built-in provider (`agent.strands_provider`) and maps only `STRANDS_ENV_NAMES` as `secret://` values, with no `ANTHROPIC_BASE_URL` or `OPENAI_BASE_URL`; the gate swaps requests only for `bedrock-mantle`. Proposes `agent.strands_providers`, a list of owner providers with their own key and base URL picked per chat, three gate swaps with no redirects, host `ANTHROPIC_*`/`OPENAI_*` popped at launch, and LTS kept off by D6 and D13. Replaces the route of [#52004](https://github.com/kirodotdev/KiroCrew/pull/52004). Part of [#1693](https://github.com/kirodotdev/KiroCrew/issues/1693)"
status: in-progress
author: iamwhatever
created: 2026-12-14
last-audited: 2026-12-14
audited-at: 72ed34965c
doc-pr: 52937
implementation-prs: [52974, 52984, 53262, 53701, 54526, 54436]
tracking-issues: [1693]
supersedes: []
superseded-by: []
---

# RFC: A user provider list on the Strands harness — own keys and base URLs, many providers, switch per chat

**Status:** in progress: accepted 2026-12-14 (merged in #52937). PR1a (#52974, the 0.7.0 pins) and
PR1 (#52984, the engine side driven by `agent.strands_env`) are on main, and so is PR2
(#53262: `agent.strands_providers`, its settings list, the chat picker and Test connection).
All of PR4 is on main: the one-click Python environment from #53701
(`agent_sdk/strands_python_env.py`), the secret headers for relays from #54526
(`headers` in `config/strands_providers.py`, sent by the gate) and model discovery from #54436
(Fetch models, `dashboard/handlers/strands_provider_check.py`). PR3 is not. Measured
against `main` at `72ed34965c`; paths are under `src/kiro_crew/` unless they start with `docs/`,
`test/`, `website/` or `.github/`. Upstream code was read in `@strands-agents/cli` 0.6.0 and 0.7.0,
`strands-harness` 0.6.0 and 0.7.0, `strands-agents` 1.69.0 and `anthropic` 2.20.0. `gate` means
`agent_sdk/gate_extensions/strands/kiro_crew_strands_gate.py`.

This RFC replaces the route of
[#52004](https://github.com/kirodotdev/KiroCrew/pull/52004) (Kiro BYO as `packages/kiro-byo`, a
second engine). It brings that PR's main features into the Strands harness Crew already ships.

## Summary

Add one persisted setting, `agent.strands_providers`: a list of model providers the owner keeps in
Settings > Agent Harness > Strands. Each entry has its own key (a vault reference), its own base URL
and its own model ids. A chat picks `<entry id>/<model>` from the model picker and can switch at any
time. Nothing else about the Strands harness moves: the same CLI, the same sealed gate module, the
same one-shot key file, the same tool-routing proof.

Every entry rides one of the CLI's existing provider prefixes (`openai` or `anthropic`) through one
of three wires: OpenAI Responses, OpenAI Chat Completions, or Anthropic Messages. The gate swaps the
model build for all three wires so that each request re-checks the base URL and never follows a
redirect. The host's own `ANTHROPIC_*` and `OPENAI_*` provider variables never reach the Strands
child.

The setting is code-exec class for change cards. LTS cannot select Strands, so the feature stays off
there with no new switch. The work lands in seven pull requests after this one, listed in
[Migration plan](#migration-plan).

## Motivation

### Current state

- Strands is a selectable harness on `oss` (`agent.acp_backend = "strands"`). The owner picks one
  built-in provider (`agent.strands_provider`, one of `STRANDS_PROVIDER_CHOICES` in
  `config/sections_agent_env.py`) and one model (`agent.strands_model`). `strands_configured_model`
  (`acp/harness/strands.py`) joins them as `<provider>/<model>`.
- Keys go through `agent.strands_env`, a map of names from `STRANDS_ENV_NAMES`
  (`config/sections_agent_env.py`). Every value must be a `secret://` reference, URLs and regions
  too (`STRANDS_ENV_LITERAL_GUIDANCE`). `ANTHROPIC_BASE_URL` and `OPENAI_BASE_URL` are not on the
  list, so no base URL can be set for the `openai` or `anthropic` prefixes.
- At spawn, Crew writes the mapped vault values to an owner-only key file
  (`acp/harness/strands_keys.py`, `write_keys_file`). The gate reads it into its own `os.environ`,
  deletes it, and goes non-dumpable on Linux. The launch pops the mapped names plus
  `STRANDS_CREDENTIAL_NAMES` from the child env and lists them as withheld
  (`acp/harness/strands.py`, the `withheld = sorted({*vault_env, *STRANDS_CREDENTIAL_NAMES})` line).
- The gate already rewrites one provider's requests: for `bedrock-mantle` it swaps how each request
  finds its key and base URL (`_mantle_helpers`, `_mantle_build` in `gate`), and refuses to start if
  a class or attribute it relies on is gone. The gate is SHA-pinned (`STRANDS_GATE_SHA256`).
- The Strands CLI accepts seven prefixes only: `bedrock`, `bedrock-mantle`, `anthropic`, `openai`,
  `google`, `ollama`, `litellm` (CLI `config/store.js` `PROVIDER_IDS`; the harness's `_PROVIDERS`
  table in `strands_harness/models.py` is the same closed set). This holds in 0.6.0 and 0.7.0.
- The chat picker offers `auto` plus the one settings model for Strands
  (`agent_sdk/drivers/acp.py` `settings_default_model`).
- The three Strands settings are in `_CODE_EXEC_SETTINGS` (`change_card_catalog_kinds.py`), so an
  agent-proposed change to them shows as a code-exec change card.

### Problem

1. **No own base URL.** A user with a DeepSeek, Kimi, Qwen, Zhipu, MiniMax or Volcengine key, or a
   relay, cannot point Strands at it. These vendors speak the OpenAI Responses, OpenAI Chat or
   Anthropic Messages API, which Strands already has, but the base URL names are not mappable.
2. **One provider at a time.** Switching provider means editing settings and relaunching. #52004's
   main value is several providers and free switching per chat.
3. **Host env reaches the child.** The global agent scrub keeps `ANTHROPIC_*` on purpose (the claude
   harness contract, `sandbox_tiers.py`) and nothing scrubs `OPENAI_*`. The Strands launch pops only
   the mapped names and `STRANDS_CREDENTIAL_NAMES`. So a gateway started with a Claude-proxy
   `ANTHROPIC_BASE_URL` sends the vault's `ANTHROPIC_API_KEY` to that proxy when the owner picks the
   built-in `anthropic` provider. This is a gap on `main` today.
4. **Redirects.** The Anthropic SDK client follows redirects by default (`follow_redirects=True` in
   `anthropic/_base_client.py`). A redirect on a user base URL could carry an `x-api-key` header to a
   host nobody chose.
5. **The `anthropic` prefix sends Claude-only fields to any model.** `strands_harness/models.py`
   treats any id that does not match the Claude pattern as an adaptive-thinking Claude, and sends
   `thinking: {type: "adaptive"}`, `output_config` and cache TTLs. An Anthropic-compatible vendor
   may reject them.
6. **#52004 is a second engine.** It adds 877 files under `packages/kiro-byo` with its own wires,
   router, keychain store and UI, beside the harnesses whose parity invariants Crew already tests.
   The maintainers would own an engine they cannot test against vendor keys.

## Goals

- An owner can add, edit, remove and test providers in Settings, each with its own key and base URL,
  CN vendors included.
- A chat picks `<entry>/<model>` and can switch per chat.
- Keys stay in the vault and reach only the gate, through the one-shot key file, one entry at a time.
- No request on a user base URL follows a redirect; the URL is re-checked per request.
- No new harness, no new engine, no new CLI prefix.
- LTS stays as it is.

## Non-goals

- No own engine, no Rust harness, no KAS change ([Alternatives considered](#alternatives-considered)).
- No change to other harnesses, or to `agent.provider` (still fixed to `acp`).
- No model-routing forms, router, spend backstop, balance pages or usage pages.
- No token or coding-plan presets in v1 (a plan URL can still go in a Custom entry).
- No upstream Strands change as a precondition. Upstream asks are listed; nothing waits on them.

## Design

### Relation to existing rules and RFCs

- The work stays inside `agent.acp_backend = "strands"`, the seam `agent.strands_provider` has used
  since [#26559](https://github.com/kirodotdev/KiroCrew/pull/26559). The "Other providers" rule in
  [oss-fork-boundaries](../system-specs/oss-fork-boundaries.md) (`agent.provider` fixed to `acp`)
  is not touched.
- [rfc-pluggable-model-providers](rfc-pluggable-model-providers.md) (draft) covers nearby ground for
  every harness. This RFC is narrower (Strands only) and does not supersede it.
- LTS: [rfc-crew-lts-edition](rfc-crew-lts-edition.md) D6 (KAS is the LTS harness) and D13
  (`harness_use` names only `kas`, `kiro`, `claude`).
- Own Bedrock credentials: [rfc-host-credential-vending](rfc-host-credential-vending.md), amended
  later (see [Own Bedrock](#own-bedrock)).

### Decisions recorded

The owner ruled on these before this RFC. They are inputs, not open questions.

| # | Decision |
|---|---|
| 1 | Config is a **list** of providers, picked per chat |
| 2 | No token or coding-plan presets in v1 |
| 3 | Base URLs are **plain text** in `config.json`, for all four Strands URL names (`ANTHROPIC_BASE_URL`, `OPENAI_BASE_URL`, `LITELLM_BASE_URL`, `OLLAMA_HOST`); `secret://` stays accepted |
| 4 | One-click Python environment comes later (PR4) |
| 5 | A long preset list, but a preset ships only after a live check passes |
| 6 | First live-check batch: DeepSeek, Kimi (Moonshot), Qwen (Bailian), Zhipu, MiniMax, Volcengine Ark. The owner supplies these keys at PR1. Other presets stay Custom-only until keyed |
| 7 | A weekly vendor canary on `main` only, with owner-held repo secrets (PR2b) |
| 8 | The #52004 features listed under [Supersession](#supersession-of-52004) are accepted v1 scope loss |
| 9 | An own engine stays a recorded later option, with named triggers |

### Config shape

`agent.strands_providers: list[StrandsProviderEntry]`, default `[]`.

| Field | Type | Example | Rules |
|---|---|---|---|
| `id` | slug | `kimi` | unique; not a built-in prefix (`openai`, `anthropic`, `bedrock`, …); shown as `kimi/<model>` |
| `preset` | string | `moonshot` | spawn uses it only to look up the preset's flags in a Crew-side table (`acp/harness/strands_presets.py`); unknown → none |
| `wire` | enum | `openai-chat` | `openai-responses`, `openai-chat`, `anthropic`, `bedrock`, `bedrock-mantle`, `google` |
| `base_url` | string | `https://api.moonshot.cn/v1` | plain text; checked ([Base URL rules](#base-url-rules)); refused for `bedrock`, `bedrock-mantle`, `google` |
| `key` | `secret://<name>` or empty | `secret://STRANDS_P_kimi_KEY` | a plain-text key is refused at load and save; empty only with a loopback base URL |
| `models` | list of ids | `["kimi-k2.7"]` | free text in v1 |
| `region` | string | `us-west-2` | required for `bedrock` and `bedrock-mantle`, refused otherwise; checked with the rule the gate already uses for mantle |
| `headers` | object of header name → `secret://<name>` | `{"X-Relay-Token": "secret://STRANDS_P_relay_HEADER_1"}` | optional, default `{}`; only on the three base-URL wires; values are vault references only. Rules in [Secret headers](#secret-headers) |

The last three `wire` values reuse today's built-in prefixes, so OpenAI, Anthropic, Bedrock and Gemini
can be list entries too (several Bedrock regions or accounts, for example).

The built-in settings `agent.strands_provider`, `agent.strands_model` and `agent.strands_env` stay
as they are, so no existing config moves. When a chat runs on a list entry, the built-in map is not
used for that launch.

Writes go through a keyed patch, as `merge_env_patch` does for `agent.strands_env`. Removing an
entry leaves its vault secret in place; the card offers to delete it, and offers that only when the
secrets-usage scan (`dashboard/handlers/secrets_usage.py`) shows no other setting uses it. A chat on a
removed entry is
refused at its next start with a remedy that names the entry.

### Change-card class

`agent.strands_providers` joins `_CODE_EXEC_SETTINGS` (`change_card_catalog_kinds.py`) beside
`agent.strands_env`. `config.json` is outside the agent's write reach, but an agent can propose a
change card; a card that rewrites `base_url` would send the vault key to a host the agent chose once
a person clicks yes. So no card may carry it: a proposal for `agent.strands_providers` is refused
with "set in Settings > Agent Harness > Strands > Your providers", as the keyed `agent.strands_env`
already is, and only a person adds or edits an entry. (Amended in the PR that built the list; the
first draft had the card show the base URL's host before and after, which a keyed change cannot
carry.) The plaintext-key
refusal in `config/loader_document.py` and the secrets-usage scan both extend to
`strands_providers[].key`.

### Wires on existing prefixes

No new prefix. The CLI refuses any other (`resolveModelTarget` throws `Unsupported model provider`).

| Wire | `--model` | Names in the key file |
|---|---|---|
| OpenAI Responses | `openai/<model>` | `OPENAI_API_KEY`, `OPENAI_BASE_URL` |
| OpenAI Chat Completions | `openai/<model>`, plus `KIROCREW_STRANDS_OPENAI_WIRE=chat` | `OPENAI_API_KEY`, `OPENAI_BASE_URL` |
| Anthropic Messages | `anthropic/<model>` | `ANTHROPIC_API_KEY` or `ANTHROPIC_AUTH_TOKEN`, `ANTHROPIC_BASE_URL` |

The wire flag and the per-preset flags below are written by Crew into the key file, never into argv
or env. Mapping names that start with `KIROCREW_` stay refused for users. The key-route proof's
expected names (`agent_sdk/tool_gate.py`, `_strands_keys_route_issue`) include the wire flag and every
per-preset flag, because the gate's load marker lists every name it read from the key file.

Per-preset flags, all data in the key file:

- **Field drops** on Responses: `include` (`reasoning.encrypted_content`), `prompt_cache_key`,
  `reasoning`. Upstream always sends `reasoning.effort` and `store: false`, and `include` when
  stateless.
- **Vendor thinking fields** on Chat: Kimi `{"type": "enabled", "keep": "all"}`, Zhipu
  `{"type": "enabled", "clear_thinking": false}`, as #52004's wires send them.
- **Extended thinking** on Anthropic: on only for presets whose live check passed with it.
- **Auth style** on Anthropic: `x-api-key` (default) or `Authorization: Bearer` through
  `ANTHROPIC_AUTH_TOKEN` (MiniMax).

### The three gate swaps

All three copy the shape of the `bedrock-mantle` swap:

- Keep the harness's own build, then replace how each request finds its key and base URL. The gate
  reads its environment per request, never at build (the read-back boot runs with a canary under
  every mapped name).
- Before swapping, check that the classes and attributes the swap relies on exist; refuse to start
  with a named reason otherwise.
- `follow_redirects=False` and a base URL re-check on **every** wire. The OpenAI SDK opens and closes
  an `AsyncOpenAI` per request, so the two OpenAI wires build their `httpx.AsyncClient` inside the
  per-call client-args resolver (a shared client would be closed after the first request). The
  Anthropic model builds one client at init, so that wire builds one client there and checks the URL
  at build; the URL comes from the key file and does not change.
- A loopback base URL gets `trust_env=False` (no env proxy). A remote one keeps the env proxy, because
  CN users reach global vendors through `HTTPS_PROXY`.

| Swap | When | What it builds |
|---|---|---|
| Responses | `openai` and `OPENAI_BASE_URL` set, no Chat flag | `OpenAIResponsesModel` with client args (key, base URL, `http_client`) per request, minus the preset's dropped fields. Upstream's `openai` build passes no client args at all, so this is the only place the redirect rule can live |
| Chat | `openai` and the Chat flag | `strands.models.openai.OpenAIModel(client_args=…, model_id=…)`, plus the preset's thinking fields. No thinking levels: the launch passes only `--effort auto` or `off` for a Chat entry. The Chat flag without `OPENAI_BASE_URL` refuses to start |
| Anthropic | `anthropic`, `ANTHROPIC_BASE_URL` set, id not Claude | the Anthropic model without adaptive thinking, `output_config` or cache TTL; extended thinking and auth style per preset flag. With no base URL (real Anthropic) nothing changes |

The gate is sealed and imports nothing from Crew, so its URL check is a copy of the Crew-side one; one
test runs the same URL cases against both.

**Chat-only reasoning vendors (Kimi, Zhipu).** Three routes, none wins on paper:

| Route | Keeps | Loses |
|---|---|---|
| Chat swap | effort `auto`/`off`; vendor `thinking` fields | reasoning replay: `OpenAIModel` skips `reasoningContent` when it replays history |
| Anthropic wire | thinking-block replay | vendor support per preset unproven |
| `litellm` | reasoning replay | `effort`, any thinking control; no redirect seam in its HTTP stack |

PR1's live check runs all three for Kimi and Zhipu and records them. The winner becomes the preset's
wire. A `litellm` win does not ship until it has its own redirect story.

### Base URL rules

One check, run at save, at spawn and in the gate:

- `https://` only. `http://` only for loopback (`localhost`, `127.0.0.0/8`, `::1`), with one
  exception below.
- No userinfo, no fragment. A path is allowed.
- No redirects, and a re-check per request ([The three gate swaps](#the-three-gate-swaps)).
- Refusals name the setting or entry, never the URL or the key, as `_validate_strands_env_mapping`
  does today.

Plain text is allowed for `ANTHROPIC_BASE_URL`, `OPENAI_BASE_URL`, `LITELLM_BASE_URL` and
`OLLAMA_HOST`, in `agent.strands_env` and in list entries. A `secret://` value stays accepted for all
four, so today's configs keep loading. `STRANDS_ENV_LITERAL_GUIDANCE` changes to say URLs may be
plain text.

**Ruling: LAN `http` for the two self-hosted names.** Today `OLLAMA_HOST` and `LITELLM_BASE_URL`
accept any value as a secret reference, so a LAN server such as `http://192.168.1.5:11434` works. A
loopback-only `http` rule would break it. This RFC decides:

- `OLLAMA_HOST` and `LITELLM_BASE_URL` also accept `http://` to an **IP literal in a private range**:
  `10.0.0.0/8`, `172.16.0.0/12`, `192.168.0.0/16`, `fc00::/7`. Not a hostname: a name can resolve
  anywhere, so `http://ollama.lan` is refused with the remedy "use the server's IP address, or
  https".
- The three vendor wires (`ANTHROPIC_BASE_URL`, `OPENAI_BASE_URL`, list entries) keep the
  loopback-only `http` rule. They carry vendor keys to internet hosts.

Why: these two names point at servers the owner runs. Refusing a LAN URL that works today breaks real
setups and protects nothing the owner has not already chosen. Ollama sends no key (Crew maps no
`OLLAMA_API_KEY`). `LITELLM_API_KEY` does cross the LAN in clear on such a URL; the configuration docs
say so, and https stays the advice. The check is still useful there: it refuses public `http`,
userinfo and fragments. These two prefixes have no gate swap, so their check runs at save and spawn
only.

### Keys and environment

Mechanism unchanged: vault → one-shot key file → gate `os.environ` → file deleted → non-dumpable →
withheld from children → load-marker proof. Rules added:

1. **One entry, one unit.** When a list entry is active, the key file holds only that entry's key,
   base URL and flags. It is never merged with `agent.strands_env`, so a built-in
   `ANTHROPIC_API_KEY` and an entry's `ANTHROPIC_BASE_URL` never meet.
2. **No inherited provider env.** Every Strands launch pops these host names and lists them as
   withheld, whatever is mapped: `ANTHROPIC_BASE_URL`, `ANTHROPIC_AUTH_TOKEN`, `ANTHROPIC_PROFILE`,
   `ANTHROPIC_CONFIG_DIR`, `ANTHROPIC_IDENTITY_TOKEN`, `ANTHROPIC_IDENTITY_TOKEN_FILE`,
   `ANTHROPIC_FEDERATION_RULE_ID`, `ANTHROPIC_ORGANIZATION_ID`, `OPENAI_BASE_URL`, `OPENAI_ORG_ID`,
   `OPENAI_PROJECT_ID`. The Anthropic client reads all of the Anthropic ones when no key is set. This
   also closes problem 3 for the built-in `anthropic` provider.
3. `ANTHROPIC_BASE_URL` and `OPENAI_BASE_URL` join `STRANDS_ENV_NAMES`; `ANTHROPIC_AUTH_TOKEN` joins
   `STRANDS_CREDENTIAL_NAMES`.

### Secret headers

(Amendment, PR4 scope.) Many relays (中转站) want one more header beside the key, such as a
tenant id or a second token. An entry may carry `headers`, and the gate sends them as the SDK
client's `default_headers`. This adds a persisted field that holds `secret://` references and new
`KIROCREW_` key-file names, so it is recorded here before the code PR.

**Shape and limits.** Checked by `strands_provider_entry_issue` (`config/strands_providers.py`) at
save, at spawn and in Test connection; load only repairs types (`coerce_strands_provider_entry`
gains the field):

- `headers` is an object of header name to value, at most **8** pairs. Absent and `{}` mean the
  same: no extra header. A non-object is coerced to `{}`, like the other fields' type repair.
- Allowed only on `openai-responses`, `openai-chat` and `anthropic`, the wires that send to a base
  URL the owner named. `bedrock`, `bedrock-mantle` and `google` refuse it ("has headers, which the
  `<wire>` wire does not take"). The built-in `agent.strands_env` gets no header names: every
  `KIROCREW_` name stays refused there.
- A name matches `[A-Za-z0-9][A-Za-z0-9-]{0,63}`, and names are unique ignoring case.
- These names are refused, ignoring case, because the SDK, the transport or the key route owns
  them: `authorization`, `proxy-authorization`, `x-api-key`, `api-key`, `cookie`, `host`,
  `content-type`, `content-length`, `transfer-encoding`, `connection`, `keep-alive`, `te`,
  `trailer`, `upgrade`, and any name starting `anthropic-`, `openai-`, `x-stainless-`, `proxy-` or
  `sec-`. The entry's key keeps one place, `key`, with its auth style set by the preset flag; a
  header cannot send a second copy around it or override the SDK's own fields.
- Every value is a `secret://<name>` reference. A plain-text value is refused at save and at
  spawn with "save it under Settings > Secrets", the rule `key` already has. Two places extend to
  `strands_providers[].headers.*`: the config-write refusal in `config/loader_document.py` (through
  `strands_providers_plaintext_ids`) and the config view's mask
  (`dashboard/handlers/core_config_view.py`).
- At spawn, after the vault read, each value must be non-empty, at most 4096 bytes and printable
  ASCII (`0x20`–`0x7E`, so no CR or LF). A missing secret or a bad value refuses the chat with a
  remedy that names the entry and the header name, never the value.
- The settings card stores each value in the vault as `STRANDS_P_<id>_HEADER_<n>` (the next free
  `n`), as it stores the key under `STRANDS_P_<id>_KEY`. The secrets-usage scan
  (`dashboard/handlers/secrets_usage.py`) counts header references, so removing an entry offers to
  delete a header secret only when nothing else uses it.

**How values travel.** The key's route: vault → one-shot key file → gate `os.environ` → file
deleted → non-dumpable → withheld from children. Never a launch env, never argv. The names list is
a preset-style flag, so the gate pops it from its `os.environ` on import, as it pops the five flags
it reads today. The values are vault-class, like the provider keys: they stay in the gate's own
`os.environ`, because the child-env proof needs every withheld name there (`parent_missing`), and
the gate reads them where it builds the client (per request on the two OpenAI wires, once on the
Anthropic wire), never at import. The key file gains:

| Name | Holds | Class in the launch |
|---|---|---|
| `KIROCREW_STRANDS_HEADER_NAMES` | a JSON list of the header names, in entry order | a preset-style flag: plain, its real value in the read-back boot, listed in `key_flag_names` |
| `KIROCREW_STRANDS_HEADER_1` … `KIROCREW_STRANDS_HEADER_<n>` | the resolved value of the `n`th name | a vault value: popped from the child env, listed in `KIROCREW_STRANDS_WITHHELD`, given a canary in the read-back boot, passed as `child_scrub_names` |

An entry with no headers writes none of these names. The gate refuses to start when the count of
`KIROCREW_STRANDS_HEADER_<i>` names differs from the list's length, or when a name fails the gate's
own copy of the name rule (the gate is sealed, so it is a copy; one test runs the same cases
against both, as for the URL check). It then passes the pairs as `default_headers`: in the per-call
client args of the two OpenAI wires (`_openai_client_args`) and on the `AsyncAnthropic` client the
Anthropic wire builds once. With no headers it passes no `default_headers` argument, as today.
Redirects stay off on all three wires, so a header never follows a 3xx to another host.

**Key-route proof.** `_strands_keys_route_issue` (`agent_sdk/tool_gate.py`) expects the gate's load
marker to list exactly the names it read from the key file, `child_scrub_names` plus
`key_flag_names`. No proof code changes: with the table above, those two lists already carry
`KIROCREW_STRANDS_HEADER_NAMES` and `KIROCREW_STRANDS_HEADER_1` … `_<n>` for the active entry's `n`
headers. A marker missing one, or listing one more, refuses the chat with the existing count-only
message.

**Never shown.** A header value never appears in logs, the gate's load marker (names only), the
settings card, the config view, a change card, a refusal or error text, a Test connection reply,
a fixture or the agent's shell (the withheld names plus the non-dumpable worker cover the shell).
The card shows each header name with "saved" and a write-only value field, as it does for the key.
Header names are not secrets and may appear in the card and in refusals. Test connection sends the
entry's headers on its one probe request and still returns only a status and a short reason.

**Agent-approval card.** None. An agent proposal for `agent.strands_providers` is already refused
with "set in Settings > Agent Harness > Strands > Your providers" (`change_card_catalog_plans.py`),
whatever it changes. A proposal that adds, removes or changes a header is refused the same way, so
no card ever carries a header name or value, and only a person adds a header.

**LTS.** The same as the rest of this feature: LTS cannot select Strands
([LTS stays off](#lts-stays-off)), so headers are off there with no new switch.

**Backward compatibility.** An entry without `headers`, every entry on disk today, launches exactly
as now: no new key-file names and no change to the proof. An older build reading a config with
`headers` drops the field when it coerces the entry, and launches without the headers. If that
build's card then saves the entry, the field is gone from disk; the vault secrets stay. An older
build's secrets-usage scan counts only `key`, so it shows the `STRANDS_P_<id>_HEADER_<n>` secrets as
unused; if the owner deletes one there, the newer build refuses the entry at spawn with a
missing-secret remedy that names the entry and the header.

Red-before tests for the code PR: each wire sends the header on two requests to a local stub; a 3xx
is not followed with it; the value is absent from the marker, the child env and the logs; a plain
value and each refused name are refused at save; the proof refuses a marker without the header
names.

### Presets

Presets are data in the dashboard (`website/src/pages/developer/strandsPresets.ts`, new): vendor,
wire, base URL, suggested models, per-preset flags and `last_verified` (date, Crew version, Strands
version). A row not re-verified across two Strands bumps shows "unverified". The wire follows what
#52004 uses for that vendor, when Strands has it; the base URLs come from #52004's catalog.

A preset ships only when its live check passes: one chat turn with two tool rounds approved through
Crew's gate, plus a turn that reads history back. The capture is committed under
`test/fixtures/acp_frames/strands/`. The candidate list:

| Vendor | Wire | Base URL |
|---|---|---|
| DeepSeek | Responses | `https://api.deepseek.com` |
| Moonshot / Kimi | Chat (or the 3-route winner) | `https://api.moonshot.cn/v1`, intl `https://api.moonshot.ai/v1` |
| Xiaomi MiMo | Chat | `https://api.xiaomimimo.com/v1` |
| Qwen / Bailian | Responses (3.5+), Chat otherwise | `https://dashscope.aliyuncs.com/compatible-mode/v1` |
| Zhipu GLM | Chat (or the 3-route winner) | `https://open.bigmodel.cn/api/paas/v4` |
| Volcengine Ark | Responses | `https://ark.cn-beijing.volces.com/api/v3` |
| Tencent Hunyuan | Responses (Hy3+), Chat otherwise | `https://tokenhub.tencentmaas.com/v1` |
| Baidu Qianfan | Responses | `https://qianfan.baidubce.com/v2` |
| MiniMax | Anthropic, Bearer auth | `https://api.minimax.io/anthropic`, CN `https://api.minimax.cn/anthropic` |
| StepFun | Chat | `https://api.stepfun.com/v1` |
| OpenAI, Anthropic | built-in | SDK default |
| Amazon Bedrock | `bedrock` / `bedrock-mantle` | none; key and region |
| Google Gemini | `google` | none |
| xAI | Responses | `https://api.x.ai/v1` |
| Groq | Responses | `https://api.groq.com/openai/v1` |
| Mistral, Cohere | Chat via their OpenAI-compatible endpoints | unverified |
| Custom / relay / local | owner picks one of the three wires | owner's |

The MiniMax URL drops #52004's trailing `/v1`: the Anthropic SDK appends `/v1/messages` itself, so
`…/anthropic/v1` would give `/v1/v1/messages`. A unit test joins every preset's base URL with its
SDK path and checks the result.

Test connection (PR2) is an owner-only gateway route. It runs the base URL check first, never follows
a redirect, sends one small tool-call request on the entry's own wire and model (a key-only probe
passes a model-id typo or a rejected field), and returns only a status and a short reason, never the
response body. A vendor-error map turns known replies into plain remedies.

### Version pinning

- PR1a moves the CLI and `strands-harness` from 0.6.0 to 0.7.0 alone, as
  [#43705](https://github.com/kirodotdev/KiroCrew/pull/43705) did for 0.6.0, so PR1's gate change is
  measured on the release users install. The code this design relies on is the same in both.
- `strands-agents` floats on `>=1.67.0,<2.0.0` for users, while CI's lock holds 1.67.0. PR1a pins it to
  the lock's version in a separate `STRANDS_AGENTS_REQUIREMENT` constant that joins the printed pip
  command. (Appending it to `STRANDS_PYTHON_REQUIREMENT` would break the harness-release check, which
  splits that string at its last `==`.)
- The release watcher (`.github/scripts/kas_node_watch.py`) gains PyPI rows for `strands-harness` and
  `strands-agents`.
- A venv on Python below 3.10 gets "delete it and recreate it with Python 3.10+" instead of the same
  pip command forever.
- The gate's class checks still refuse to start on a mismatch, so a later SDK that drops a swapped
  class fails closed.

### Keeping Strands current

No new mechanism. The repo side already exists; this design fills two gaps.

| Part | On `main` today | This design |
|---|---|---|
| Release watch | `.github/scripts/kas_node_watch.py` watches `@strands-agents/cli` against `STRANDS_VERIFIED_VERSION` | PR1a adds PyPI rows for `strands-harness` and `strands-agents`. `Pin.url` knows only npm and `github:` release lists today, so it gains a `pypi:<name>` kind |
| Upgrade PR | `strands` is in `AUTO`, so the weekly job in [harness-auto-update](../guides/harness-auto-update.md) opens a `chore/auto-update-strands` PR when the pin falls behind | reused as is; the PyPI rows make it see Python releases too |
| Smoke at pins and at latest | open [#52806](https://github.com/kirodotdev/KiroCrew/pull/52806) adds a weekly harness smoke that includes Strands | reused once it lands; nothing here depends on it |
| A user's install after a pin bump | not upgraded. An old CLI is refused with the `npm i -g` command (`_strands_version_issue`); a venv without the pinned harness gets the pip command (`strands_python_env_issue`). The user runs both by hand | PR4's one-click Python env re-runs the pip install for the new pin. `npm i -g` stays a printed command |

The gate's class checks are the backstop: a release that drops a swapped class makes the gate refuse
to start rather than run unguarded.

### LTS stays off

No new switch. The LTS `agent_backend` baseline allows only `kas`
(`platform/governance_parts/baseline.py`, D6), and `harness_use` names only `kas`, `kiro`, `claude`
(`platform/enterprise_policy_translate.py` `_HARNESSES`, D13). PR2 adds `STRANDS` to the existing
registrations in `test/test_lts_harness_floor.py` and asserts it stays refused.

### Own Bedrock

A Bedrock API key plus a region works today on `bedrock` and `bedrock-mantle`, and becomes a list
entry in PR2. Profiles, SSO and roles come later through `aws_vend`, which already hands every local
spawn a `credential_process` config for a confirmed identity. That is an amendment to
[rfc-host-credential-vending](rfc-host-credential-vending.md) plus a small code PR (PR5). Crew does
not mint STS credentials into the key file.

### Known costs

- Install: Node 22.12+ and npm for the CLI, a Python 3.10+ venv with `strands-harness`. #52004 needed
  none. PR2 prints mirror variants of both commands; PR4 adds a one-click Python env.
- Each chat holds its own Node CLI and Python worker; there is no runtime sharing, and a provider
  switch relaunches. Not measured. Revisit if users run many parallel chats.
- Chat-wire presets lose reasoning replay unless the 3-route check finds a better route.
- Strands' own tool set (`shell`, `read`, `write`, `edit`, `web_fetch`) instead of #52004's.
- Each Strands bump re-verifies the gate.

Upstream asks (nothing waits on them): no Claude-only fields for non-Claude ids on `anthropic`; an
`openai` Chat option in the harness; reasoning replay on Chat Completions in `strands-agents`;
`session/close` and per-session model in the CLI.

### Supersession of #52004

What carries over: own key per provider, own base URL, the preset list as data, several providers
with a per-chat picker, Test connection, Custom/relay/local servers, MCP servers, every tool call
asking Crew, Bedrock with a key.

Accepted scope loss for v1:

| Feature | Why |
|---|---|
| Balance queries (`account_queries.py`) | no seam in a Strands entry |
| Per-model wire override (Qwen, Hunyuan) | one entry has one wire; a user adds a second entry. Reopen if those users ask |
| Routing rules and the Cardinal router | do not fit one-wire entries |
| BYO-only tools (`code_query`, `code_symbols`, background shells, …) | Strands' tool set instead |
| Token / coding-plan presets | decision 2; Custom still takes a plan URL |
| Native Cohere and Mistral wires | no prefix; Chat via their OpenAI-compatible endpoints, or wait |
| Spend backstop, usage records, keychain store | dropped; the vault replaces the keychain |

#52004 closes when PR2 ships on `oss`, so its users have a working path first. Commits that reuse its
preset data carry `Co-authored-by: ZXCharlotte486 <265200029+ZXCharlotte486@users.noreply.github.com>`.

## Migration plan

```
PR0 RFC ─► PR1a 0.7.0 ─► PR1 engine ─► PR2 list + card ─► PR3 migration + docs
                                             ├─► PR2b weekly canary
                                             ├─► PR4 later items
                                             └─► PR5 Bedrock via aws_vend
```

| PR | Content | Depends on |
|---|---|---|
| PR0 | This RFC and its index row | — |
| PR1a | CLI and harness 0.7.0; `strands-agents` pinned; PyPI watch rows; Python-version message; fixtures recaptured | none in code |
| PR1 | Engine side, driven by `agent.strands_env` so it is testable before the UI: the new env names and plain-text URLs, the URL check, the host-env pops, the three gate swaps with no redirects, per-preset flags, per-wire effort, key-route proof names, new gate SHA. Live checks for the first batch, including the 3-route check for Kimi and Zhipu | PR0 merged, PR1a merged |
| PR2 | `agent.strands_providers` (dataclass, loader, schema, keyed patch), entry resolution in `strands_configured_model`, one entry per key file, picker lists every `<entry>/<model>`, change-card class, plaintext and secrets-usage scans, the settings card with presets that passed PR1, Test connection, mirror install text, LTS test rows | PR1 merged |
| PR2b | Weekly canary: `schedule` + `workflow_dispatch` on `main` only, never on pull requests; four owner-held secrets (DeepSeek, Kimi, MiniMax, Qwen; all three wires); redacted output | PR2 merged, secrets stored |
| PR3 | #52004 migration: doctor row and notice when the `kiro-byo` App is found (it names the new install steps), refuse that App's integrate action, user guide, CHANGELOG. Then #52004 closes | PR2 merged |
| PR4 | Model discovery, one-click Python env (optional index URL), secret headers for relays ([Secret headers](#secret-headers)) | PR2 merged |
| PR5 | Bedrock profiles/SSO/roles via `aws_vend` (RFC amendment first) | PR2 merged |

Each code PR states its red-before tests. The key ones: an inherited `ANTHROPIC_BASE_URL` does not
reach the worker; a 3xx is not followed on any wire, over two requests per wire; `anthropic` with a
base URL and a non-Claude id sends no adaptive thinking.

## Backward compatibility

- No existing config moves. The built-in Strands settings keep their meaning, and `[]` is the
  default for the list.
- `secret://` base URLs keep loading.
- An entry without `headers` launches as before ([Secret headers](#secret-headers)).
- Behaviour change on `main` (PR1): a host `ANTHROPIC_BASE_URL`, `ANTHROPIC_AUTH_TOKEN` or
  `OPENAI_BASE_URL` no longer reaches the Strands child. An owner who relied on that maps the URL in
  `agent.strands_env` instead.
- Behaviour change (PR1): `LITELLM_BASE_URL` and `OLLAMA_HOST` are now URL-checked. A public `http`
  URL, a LAN hostname over `http`, userinfo or a fragment is refused at spawn with a remedy.
- `agent.acp_backend: "kiro-byo"` is an id this build does not register, so it already degrades to
  the governance floor backend with a logged reason (`agent_sdk/backends.py`).

## Security considerations

- **Trust boundary.** Vault keys now go to hosts the owner chose. Guarded by: the URL check at save,
  spawn and in the gate; no redirects on all three wires; the change-card host before/after;
  owner-only writes; one entry per key file.
- **Agent-proposed changes.** `agent.strands_providers` is code-exec class, the same as
  `agent.strands_env`.
- **Key exposure.** Unchanged mechanism: the key file, non-dumpable gate, withheld names and the
  load-marker proof. No key in argv, env, config, fixtures, logs or Test connection replies.
- **Secret headers.** Values are vault references only, travel in the key file under
  `KIROCREW_STRANDS_HEADER_<n>` names the key-route proof expects, and are never shown or logged.
  Names that carry auth or that the SDK owns are refused ([Secret headers](#secret-headers)).
- **Test connection** is a new network route. Owner-only, the same URL rules as the gate, no body
  echoed. Loopback is allowed because local servers are a feature.
- **LAN `http`.** Only for `OLLAMA_HOST` and `LITELLM_BASE_URL`, only to private IP literals.
- **Canary secrets** (PR2b) run only on `main` schedules and manual dispatch, never on fork pull
  requests, with `persist-credentials: false` and redacted output.
- **LTS** cannot select Strands.

## Alternatives considered

| Alternative | Why not |
|---|---|
| Merge #52004 as is (`packages/kiro-byo`) | A second engine of 877 files, outside harness parity, that the maintainers cannot test against vendor keys |
| Own engine (route B), Python or Rust | 40–55k engine lines plus 4–6k Crew lines. Kept as a later option, revisited when either trigger fires: repeated reports from users who cannot install Node/Python even with the mirror text, or Chat-vendor quality complaints the per-preset thinking fields do not fix |
| KAS / BYOG | KAS has no user-provider entry point, is a closed engine owned by another team, and is LTS's only harness, so a user provider would land inside LTS |
| The Strands Rust harness | A developer-preview library with no ACP server; the Python gate cannot load into it, so using it means writing our own engine. Watch item only |
| New CLI prefixes per vendor | The CLI and the harness both refuse any prefix outside their closed tables |
| One active provider (base URL fields on today's card) | Smaller, but loses several providers and per-chat switching, #52004's main value |
| Base URLs as secret references | The owner must see the URL to check it; the change card covers the agent route |
| Fall back to Chat when a vendor rejects Responses fields | Throws away reasoning replay, the reason those vendors are on Responses; drop the fields instead |
| Crew mints STS credentials into the key file for Bedrock | A second vending path, scrubbed names in a child, one-hour expiry; `aws_vend` already exists |
| Loopback-only `http` for every URL name | Breaks LAN Ollama and LiteLLM setups that work today |

## Open questions

None for the owner. Implementation-level unknowns, each settled in the PR named:

- The chat picker seam beyond `settings_default_model` for listing many launch models (PR2).
- The OpenAI SDK's client `close()` path under the per-call client (PR1 test with two requests).
- Each vendor's real field acceptance (PR1 live checks).
- The doctor and notice seams for the migration (PR3).
