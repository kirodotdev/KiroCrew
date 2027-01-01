# WeChat (Weixin) integration

Connect Kiro Crew to **personal WeChat** (微信) through Tencent's **iLink bot API**.
Sign-in is a QR scan from the dashboard; messages arrive over HTTP long-poll, so
no public endpoint, webhook, or tunnel is required.

> **This is not WeCom.** For enterprise WeChat (企业微信) use the
> [WeCom channel](./wecom-integration.md) instead — it uses an official
> WebSocket bot gateway. This page covers *personal* WeChat via iLink.

## Risks — read before enabling

- **Unofficial surface.** The iLink bot API is not a published Tencent developer
  product. Behaviour can change without notice, and using a personal account as
  a bot may violate WeChat's terms of service. Accounts can be limited or banned.
  Prefer WeCom for anything business-critical.
- **DM only.** QR login binds an *iLink bot identity* (e.g. `a5ace6fd482e@im.bot`),
  which generally does **not** receive ordinary WeChat group events. Group chat is
  therefore unsupported — there is no policy you can set to enable it.
- **One poller per credential.** Only a single gateway may long-poll a given bot
  credential at a time.

## Setup

1. Open **Settings → Messaging Channels → WeChat**.
2. Click **Connect via QR**.
3. Scan the code with the WeChat mobile app and confirm on your phone.
4. Restart the gateway. The status pill turns **Connected**.

The bot credential is written server-side (into the credential store, never
returned to the browser); only the non-secret account id and connection status
are exposed to the dashboard.

## Access control

`Who can message the agent` maps to `weixin.dm_policy`:

| Value | Behaviour |
|---|---|
| `allowlist` | Only user IDs in `weixin.allowed_user_ids` (**default**) |
| `open` | Anyone who messages the agent. A sender not in `allowed_user_ids` can chat but gets no tools; add your own id to keep yours. Only the default `kas` backend can run such a turn; on any other `agent.acp_backend` that sender is answered "This account cannot answer you on its current setup. Ask its owner." |
| `disabled` | All messages ignored |

The default is **`allowlist` with an empty list, which authorizes nobody** — a
freshly connected bot ignores every DM until you add an id. This matches the
other channels (Telegram/Discord are fail-closed the same way). An unrecognized
value also denies.

An allowed user ID is the id iLink reports for the sender, `wxid_…` or
`<opaque>@im.wechat`. It is **not** the WeChat handle (微信号) shown in a profile,
a nickname or a phone number: none of those ever matches a sender, so the panel
refuses to add one (`invalid WeChat user id: …`). An entry of that kind that is
already in the list, saved before this check existed, is left alone: it still
matches nobody, and the panel can remove it. To collect a user ID, have
the person DM the bot once and read the id from the security event log (`~/.kiro/crew/security_events.jsonl`): the
refused DM is recorded as a denied `weixin_transport.authorize` event whose
`caller` is their user id. The gateway log does not show it, because it logs a
sender only after the message is admitted.

Dashboard delivery uses `target_id` values `user:<user-id>`. Destinations include allowed user IDs and users seen by the gateway, while actual proactive delivery is rechecked against the current `dm_policy`.

## Commands

| Command | Effect |
|---|---|
| `/new`, `新对话`, `清空` | Start a fresh session |
| `/compact` | Compact the session context in place |
| `/stop`, `/cancel`, `停止` | Stop the reply that is currently generating |
| `/dashboard` | Get a dashboard login link to open within 5 minutes; the session it opens lasts 1 hour. Only senders in `allowed_user_ids` get one. The link opens your own dashboard session, chat included, only when your ID is `owner_user_id`; anyone else's link opens a session under their own ID |
| `/help`, `帮助` | List the commands |

Context length is managed automatically: at `weixin.soft_threshold_pct` (80%) the
bot suggests `/compact` or `/new`; at `weixin.hard_threshold_pct` (95%) it
compacts on its own.

## Limits

- **One reply per turn.** iLink cannot edit a sent message, so the answer is
  buffered and delivered when the turn completes rather than streamed. The native
  "typing…" indicator runs for the duration.
- **Markdown is preserved** — iLink clients render it. Replies longer than 4000
  characters split at paragraph/code-fence boundaries.
- **Pictures in a reply arrive as pictures.** A reply that embeds a local image
  (`![chart](/abs/path.png)`) from the session's folder or its scratch folder
  sends the text first, then each image (up to 10 per reply, 10 MB each and 64 MB
  in total) as its own WeChat picture. A picture that cannot be sent is listed by
  path instead. An incognito or temporary conversation keeps printing the path
  and is not saved to the dashboard's chat history.
