---
title: Kiro Crew copies the kiro-cli sign-in into its own sign-in, once per install
status: proposed
author: buluoray, with kirocrew-worker
created: 2026-12-25
last-audited: 2026-12-25
audited-at: 5d8dd8d1e7
doc-pr: null              # filled when the doc PR opens
implementation-prs: []
tracking-issues: [59304]
supersedes: []
superseded-by: []
---

# RFC: Kiro Crew copies the kiro-cli sign-in into its own sign-in, once per install

## Summary

Since 0.17, a user who only ever signed in to kiro-cli must sign in to Kiro Crew
before any Kiro Agent chat starts. That sign-in needs a browser that can open
the sign-in page. A user who reaches the dashboard only from a phone may have no
such browser, and is then locked out until they reach a laptop (#59304).

This RFC has Kiro Crew copy the AWS sign-in kiro-cli keeps on this computer into
its own sign-in by itself, once per install, at gateway start, and only while
Kiro Crew's sign-in store has never held a sign-in. No button and no browser. An
upgrade to this release is a restart, so the blocked user is signed in by the
upgrade itself. The machine owner then sees a one-time banner, "Signed in with
your Kiro CLI account (company.awsapps.com)." with **Switch account**. From then
on Kiro Crew renews that sign-in on its own, as after `kirocrew kas login`.

## What it reverses

Two lines that record the same choice:

- `docs/decisions/2026-12-17-kiro-crew-runs-only-its-own-kas-engine-and-drops-kiro-cli.md`,
  line 17: "a user who only signed in to kiro-cli signs in to Kiro Crew once".
- `docs/request-for-change/rfc-kiro-crew-drops-kiro-cli.md`, line 219:
  "**kiro-cli sign-in.** It is not copied, as today."

This RFC changes only "not copied" into "copied once, into a store that never
held a sign-in". Everything else stays: one sign-in store, no kiro-cli process, no
fallback to kiro-cli at spawn time, and a lapsed or signed-out Kiro Crew sign-in
is never refilled from kiro-cli's.

## Motivation

### Why the reporter is blocked

The reporter runs Kiro Crew on a remote Linux host and uses it only from an
Android phone, through a managed work browser. kiro-cli is signed in on the host.

| When (UTC) | What |
|---|---|
| 2026-12-20 01:25 | #55007 merged: KAS runs only Kiro Crew's own engine |
| 2026-12-24 22:01 | v0.17.0 released |
| 2026-12-25 14:42 | the report: the chat is blocked by "Sign in to Kiro Crew once" (now "Sign in to Kiro Crew to chat") |

Before #55007, a spawn with an empty Kiro Crew vault ran on kiro-cli's sign-in.
Now it never does:

1. `acp/kas_route.py` `_crew_holds_usable_sign_in()` is true only when the
   resolver picks `Source.VAULT`; a live kiro-cli sign-in resolves as
   `Source.KIRO_CLI` (`lts_sign_in._select`) and counts as none.
2. `bundle_route_lacks_sign_in()` is then true, so
   `dashboard/handlers/kas_bundle._chat_needs_sign_in()` answers
   `chat_needs_sign_in: true` and the strip shows.
3. `acp/kas_host_auth.answer_get_access_token()` serves the engine only from the
   vault, so the chat cannot start.

The strip's sign-in is a device code. Its link must open the company's sign-in
page (`https://<company>.awsapps.com/start/#/device`). The reporter's work browser
refuses that page, and the phone's other browsers hand the link back to it. The
dialog already shows the plain link, the code and copy buttons
(`components/KasLoginGate.tsx`), but with no second device that does not help.
Today the only ways in are a laptop browser or a terminal on the host. A phone
alone has none.

### Numbers

Measured from code and release data, without a sign-in:

| What | Value |
|---|---|
| v0.17.0 release to the report | 16 h 41 min |
| kiro-cli store rows the copy reads | 3 (token, client registration, profile) |
| kiro-cli store reads per dashboard poll | 0 |
| kiro-cli store reads per gateway start, store never written | at most 1 (audited) |
| kiro-cli store reads per gateway start, any later start | 0 |
| network calls the copy makes | 0 |

## Goals

- A phone-only owner with a renewable kiro-cli sign-in can chat after the upgrade
  with no step at all.
- No sign-in Kiro Crew holds, or held, is ever replaced, refilled or quietly
  swapped. A sign-out is never undone.
- kiro-cli's files are only read, and no secret leaves the gateway.

## Non-goals

- A copy from a dashboard request, a timer or a watch on kiro-cli's store.
- A second copy, ever, on the same install.
- Social (Google, GitHub) and external-IdP sign-ins in kiro-cli. Only an AWS
  sign-in (IAM Identity Center or AWS Builder ID) is read.
- The managed browser's refusal of the sign-in page. That is the browser's policy.
- An LTS build. It never asks for kiro-cli
  (`2026-12-17-an-lts-build-never-asks-for-kiro-cli.md`).
- Any re-copy when a copied sign-in stops renewing (see Risk).

## Design

### What is read

kiro-cli keeps its sign-in in its SQLite store (`identity_stores.selected_store`),
table `auth_kv`, under keys that start with `kirocli` (kiro-cli) or
`codewhisperer` (Amazon Q CLI):

| Row | Fields used |
|---|---|
| `<prefix>:odic:token` | `access_token`, `expires_at`, `refresh_token`, `region`, `start_url`, `oauth_flow` |
| `<prefix>:odic:device-registration` | `client_id`, `client_secret`, `client_secret_expires_at`, `region`, `oauth_flow`, `scopes` |
| `state` `api.codewhisperer.profile` | `arn` (company sign-in only) |

The row names and fields come from Amazon Q CLI's open source
(`crates/chat-cli/src/auth/builder_id.rs`, `DeviceRegistration` and
`BuilderIdToken`, at `51d024565e`), which kiro-cli forks under the `kirocli`
prefix. The `kirocli:odic:device-registration` name matches the store shape the
repository's tests already model (`test/external_logout_detection_helpers.py`).
It is not confirmed against a kiro-cli binary.

### What triggers the copy

`dashboard/server_runtime/maintenance._kick_kiro_cli_carry_over` runs once per
gateway start, after the listener is serving, off the event loop, beside the MCP
sign-in copy. It calls `auth/kiro_cli_adopt.copy_at_gateway_start`. Nothing else
calls it: no request, no timer, no file watch.

It copies only when all of these hold:

- **The store never held a sign-in.** `kas/.vault/secrets.enc` has never existed
  (`TokenStore.never_written`, an `lstat` that finds nothing), and neither
  generation marker (`kas/signed-in`, `kas/signed-out`) has been written. A
  sign-out empties the entry map but leaves the file, so this holds even for a
  sign-out made on a release older than both markers.
- **The data home is the default one** (`beacon.is_default_home`). A test
  gateway, a worktree preview or a pod runs on a non-default `KIROCREW_HOME`
  and never takes the owner's account. `--approval yolo` is not excluded: it is a
  normal mode and adds no power over the sign-in.
- **A new chat would fail without it** (`agent_sdk.kas_bundle.chat_needs_sign_in`):
  KAS is the main harness, its next spawn takes the bundle route with no usable
  Kiro Crew sign-in, and no `KIRO_API_KEY` signs in.
- **The edition can answer.** `platform.context.current_context()` does not
  raise: standalone, or an edition profile whose context is installed.
- **The host's engine takes the vault**: not an LTS build, not KAS machine mode,
  not a workload identity, not a pod that borrows its host's sign-in.
- **kiro-cli's sign-in can renew**: a refresh token, a client registration of the
  token's own OAuth flow whose secret is in date, and for a company sign-in a
  profile ARN; its region is an AWS region name; its canonical start URL is not
  one an edition manages, nor any company portal while the edition cannot say;
  kiro-cli's store is not relocated.

Then, under the vault's sign-out lock (the lock every sign-in save and sign-out
holds, in every process), it checks the store again, bumps the sign-in
generation, saves the token in the `identity_center` (or `builder_id`) slot with
the client registration, region, profile ARN and start URL, and creates the
banner marker `kas/kiro-cli-sign-in-copied` with `O_EXCL`. A sign-in or sign-out
that lands meanwhile wins, and nothing is copied.

