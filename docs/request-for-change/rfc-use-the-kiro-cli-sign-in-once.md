---
title: A button copies the kiro-cli sign-in into Kiro Crew's own sign-in, once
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

# RFC: A button copies the kiro-cli sign-in into Kiro Crew's own sign-in, once

## Summary

Since 0.17, a user who only ever signed in to kiro-cli must sign in to Kiro Crew
once before any Kiro Agent chat starts. That sign-in needs a browser that can open
the sign-in page. A user who reaches the dashboard only from a phone may have no
such browser, and is then locked out until they reach a laptop (#59304).

This RFC adds one button, **Use my Kiro CLI sign-in**, beside **Sign in** on the
chat's "Sign in to Kiro Crew once" strip. The machine owner presses it, and Kiro
Crew copies the AWS sign-in kiro-cli keeps on this computer into its own sign-in.
No browser is needed. From then on Kiro Crew renews that sign-in on its own, as
after `kirocrew kas login`.

## What it reverses

Two lines that record the same choice:

- `docs/decisions/2026-12-17-kiro-crew-runs-only-its-own-kas-engine-and-drops-kiro-cli.md`,
  line 17: "a user who only signed in to kiro-cli signs in to Kiro Crew once".
- `docs/request-for-change/rfc-kiro-crew-drops-kiro-cli.md`, line 219:
  "**kiro-cli sign-in.** It is not copied, as today."

This RFC changes only "not copied" into "copied when the owner presses a button".
Everything else stays: one sign-in store, no kiro-cli process, no fallback to
kiro-cli at spawn time, and a lapsed Kiro Crew sign-in is never swapped for
kiro-cli's.

## Motivation

### Why the reporter is blocked

The reporter runs Kiro Crew on a remote Linux host and uses it only from an
Android phone, through a managed work browser. kiro-cli is signed in on the host.

| When (UTC) | What |
|---|---|
| 2026-12-20 01:25 | #55007 merged: KAS runs only Kiro Crew's own engine |
| 2026-12-24 22:01 | v0.17.0 released |
| 2026-12-25 14:42 | the report: the chat is blocked by "Sign in to Kiro Crew once" |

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
| kiro-cli store reads added per dashboard poll while signed in | 0 |
| ... while the strip shows, for the machine owner | 1 (audited) |
| network calls the copy makes | 0 |

## Goals

- A phone-only owner with a renewable kiro-cli sign-in can start a chat again
  with one press.
- No sign-in Kiro Crew holds is ever replaced or quietly swapped.
- kiro-cli's files are only read, and no secret leaves the gateway.

## Non-goals

- A copy at gateway start, or any copy the owner did not press for.
- Social (Google, GitHub) and external-IdP sign-ins in kiro-cli. Only an AWS
  sign-in (IAM Identity Center or AWS Builder ID) is read.
- The managed browser's refusal of the sign-in page. That is the browser's policy.
- An LTS build. It never asks for kiro-cli
  (`2026-12-17-an-lts-build-never-asks-for-kiro-cli.md`).
- Settings > Kiro account. The button is on the chat strip only, where the
  blocked user is.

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

### When it is offered

All of these must hold:

- the caller is the machine owner (`is_host_owner_dashboard_request`);
- `chat_needs_sign_in` is true, so the next chat would fail;
- the vault holds no entry in any slot, a lapsed one included;
- new chats do not sign in with the API key;
- not an LTS build, not KAS machine mode, not a workload identity, not a pod that
  borrows its host's sign-in;
- kiro-cli's sign-in can renew: a refresh token, a client registration of the
  token's own OAuth flow (kiro-cli refreshes only with such a pair) whose secret is
  in date, and for a company sign-in a profile ARN;
- its region is an AWS region name, since it names the host the refresh goes to;
- its start URL, in the canonical form every sign-in stores, is not one an
  edition manages with a pinned profile;
- kiro-cli's store is not relocated, so the fixed path is its live store.

`GET /api/kas-bundle` answers `kiro_cli_sign_in_offered`, the label the strip
shows (`kiro_cli_sign_in_company`) and an opaque key for exactly that sign-in
(`kiro_cli_sign_in_offer`, an HMAC under a secret of the gateway process). It reads kiro-cli's
store only while the first two hold, so a signed-in Crew's poll never reads it.

### What the press does

`POST /api/kas-login/kiro-cli` (machine owner only, SEL-audited) runs
`auth/kiro_cli_adopt.adopt`:

1. Read the three rows again, in one read transaction. Each read is an
   audit-only SEL read event (`kiro_cli_adopt.kiro_cli_store`); a read whose
   `success` event cannot be recorded is dropped. The press sends the key of the
   sign-in the strip offered (`{offer}`); if kiro-cli now keeps another one,
   another profile or account on the same portal included, answer
   `offer_changed` and copy nothing. If new chats now sign in with the API key,
   answer `already_signed_in`.
2. Under the vault's sign-out lock, the lock every sign-in save and sign-out
   holds: if a sign-out landed since step 1, answer `signed_out`. If the vault is
   still empty, bump the sign-in generation and save the
   token in the `identity_center` (or `builder_id`) slot, with the client
   registration, region, profile ARN and start URL. Otherwise answer
   `already_signed_in`.
3. Answer `{status: "authorized"}` or a code. No value is logged or answered.

No refresh runs on the press. The engine's first token request refreshes it if
it is due, through the same refresher as any other vault entry.

### What the user sees

| Before | After |
|---|---|
| "Sign in to Kiro Crew once" and **Sign in** | the same, plus **Use my Kiro CLI sign-in** and one line under it |
| **Sign in** opens a link the phone's browser refuses | the press signs the Crew in; the strip goes |

The line under the button names which sign-in is copied. For a company sign-in:
"Uses your company sign-in, company.awsapps.com, from Kiro CLI (Kiro's
command-line tool) on this computer.", with the host of the start URL. For an
AWS Builder ID: "Uses your AWS Builder ID from Kiro CLI (Kiro's command-line
tool) on this computer." `GET /api/kas-bundle` carries that host as
`kiro_cli_sign_in_company` (empty for a Builder ID), owner-only like the offer;
no token, email or profile ARN is shown. A refusal shows "Couldn't use the Kiro CLI
sign-in. Use Sign in instead."