- **`file_send` delivers into the chat.** An image up to 10 MB arrives as a
  picture and any other file as a WeChat file under its name; a description
  follows as a text message.
- **Dashboard turns reach the chat too.** As on the other channels, a turn taken
  from the dashboard on a WeChat conversation's session is sent to that chat:
  the message typed in the dashboard and the reply. The session's **Pause
  replies** row in the dashboard stops it.
- **Tool calls and reasoning are not echoed** to the chat (they would each become
  a separate bubble).
- **No approval buttons.** iLink has no interactive controls, so the channel runs
  the approval ladder without a decider: `interactive` mode is deny-by-default,
  while `auto` / `trust` behave normally.
- **Not an owner-DM target.** The peer list is learned from inbound traffic, so
  "the owner" cannot be resolved to a known person here. Rather than risk
  delivering to whoever last messaged the bot, this channel is excluded from
  owner-DM routing: a `send_message` aimed at it will not arrive. The
  conversation route (`channel_type`) from a WeChat conversation's own session
  does reach that chat.

## Settings reference

Set under `weixin` in `config.json` (or via the Settings panel):

| Key | Default | Description |
|---|---|---|
| `enabled` | `false` | Enable the channel |
| `account_id` | `""` | iLink bot account id (from QR login) |
| `base_url` | `https://ilinkai.weixin.qq.com` | iLink API base URL |
| `dm_policy` | `allowlist` | `allowlist` / `open` / `disabled` (default denies until an id is added) |
| `allowed_user_ids` | `[]` | Permitted user IDs when `allowlist` |
| `owner_user_id` | `""` | Your own user ID; your `/dashboard` link then opens your own dashboard session. Must also be in `allowed_user_ids` |
| `soft_threshold_pct` | `80` | Suggest compaction past this usage |
| `hard_threshold_pct` | `95` | Force compaction past this usage |
| `session_folder` | `""` | Folder that Weixin sessions are filed under |

The credential is read from the `WEIXIN_TOKEN` credential (env / `.env` /
credential store) and overrides `weixin.token`.

## Troubleshooting

| Symptom | Fix |
|---|---|
| Status stuck on "Signed in — restart to connect" | Restart the gateway; credentials are read once at boot |
| `errcode -14` in the log | Session expired — re-run the QR sign-in |
| `errcode -2` | On the poller it is the iLink rate limit, and the poller backs off automatically. On a send it is a rate limit, the per-inbound send allowance used up (errmsg `prepare failed`), or a stale context token, which ages out about a day after the user last messaged the bot. A send that carried the token is retried once without it, and the log line shows iLink's `errmsg`. If it still fails, have the user send the bot one message in WeChat |
| Bot ignores DMs | Check `dm_policy` — under `allowlist` the sender must be listed by their iLink id (see [Access control](#access-control)), not their WeChat handle |
| Group messages ignored | Expected: iLink bot identities do not receive group events |
| An image, voice note or file isn't read | The message arrived but the file was skipped — the security event log (`~/.kiro/crew/security_events.jsonl`) has a `weixin.attachment_skip` event with the file name and the reason. Video is never read; send a screenshot instead |
| Cannot sign in or connect from a host that needs a forward proxy | Set `HTTPS_PROXY` in the gateway's environment, or a proxy in the OS proxy settings (macOS System Settings, Windows), which is used when no proxy variable is set (`NO_PROXY` alone still uses it); the QR sign-in, the long-poll and replies go through it, as do images and files in both directions, and a host in `NO_PROXY` is reached directly |
| After a restart the poller keeps backing off on the same `getupdates` error | The saved sync cursor may be one iLink no longer accepts. Stop the gateway, delete `~/.kiro/crew/routing/weixin-<account>.sync.json`, and start it again: the next poll starts a fresh sync, as every start did before the cursor was saved |
| Startup error about `aiohttp` | `aiohttp` is a core dependency, so the environment is broken; reinstall Kiro Crew |

## Related docs

- [Channel capabilities](channel-capabilities.md): the ten-channel matrix — streaming, buttons, uploads, reply length, approval timeout
- [Getting Started](getting-started.md): install, first run, connecting a channel
- [Configuration](configuration.md): the config file and environment variables

## Attribution

The iLink protocol layer (endpoints, auth headers, QR login, long-poll cursor)
was ported from Nous Research's Hermes Agent `weixin` adapter, MIT licensed —
<https://github.com/NousResearch/hermes-agent>.