No route reaches it and no operator setting turns it off. No governance scope
gates a sign-in today (`kirocrew kas login` has none either), and the route
labels in `dashboard/route_access.py` decide nothing about who may call a route.

### Why once

The copy reads the owner's other tool. Doing that more than once would let a
sign-out in Kiro Crew be undone by a gateway restart, or let kiro-cli's later
account switch move Kiro Crew's account without a word. So the store's own
history is the gate: once `secrets.enc` exists, or a generation marker does, it
never copies again. A start that copies nothing (kiro-cli not signed in yet, a
sign-in that cannot renew, a condition above that does not hold) writes nothing
and uses nothing up, so the next start tries again.

### What the user sees

| Before | After |
|---|---|
| "Sign in to Kiro Crew once" and **Sign in** on every chat | after the upgrade, nothing to do: chats start |
| | a one-time banner: "Signed in with your Kiro CLI account (company.awsapps.com)." |
| the strip shows on a chat that runs on another harness | it shows only on a KAS chat |

The banner names a company sign-in by the host of its start URL, or "AWS Builder
ID". It is the machine owner's only (`GET /api/kas-bundle`
`kiro_cli_sign_in_copied`, `kiro_cli_sign_in_copied_company`), shows only while
the stored sign-in is still the copied one (the sign-in generation the marker
recorded), and never comes back once closed
(`POST /api/kas-bundle/kiro-cli-copied/dismiss`, owner only, never relayed). Its
**Switch account** opens the same dialog Settings > Kiro's Switch account opens
(`KiroSignInDialog reauth`). No token, email or profile ARN is shown.