The line does not warn about the risk in Open question 1. Kiro CLI may need a
new sign-in after the copy. That is not known yet, and it stops no Kiro Crew
chat, because Kiro Crew no longer runs kiro-cli. The rotation check under
Verification still owed decides this. If it shows kiro-cli signed out, the line
gets a second sentence that says so: "Kiro CLI then needs a new sign-in."

## Security considerations

- **Same actor, same power.** The machine owner can already run
  `kirocrew kas login` or `kiro-cli login` on the host. The button adds no
  account and no reach: it moves a credential the owner's own CLI holds into the
  owner's own vault, on the owner's press.
- **No quiet switch.** It never writes beside an existing entry, so the
  2026-10-30 rule ("a lapsed vault entry is not signed in rather than a reason to
  read kiro-cli") holds.
- **Read only, audited, no values out.** As for the existing readers of the same
  store (`lts_sign_in.kiro_cli_store`, `mcp_grant_import`).
- **A teammate cannot press it.** `_require_machine_owner` refuses a Shared Crew
  teammate with an audited 403, and the flag is false for them.

## Open questions

1. **Refresh-token rotation.** After the copy, kiro-cli and Kiro Crew hold the
   same refresh token. If SSO-OIDC invalidates a refresh token once it is used,
   the first side to refresh signs the other out. Amazon Q CLI saves the
   refresh token the response carries (`builder_id.rs` line 503) and deletes its
   own token on a refused refresh (line 457), so kiro-cli would then ask to sign
   in again. Kiro Crew keeps the old token when the response carries none
   (`auth/refresh.py` `_refresh_sso_oidc`) and records a refused one as a lapsed
   sign-in. Whether SSO-OIDC rotates is **unknown**: it is not documented and was
   not measured. The button's line leaves this out until it is known (see What the
   user sees). Since Kiro Crew no longer runs kiro-cli, a kiro-cli sign-out does
   not stop any Kiro Crew chat.
2. **The kiro-cli row name.** `kirocli:odic:device-registration` is inferred
   from the Amazon Q CLI source and the test fixtures, not read from kiro-cli. A
   kiro-cli that names it otherwise is simply not offered the button, and
   **Sign in** stays.

## Verification still owed

On a real machine with a signed-in kiro-cli and an empty Kiro Crew vault (the
PR body pins the commits):

1. On `main`: the strip shows only **Sign in**; a chat fails "not signed in".
2. On the PR head: the strip shows **Use my Kiro CLI sign-in**; one press, then a
   chat answers; `kirocrew doctor` names the Kiro Crew sign-in.
3. After the access token's expiry (about an hour): a chat still answers (Kiro
   Crew renewed it), and `kiro-cli whoami` shows whether kiro-cli is still signed
   in, which answers Open question 1.
