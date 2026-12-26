---
title: Decision cards, a Bot's question that every dashboard tab shows in one tray
status: draft
author: buluoray
created: 2026-12-21
last-audited: 2026-12-21
audited-at: 06abf428cf
doc-pr: 51247
implementation-prs: [51247]
tracking-issues: [51244]
supersedes: []
superseded-by: []
---

# RFC: Decision cards, a Bot's question that every dashboard tab shows in one tray

- Status: draft. The code ships in the same PR as this document,
  [#51247](https://github.com/kirodotdev/KiroCrew/pull/51247), behind the `decision_cards` Feature
  Preview, off by default. Answers [#51244](https://github.com/kirodotdev/KiroCrew/issues/51244).
  Acceptance requested from a maintainer.
- Code facts are measured at `06abf428cf` (the PR head).

## Summary

A Bot that needs the person to pick between a few answers opens a **decision card** from its own chat and keeps
working. A card holds a title, one to four answers and, optionally, a short evidence page the Bot wrote. The
gateway keeps every open card, so every dashboard tab shows the same list in one tray at the bottom of the window,
on every page. When the person picks an answer, the gateway sends one message into that Bot's own chat. An answer
is never a tool approval and never reaches another chat.

The whole feature sits behind the `decision_cards` Feature Preview, which is off by default. Off, nothing changes
for anyone.

## Motivation

### Current state

A Bot has two ways to put a choice to the person today:

1. It ends a message with an `[OPTIONS: ...]` line.
2. It raises an `ask_question` card, which blocks its turn until the person answers.

Both live in that Bot's chat and nowhere else.

### Problem

A person who runs several Bots cannot see, in one place, what is waiting on them. They have to open each chat to
find the questions. A question also scrolls out of view once the Bot keeps working. Nothing on the gateway holds
the open questions, so a second browser tab has no list to read, and a restart loses every question the person has
not answered yet.

## Goals

- A Bot opens, lists and withdraws its own cards with three tools.
- The gateway keeps the open cards on disk, so they survive a restart.
- Every dashboard tab shows the same open cards from every Bot, in one tray, on every page.
- An answer reaches the card's own Bot exactly once, as one message in that Bot's own chat.
- An answer is never taken as the answer to a tool approval, a permission prompt or a question card.
- With the preview off, the feature reads nothing, writes nothing and changes no existing behaviour.

## Non-goals

- Approval cards (a pending tool approval shown in the tray). That is later work, under the same switch.
- Cards from any chat other than a Bot's own chat with the owner: plain sessions, conductor chats, workers,
  subagents, apps and messaging channels.
- Answering several cards at once (a list view with one-tap or answer-all controls). That is later work.
- Listing decision cards on a Bot's Dashboard page (the `waiting` fold) or in the notification drawer.
- A desktop window for the cards.
- Resizing the tray, or moving it on a phone, where its row takes the whole width.

## Design

### 1. What a card is

A Bot opens a card with these fields. `validate_open` in `src/kiro_crew/dashboard/decision_cards.py` checks every
one of them, and refuses a field that is too long with `400 invalid_card`. It never cuts the text.

- `kind`: one of `choose`, `go`, `value`, `confirm` (`KINDS`).
- `look`: one of `paper`, `ledger`, `letter` (`LOOKS`); `paper` when left out (`DEFAULT_LOOK`).
- `title`: one question, at most 120 characters (`TITLE_MAX_CHARS`).
- `subtitle`: optional, at most 240 characters (`SUBTITLE_MAX_CHARS`), for what differs between the answers.
- `answers`: one to four (`MAX_ANSWERS`). Each answer has:
  - an `id` that matches `[a-z0-9][a-z0-9_-]{0,31}` (`_ANSWER_ID_RE`), unique on the card; `later` is reserved;
  - a `label`, the button text, at most 24 display units (`LABEL_MAX_CHARS`). A Chinese, Japanese or Korean
    character, a full-width character or an emoji counts 2, a combining mark or joiner counts 0, any other
    character counts 1 (`display_width`). So 24 units are 24 Latin letters or 12 Chinese characters;
  - a `send` text, the reply the answer sends, at most 600 characters (`CARD_MAX_CHARS` in
    `src/kiro_crew/dashboard/card_send.py`, the same bound a Dashboard card's send has);
  - an optional `recommended` flag. At most one answer may set it. A label that writes "recommended" (or 推荐)
    into itself is refused, because the flag draws the badge.
- `later_send`: optional text the person's "Later" button sends. It uses the reserved answer id `later`
  (`LATER_ANSWER_ID`).
- `body_html`: optional evidence page, at most 128 KiB as UTF-8 (`BODY_MAX_BYTES`).
- `chart`: optional facts the dashboard draws (`src/kiro_crew/dashboard/decision_card_chart.py`): `checks` (rows
  that each say `ok` or `bad`), `scale` (values against an upper limit) or `timeline` (rows of local times). A fault
  refuses the open and names the field and what to send instead; the chart is never dropped.

Text limits count code points after redaction, so a Chinese line gets the same room as an English one. The label is
the one field measured in display units, because it must fit a button. The tool description in
`src/kiro_crew/mcp_mate_decision_cards.py` states the same limits, so a Bot that never reads the skill still sees
them.

The evidence page may use only these elements (`PAGE_ELEMENTS`): `p`, `br`, `b`, `strong`, `i`, `em`, `ul`, `ol`,
`li`, `code`, `pre`, `a`, and `h1` to `h6`. The open refuses a page with any other element, a comment, a
declaration, a control character, or an `<mcwidget>` block.

### 2. Who opens a card

Only a Bot, from its own chat with the owner. The Bot has three tools on the `kirocrew-mate` server
(`src/kiro_crew/mcp_mate_decision_cards.py`):

1. `decision_card` opens a card and returns at once. The Bot does not wait.
2. `decision_card_list` lists the Bot's own cards, open or being answered, with age and expiry, so the Bot finds
   them again after a compaction or a restart.
3. `decision_card_withdraw` takes one of its cards back, for example when a message the person typed settles it.

The tools call `POST /api/agent-decision/open`, `POST /api/agent-decision/list` and
`POST /api/agent-decision/{card_id}/withdraw` (`src/kiro_crew/dashboard/handlers/decision_cards.py`). These are
strict internal paths. The caller is the session the transport attests, and that session must be a Bot's own chat:
the chat's agent must equal the Bot the session is bound to (`_caller_thread`). Anything else gets
`403 not_a_bot_thread`. A card names no target. It always goes to the caller's own chat.

The tool makes the `card_id`, so a retry after a transport error opens the same card, not a second one. The tools
are granted by default (`src/kiro_crew/agent_parts/spec_grants.py`, `src/kiro_crew/config/defaults.json`), because a card spends nothing and asks the person
nothing by itself. The `decision-cards` skill (`src/kiro_crew/builtin_skills/decision-cards/SKILL.md`) tells a Bot
when a card is the right ask and when a plain question in chat is better, and says a card is never for a tool
approval, a permission or a credential.

### 3. Where the gateway keeps cards

The store (`DecisionCardStore` in `src/kiro_crew/dashboard/decision_cards.py`) writes
`decision-cards/decision_cards.json` under the data home after each change. A change is on disk before the Bot is
told or a tab is pushed; a change whose write failed reaches neither.

Every record carries a keyed MAC under a vault subkey, through the signed-file code the change-card store also uses
(`src/kiro_crew/dashboard/signed_json_store.py`). On load, a record the gateway did not write, or one edited since,
is dropped, and the rest load.

There is no limit on the number of cards. Size limits hold instead:

- The whole file is at most 24 MiB (`STORE_FILE_MAX`), the most a restart reads back. An open that would make the
  file larger is refused with `409 decision_card_limit`, and the one writer refuses any file over it.
- One chat's open cards may take at most a quarter of that, 6 MiB (`BOT_SHARE_MAX`), so one Bot cannot fill the
  store for every other Bot. Past it, an open gets `409 decision_card_bot_limit`. A chat's first card always fits.

Every Bot string is redacted at open. The page is also checked as the dashboard will read it, decoded
(`_decoded_page_parts`): a page that still holds a credential or a private link once decoded is refused.

### 4. One tray in every tab

`GET /api/decision-cards` lists the open cards of every Bot for the owner's dashboard. The gateway pushes the
`decision_cards_changed` event (`WS_EVENT`) over the owner's sockets whenever the list changes. Every tab reads the
same list in the same order, and a list carries a version that only rises, so a tab keeps the newest list it was
handed.

The dashboard mounts one tray (`DecisionTrayMount` in `website/src/App.tsx`, code in
`website/src/decisionCards/tray/`) at the bottom of the window, on every page. It holds the owner's open cards
from every Bot. A count on the left shows the waiting Bots and their number. A card opens in place and shows who it
is from, the question, the answers as one choice, "Ask in chat" (the card's own chat), "Later" when the Bot gave a
`later_send`, and Send. A swipe on a phone, or the Left and Right keys, goes from an open card to the one beside it;
neither ever sends an answer. The tray minimizes to a pill with the count, or to a small icon with the count in the
top bar. Every number the tray's layout and motion share is in `website/src/decisionCards/tray/constants.ts`.

On a computer the tray stands over the page and takes no room from it. It is minimized until the owner opens it or a
new card comes while they are not using a chat's input box. A card that comes while they are only raises the count,
and brings the tray up once they are done. No card does so twice. On a phone the tray stands under the page.

The tray's settings are kept per browser (`traySettings.ts`): where it minimizes to, which end of the row a new card
takes, and, on a phone, whether a new card opens it again.

`GET /api/decision-cards/{card_id}/frame` returns a card's evidence page as stored. The dashboard draws it with
`CardPageText` (section 7). The evidence, the page and the `chart`, is on the card as it opens. A long one is folded
at the end of a part behind "Show all", and the answers and Send stay in view.

### 5. What an answer does

An answer is not a route of its own. The browser posts `POST /api/chat` with `origin: "decision_card"`, the card id,
the answer id and a server-minted `sendId`. It sends no text. The gateway (`answer_text_or_refusal`):

1. looks the reply text up on the card;
2. checks that the card belongs to the chat the request names (`403 card_target_invalid` if not), and that the chat
   is the same chat that opened it, not a new chat reopened under its name;
3. runs the checks a Dashboard card's send gets (`card_send_refusal` in `card_send.py`): the owner's dashboard, an
   existing Bot chat, the text rules. It skips the per-Bot "one-click sends" switch, because the host draws a
   decision card's buttons from the card's own answers, and it never refuses a busy chat: while the Bot works, the
   answer is steered into its turn or queued for the next one, by the same rule as the owner's own composer send and
   the owner's busy-send choice for that chat (`decision_cards_busy.py`). It is queued, not steered, while the chat
   has an open approval, permission prompt or question, and its row retires no question card. A busy chat's answer is
   saved in that chat's queue on disk before the press is told it was taken. When the saved queue has no room, or the
   save fails, the answer is refused and the card stays open in its place.

The turn reads `[Decision card: <title>] <send>` (`decision_turn_tag`). It is one message in that Bot's own chat.
It is never an approval and never reaches another chat. An answer marked as an agent's send is refused
(`decision_answer_not_person`), and so is one with an `Idempotency-Key` (`decision_answer_idempotency_key`).

Two tabs cannot both answer one card. The first press reserves the card as `sending` on disk before the send runs;
a second press gets `409 decision_card_answering`. The answer's row names the card. A card leaves `sending` only on
evidence: it opens again only when the chat refused the answer before its row was written, and it is finished only
once that row is in the chat's transcript on disk (`settle_sending`).

### 6. Restart, withdraw and expiry

- **Restart.** Open cards load back from the file. The gateway settles `sending` cards at startup from the chat's
  transcript. A restart reopens a `sending` card only when its record says that no turn read its answer. If an
  old copy of the file brings back a card that was already answered, a press gets `409 decision_card_answered`, so the Bot gets one answer, not two.
- **Withdraw.** A Bot withdraws its own card with `decision_card_withdraw`. A message the person types into the
  chat leaves the cards open; the Bot reads it and withdraws a card the message settles.
- **Expiry.** A card leaves the list seven days after it opens (`CARD_TTL_SECS`, `7 * 24 * 3600` seconds),
  `sending` cards included. The number is a proposal.

## Security and privacy

- **Caller check on every route.** The owner's list and page routes (`_owner_refusal`) and the answer
  (`card_send_refusal`) accept only the owner's dashboard: the machine owner, or a Shared Crew teammate
  (`is_owner_dashboard_request`). An app token is refused on all of them. The caller is checked first, so a caller
  that is not let in gets the same `403` for a real card id and an unknown one, and no store, transcript or chat is
  read for it. The Bot routes accept only an attested Bot chat (`_caller_thread`).
- **The answer is only a message.** It goes through the one chat send path, into the chat that opened the card.
  While that chat has an open approval, permission prompt or question it is queued for the next turn, never steered,
  and its row retires no question, so it can never answer one. A steer carries the owner's composer identity and
  nothing more, so the turn's approvals stay as they were; its row is not marked as typed by a person, and it does not
  release approvals a loop holds until the person is back. A turn of its own is a card's turn with no directive authority, as when the Bot is idle.
- **The evidence page is drawn from an allow-list.** `CardPageText` (`website/src/decisionCards/CardPageText.tsx`)
  parses the page with `DOMParser`, whose document has no browsing context, so nothing in it loads or runs. It draws
  only the allowed elements. Any other node shows as its source text. A link shows its text and address as text,
  and is not clickable. No button inside the page can send.
- **A chart is data, not markup.** The gateway checks every field and redacts every word in it, and the dashboard
  draws it with its own components. Only a `checks` row that says so is drawn as passed or failed; no style in the
  page can look like one.
- **The store is hidden from sandboxed agent code.** The `decision-cards` directory is in
  `_CREW_HIDDEN_LEAVES` (`src/kiro_crew/sandbox_leaves.py`), in every sandbox mode. A Bot reaches its cards only
  through its tools. The records are still signed, so a record the gateway did not write is dropped on load.
- **Redaction.** Every Bot string is redacted at open, and a page that holds a credential once decoded is refused.

## Rollout

The feature is the `decision_cards` Feature Preview (Settings > Developer > Feature previews,
`dashboard.feature_previews.decision_cards`, in `src/kiro_crew/config/sections_dashboard.py`). It is off by default
and off in an LTS build.

Off means:

- every decision-card route, and a `POST /api/chat` with `origin: "decision_card"`, answers
  `404 decision_cards_preview_off` (`decision_cards_gate.py`) before the store is loaded;
- the store file is neither created, read nor written, and no settle runs;
- the store module is not imported at boot or on an ordinary chat send;
- the Bot's three tools are not listed;
- the tray loads nothing and draws nothing.

Cards stored before the switch went off stay in the file untouched and show again once it is back on. Turning the
switch on settles at once. A Bot chat whose runtime is already running sees the tools only after that runtime starts
again, because the engine reads a server's tool list when a chat's runtime starts.

## Backward compatibility

Every route, the `decision_card` origin and the three tools are new, and all are off by default. A Dashboard card's
send (`origin: "dashboard_card"`) is unchanged and still needs the per-Bot switch. `has_open_decision` and the
`waiting` fold do not count decision cards.

## Alternatives considered

1. **The `[OPTIONS: ...]` line.** It costs nothing to build, but the question lives only in one chat and scrolls
   away. A person with several Bots still has to open each chat to find it.
2. **The `ask_question` card.** It is shown well, but it blocks the Bot's turn until the person answers, and it also
   lives only in that chat. A decision card lets the Bot keep working, and the person answers when they have a
   moment.

## Open questions

1. **Approval cards.** Should a pending tool approval also show in the tray? This is later work under the same
   switch. It needs its own design, because an approval is not a message and must keep its own checks.
2. **Answering several cards at once.** A list view with one-tap or answer-all controls is later work. It must keep
   the rule that each answer reaches only its own Bot, exactly once.