The strip's title becomes "Sign in to Kiro Crew to chat", and the onboarding line
"Install Kiro CLI, sign in once, ..." becomes "Install Kiro CLI and sign in to
it. Kiro Crew takes it from here.". The strip reads the chat's own harness (the
slot's selection capabilities), not only the main one.

## Security considerations

- **Same actor, same power.** The machine owner can already run
  `kirocrew kas login` or `kiro-cli login` on the host. The copy moves a
  credential the owner's own CLI holds into the owner's own vault, on the owner's
  own default data home, once.
- **No quiet switch.** It never writes into a store that held anything, so the
  2026-10-30 rule ("a lapsed vault entry is not signed in rather than a reason to
  read kiro-cli") holds, and a sign-out is never undone.
- **Read only, audited, no values out.** As for the existing readers of the same
  store (`lts_sign_in.kiro_cli_store`, `mcp_grant_import`).
- **No request reaches it.** A teammate, a relayed pane or an app token has no
  route to trigger it. The banner's close route is the machine owner's and the
  pane relay denies it.

## Stated limits

- **A `kirocrew kas login` in the same seconds.** At gateway start no dashboard
  sign-in can be pending. A `kirocrew kas login` in a shell whose approval lands
  in the seconds the copy runs keeps both accounts, and the store's ranking picks
  one. Its owner can sign out and in again.
- **The kiro-cli row name.** `kirocli:odic:device-registration` is inferred from
  the Amazon Q CLI source and the test fixtures, not read from kiro-cli. A
  kiro-cli that names it otherwise is simply not copied, and **Sign in** stays.

## Risk: a renewal by Kiro Crew may sign kiro-cli out

After the copy, kiro-cli and Kiro Crew hold the same refresh token. If SSO-OIDC
invalidates a refresh token once it is used, the first side to refresh signs the
other out. Amazon Q CLI saves the refresh token the response carries
(`builder_id.rs` line 503) and deletes its own token on a refused refresh (line
457), so kiro-cli would then ask to sign in again. Kiro Crew keeps the old token
when the response carries none (`auth/refresh.py` `_refresh_sso_oidc`) and records
a refused one as a lapsed sign-in, which is never refilled.

Whether SSO-OIDC rotates is **unverified**: it is not documented and was not
measured. This PR adds no re-copy logic for it. **It is the merge gate**: before
merge, a real machine must show that kiro-cli is still signed in after Kiro Crew
renews the copied sign-in (Verification still owed, step 4). If it is not, the
design goes back for a decision.

## Verification still owed

On a fresh real machine with a signed-in kiro-cli, the default data home and an
empty Kiro Crew vault (the PR body pins the commits):

1. On `main`: the strip shows **Sign in**; a chat fails "not signed in".
2. Install the PR head and restart the gateway: the banner names the account; a
   chat answers; `kirocrew doctor` names the Kiro Crew sign-in.
3. Restart again: nothing is copied (the store was written).
4. After the access token's expiry (about an hour), or a forced refresh: a chat
   still answers (Kiro Crew renewed it), and a real `kiro-cli` prompt still runs
   without a new sign-in. This answers the Risk above.
5. `kirocrew kas logout`, restart: Kiro Crew stays signed out.
