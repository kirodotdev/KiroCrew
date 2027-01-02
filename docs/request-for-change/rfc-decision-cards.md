---
title: Decision cards, a Bot's question that every dashboard tab shows in one tray
summary: "Accepted 2026-12-29 by maintainers buluoray ([sign-off](https://github.com/kirodotdev/KiroCrew/pull/51247#issuecomment-8192371857)) and bolichen97 ([sign-off](https://github.com/kirodotdev/KiroCrew/pull/51247#issuecomment-8202412093)). Lands with the gateway's code in the same PR, [#51247](https://github.com/kirodotdev/KiroCrew/pull/51247), and the dashboard's in a second PR on top of it, behind the `decision_cards` Feature Preview, off by default. Answers [#51244](https://github.com/kirodotdev/KiroCrew/issues/51244). Measured with both PRs applied, on top of `8e6e0e5300`: a Bot opens, lists and withdraws its own cards with the `decision_card` tools (`mcp_mate_decision_cards.py`); `DecisionCardStore` (`dashboard/decision_cards.py`) keeps them signed in `decision-cards/decision_cards.json` and a log beside it, hidden from sandboxed agent code; `DecisionTrayMount` draws one tray on every page of the main window; an answer is one `POST /api/chat` with `origin: \"decision_card\"` into the card's own chat, never an approval. Off, a card's own routes answer `404 decision_cards_preview_off` and no card is opened, listed, answered or settled. Section 7 (command cards: a command that waits for approval, or one to run oneself, shown in the tray) was accepted 2026-12-31 by maintainer buluoray ([sign-off](https://github.com/kirodotdev/KiroCrew/pull/63483#issuecomment-8273537776)); of it, the card for a command that waits for approval and the Bot's picture and colours are built ([#63645](https://github.com/kirodotdev/KiroCrew/pull/63645)), and so is the card for a command to run oneself ([#63923](https://github.com/kirodotdev/KiroCrew/pull/63923)). A clock in the tray that lists the cards answered last (the end of section 4) was accepted 2027-01-01 by maintainer buluoray ([sign-off](https://github.com/kirodotdev/KiroCrew/pull/63941#issuecomment-8299898893)) and is built ([#64032](https://github.com/kirodotdev/KiroCrew/pull/64032))."
status: accepted
author: buluoray
created: 2026-12-21
last-audited: 2026-12-28
audited-at: 8e6e0e5300
doc-pr: 51247
implementation-prs: [51247, 63645]
tracking-issues: [51244]
supersedes: []
superseded-by: []
---

# RFC: Decision cards, a Bot's question that every dashboard tab shows in one tray

- Status: accepted. The gateway's code ships in the same PR as this document,
  [#51247](https://github.com/kirodotdev/KiroCrew/pull/51247), and the dashboard's in a second PR on
  top of it, behind the `decision_cards` Feature Preview, off by default. Answers
  [#51244](https://github.com/kirodotdev/KiroCrew/issues/51244). Accepted 2026-12-29 by
  maintainers buluoray ([sign-off](https://github.com/kirodotdev/KiroCrew/pull/51247#issuecomment-8192371857))
  and bolichen97 ([sign-off](https://github.com/kirodotdev/KiroCrew/pull/51247#issuecomment-8202412093)).
- Amended 2026-12-30: the height of a whole card, and a drawing that is drawn a little smaller. Accepted 2026-12-30 by
  maintainer buluoray ([sign-off](https://github.com/kirodotdev/KiroCrew/pull/63047#issuecomment-8239790740)).
- Amended 2026-12-31: command cards (section 7), and the lines elsewhere that name them. Accepted 2026-12-31 by
  maintainer buluoray ([sign-off](https://github.com/kirodotdev/KiroCrew/pull/63483#issuecomment-8273537776)).
  The card for a command that waits for approval is built ([#63645](https://github.com/kirodotdev/KiroCrew/pull/63645)), and so is the one for a command to run
  oneself.
- A clock in the tray that lists the cards answered last ("Recently answered" at the end of section 4, and its lines
  under Security and privacy and under Backward compatibility): accepted 2027-01-01 by maintainer buluoray
  ([sign-off](https://github.com/kirodotdev/KiroCrew/pull/63941#issuecomment-8299898893)). Built ([#64032](https://github.com/kirodotdev/KiroCrew/pull/64032)).
- Code facts are measured with both PRs applied, on top of `8e6e0e5300` (main, 2026-12-28).

## Summary

A Bot that needs the person to pick between a few answers opens a **decision card** from its own chat and keeps
working. A card holds a title, one to four answers and, optionally, a short evidence page the Bot wrote. The
gateway keeps every open card, so every dashboard tab shows the same list, on every page of its main window, in one tray
that opens at the bottom and minimizes to a small count. When the person picks an answer, the gateway sends one message into that Bot's own chat. An answer
is never a tool approval and never reaches another chat.

The whole feature sits behind the `decision_cards` Feature Preview, which is off by default. Off, no card is opened or
listed, there is no command card and there is no tray; a card answered before still shows in its chat (Rollout).

## Motivation

### Current state

A Bot asks a question of its own wording in two main ways today:

1. It ends a message with an `[OPTIONS: ...]` line.
2. It raises an `ask_question` card, which blocks its turn until the person answers or dismisses it, or its wait ends.

Both start in that Bot's chat and are answered for that chat alone. The sidebar marks a chat that waits, and the Bot's
own Dashboard page can list what waits in its chat.

### Problem

A person who runs several Bots has, by default, no one list over the page they are on of every question that waits on
them. The All Dashboards page has one, on a page of its own. The Command Bar opens over any page and lists question
cards, but not a chat that waits on an `[OPTIONS: ...]` line. A question also scrolls out of view once the Bot keeps
working. The gateway holds an open `ask_question` card in memory only, so a restart loses it.

## Goals

- A Bot opens, lists and withdraws its own cards with three tools.
- The gateway keeps the open cards on disk, so they survive a restart.
- Every dashboard tab shows the same open cards from every Bot, in one tray, on every page.
- An answer reaches the card's own Bot exactly once, as one message in that Bot's own chat.
- An answer is never taken as the answer to a tool approval, a permission prompt or a question card.
- With the preview off, no card can be opened or answered and no existing behaviour changes; cards kept from when it was on are touched only in the cases that Rollout lists.

## Non-goals

- Decision cards from any chat other than a Bot's own chat with the owner: plain sessions, conductor chats, workers,
  subagents, apps and messaging channels. A command card (section 7) is not a decision card.
- Answering several cards at once (a list view with one-tap or answer-all controls). That is later work.
- Listing decision cards on a Bot's Dashboard page (the `waiting` fold) or in the notification drawer.
- A desktop window for the cards.
- Moving or resizing the tray.

## Design

### 1. What a card is

A Bot opens a card with these fields. `validate_open` in `src/kiro_crew/dashboard/decision_card_open.py` checks
every one of them, and refuses a field that is too long with `400 invalid_card`. It never cuts the text.

- `kind`: one of `choose`, `go`, `value`, `confirm` (`KINDS`).
- `title`: one question, at most 120 characters (`TITLE_MAX_CHARS`).
- `subtitle`: optional, at most 240 characters (`SUBTITLE_MAX_CHARS`), for what this is about and why it is asked now.
- `answers`: one to four (`MAX_ANSWERS`). Each answer has:
  - an `id` that matches `[a-z0-9][a-z0-9_-]{0,31}` (`_ANSWER_ID_RE`), unique on the card; `later` is reserved;
  - a `label`, the button text, at most 24 display units (`LABEL_MAX_CHARS`). Each code
    point counts by itself: a wide or full-width character, as Chinese ones are, and most symbols that draw as an emoji
    count 2, a mark or format character that takes no room of its own 0, any other 1 (`display_width`). So 24 units are 24 Latin letters or 12 Chinese characters. The label is
    also the reply the answer sends, so what the owner reads on the button is what the Bot reads. No two answers of a
    card have the same label;
  - an optional `effect`, one sentence on what happens if the answer is picked, at most 60 display units
    (`EFFECT_MAX_CHARS`). On an open card with two answers that send at one press it stands in the answer's button,
    under its label, and nowhere else;
  - an optional `hint`, a few words shown with its picture, its name or its button, at most 16 display units
    (`HINT_MAX_CHARS`). An answer has an `effect` or a `hint`, not both. Unless the answers have pictures, every answer
    has a `hint` or none has;
  - an optional `picture`, for a choice that is made by looking: an SVG, a small PNG, JPEG or WebP as a `data:` URL,
    at most 48 KiB as that URL (`PICTURE_MAX_BYTES`), or the absolute path of a picture file, under the same limits as `images`
    below. Every answer has one, or none has;
  - an optional `final` flag, for an answer that cannot be taken back: it deletes, publishes, sends to other people
    or spends money. A card with one never sends at one press and shows no answer as recommended. The Bot sets the
    flag; no word in a label is read for it;
  - an optional `recommended` flag. At most one answer may set it. A label that writes "recommended" (or 推荐)
    into itself is refused, because the flag says so: the dashboard marks that answer itself.
- A Bot may still send `send` on an answer, or `later` or `later_send` on the card. The open is not refused and they
  are ignored.
- `body_html`: optional evidence, at most 128 KiB as UTF-8 (`BODY_MAX_BYTES`), drawn between the title and the
  answers. The Bot designs it: HTML with a `<style>`, inline SVG, tables and `data:` images. A page of plain text
  elements alone is drawn by the dashboard itself, which may move a short closing line with the time of the check to the
  card's top.
- `images`: optional, one to four real pictures the question is about (`IMAGES_MAX`), each a `path` and a `caption`.
  The Bot names each by its absolute path: a PNG, JPEG, WebP, GIF or BMP file of at most 15 MB and 16 million pixels, and
  20 MB for one card's files together (`src/kiro_crew/dashboard/decision_card_images.py`). The Bot's own tool process
  reads the file, through the gate a chat's own pictures are read by (`safe_read_file_bytes_nolink`): a regular file, no
  link, nothing sensitive. The gateway opens no path a Bot wrote. It takes the bytes, writes each picture again as a
  WebP of at most 6 million pixels (1 million for an answer's picture), and keeps that copy. A caption is at most 24
  display units, and each picture needs one when there are two or more. A card with `images` holds no drawing, no
  `chart`, no `big` and no answer pictures.
- `look`: optional, the card's own colours (`surface`, `ink`, `muted`, `accent`), corner `radius` (2 to 20), title type
  (`title`, `sans` or `serif`) and `art`, an SVG of at most 16 KiB (`ART_MAX_BYTES`) behind the whole card. A look names
  all four colours, each as `#rgb` or `#rrggbb`, and any other field in it is refused. A card without a look takes the
  colours of the Bot's own Dashboard page when that page's theme sets them and they pass the contrast below
  (`panel_look`; a `muted` the theme leaves out is taken from `ink`), and the dashboard's own colours otherwise.
  Contrast with `surface` is measured at open: at least 7 for `ink`, 4.5 for `muted`, 3 for `accent`. A lower one
  refuses the open with its number. `art` shows in full only in the card's outer 6 px, where the dashboard writes
  nothing. Inside, no point of it shows at more than one fifth, and a fainter mark stays as drawn. A look with `art`
  must keep 4.5 for `ink` and 3 for `muted` over the darkest and the lightest it can be there.
- `chart`: optional facts the dashboard draws (`src/kiro_crew/dashboard/decision_card_chart.py`): `checks` (rows
  that each say `ok` or `bad`) or `changes` (rows of what is set now and after). A fault refuses the open and names
  the field and what to send instead; the chart is never dropped. The gateway also takes `scale` (values against an
  upper limit), `timeline` (rows of local times) and `big` (one reading before and after), which the tool does not
  offer: a Bot draws those itself.

The Bot designs the evidence and the look, and writes the words of the title and the answers. The dashboard draws who
asks, the title, the answers, the reply box and the tray's own buttons, and a Bot cannot change what those do.

A card whose fields are valid is still refused when it would be hard to read
(`src/kiro_crew/dashboard/decision_card_checks.py`). The refusal tells every one of these faults at once, with what to
do instead, except the height of a drawing and of the whole card, which are told once the rest is right. The
Bot then opens the card again. A card already stored is never checked again.

- It shows no evidence: no `images`, no `chart`, no `big`, no `pre`, big number, SVG, picture, table or `<style>` in the
  page, and the answers do not all have an `effect`, all a `hint` or all a `picture`.
- The words its page shows count more than 100 (`READING_MAX`): a Chinese, Japanese or Korean character counts 1, any
  other word 1.5, and a run of more than 20 letters 1.5 for every 6 of them. A `pre` counts nothing, nor does a short
  closing paragraph of its own that holds a clock time (at most 40 display units, `CHECKED_UNITS_MAX`).
- Its page stands taller than 300 px on a phone or on a computer (`EVIDENCE_MAX`). A drawing is measured in a picture of
  the card, before anything is saved, and a few pixels are allowed for the fonts of the person's browser. When no
  picture can be taken the card opens, and what does not fit scrolls. The height of a plain page is an estimate from
  its lines, so it is refused only over 340 px, and the refusal says that it is an estimate.
- A drawn card stands taller than 680 px as a whole (`CARD_MAX`), its title and answers with its drawing, on a
  phone or on a computer. The same few pixels are allowed.
- Its page is a picture with no words, and no `aria-label`, `alt` or SVG `title` says what it shows.
- Its plain page has two blocks in a row (paragraphs, list items, or lines parted by a `br`) that open with a bold label
  and a colon.
- Its `checks` has more than four rows.
- It has `images` and also a drawing, a `chart`, a `big` or answer pictures.

The gateway counts the title and the subtitle in code points after redaction, so a Chinese line gets the same room as an
English one; the Bot's tool holds them to the same limits before redaction too. The label is
measured in display units, because it must fit a button, and so are `effect`, `hint`, a caption and a chart's words. Each
of those also holds at most four times as many code points as units, since a combining mark has no width. The tool
description in `src/kiro_crew/mcp_mate_decision_cards.py` states the limits of the fields a Bot fills most, so a Bot
that never reads the skill still sees those. A refusal names any other.

`src/kiro_crew/dashboard/decision_card_page.py` checks the page (`check_page`):

- A **plain** page holds only `p`, `br`, `b`, `strong`, `i`, `em`, `ul`, `ol`, `li`, `code`, `pre`, `a`, and `h1` to
  `h6` (`PAGE_ELEMENTS`), with no `style` and no `class`. Its other attributes are held against no list, only read for
  credentials and private links: the dashboard draws the elements itself and drops them, but for a link's address, which it shows as text.
- A **drawn** page may add layout elements, tables, `img` with a `data:` URL, `style` and SVG (`DRAWN_ELEMENTS`). Its
  elements and the attributes of its SVG are checked against lists of what is allowed, its other attributes and its CSS
  against lists of what is refused. It holds no script, link, form, event attribute, address that loads something,
  `@import` or `@keyframes`. Its CSS also holds no `image-set()`, `attr()`, `blur()`, `drop-shadow()`,
  `stroke-dasharray` or `<`, and one `<style>` or `style` attribute at most 100 `url()`.
- Neither holds a comment, a declaration, an instruction (`<?`), a control character, an `<mcwidget>` block, or text
  between a table's cells.

### 2. Who opens a card

Only a Bot, from its own chat with the owner. The Bot has three tools on the `kirocrew-mate` server
(`src/kiro_crew/mcp_mate_decision_cards.py`):

1. `decision_card` opens a card, or saves a draft of one, and returns without waiting for the person. Checking pictures
   or a drawing can take some seconds.
2. `decision_card_list` lists the Bot's own cards, a draft, open or being answered, with age and expiry, so the Bot
   finds them again after a compaction or a restart. A draft also says in how many seconds it opens by itself.
3. `decision_card_withdraw` takes one of its cards back, for example when a message the person typed settles it.

A card with a drawn page is a **draft** first, when a picture of it can be taken and saved and the chat has no draft with
the same title, which the call would open instead. It is saved, only its Bot sees it, and
the tool's reply names a picture of the card for the Bot to look at. The Bot sends the whole card again with the draft's
id (`draft`), and that call opens it. A draft the Bot does not send again opens by itself after 300 seconds
(`DRAFT_SECS`) or at a restart, so the question still reaches the owner. When no picture can be taken the card opens at
once.

The tools call `POST /api/agent-decision/open`, `POST /api/agent-decision/list` and
`POST /api/agent-decision/{card_id}/withdraw` (`src/kiro_crew/dashboard/handlers/decision_cards.py`). These are
strict internal paths. The caller is the session the transport attests, and that session must be a Bot's own chat:
the chat's agent must equal the Bot the session is bound to (`_caller_thread`). A session that is not attested gets
`403 session_unattested`, and an attested one that is not a Bot's own chat gets `403 not_a_bot_thread`. A card names no
target. It always goes to the caller's own chat.

The tool makes the `card_id`. When it cannot tell whether an open went through, it does not send the open again: it tells
the Bot to look for that id with `decision_card_list` first, so one question does not become two cards. The tools are
granted by default (`src/kiro_crew/agent_parts/spec_grants.py`, `src/kiro_crew/config/defaults.json`), because a card
spends nothing and approves nothing by itself. The `decision-cards` skill
(`src/kiro_crew/builtin_skills/decision-cards/SKILL.md`) tells a Bot that whatever waits on the person gets a card, and
to ask in chat only when a card cannot be opened at all. It says a card is never for a tool approval, a permission or a
credential.

### 3. Where the gateway keeps cards

The store (`DecisionCardStore` in `src/kiro_crew/dashboard/decision_cards.py`) keeps
`decision-cards/decision_cards.json` under the data home. Each change is appended to `decision_cards.log` beside it
(`src/kiro_crew/dashboard/decision_cards_log.py`), so it costs its own size and not that of every open card. The file is
written whole when there is none yet, when its log cannot be added to, once the log would be larger than both the file
and 1 MiB, after a write that failed, when a chat is deleted while the file or its log names a waiting answer, and at a planned stop
that finds a log. An older gateway reads only the file, so the write at a stop is for it; one that fails leaves
the last changes in the log, and one that takes over 5 seconds is no longer waited for. A log that does not follow the file on disk is kept aside,
not applied. A change is on disk before the Bot is told or a tab is pushed; a change whose write failed reaches neither.

Every record carries a keyed MAC under a vault subkey, through the signed-file code the change-card store also uses
(`src/kiro_crew/dashboard/signed_json_store.py`). On load, a record the gateway did not write, or one edited since,
is dropped, and the rest load.

There is no limit on the number of cards. Size limits hold instead:

- The whole file is at most 24 MiB (`STORE_FILE_MAX`), the largest a restart takes; the log beside it, which a restart
  reads too, grows no larger than the file or 1 MiB. An open that would make the file larger is refused with `409 decision_card_limit`, and the one writer refuses any file over it.
- One chat's open cards may take at most a quarter of that, 6 MiB (`BOT_SHARE_MAX`), so one Bot cannot fill the
  store for every other Bot. Past it, an open gets `409 decision_card_bot_limit`. A chat's first card is
  never refused for its share, only when the whole store is full.
- The picture files of one chat's open cards take at most 100 MiB together (`CHAT_MAX_BYTES`), with the same refusal
  and the same exception for the first card.

The page, the `art` and the answer pictures are kept in the record apart from the rest (`LONG_PARTS`). The log lines
of an answer hold none of them, so what an answer adds to the log does not grow with them: under 1.2 KB for the card in
`test/test_decision_cards_cost.py`. A whole write of the file includes them. The answer's row in the chat keeps the card
it answered, those parts included; the row of a card the owner declined keeps only its question and its Bot's name.

Pictures a Bot named by path are files in `decision-cards/pictures`; the record holds their names. A file goes once no
card names it. An answer copies the ones its card shows into the chat's attachments, which are deleted with the chat. A
declined card copies none, and a copy that fails does not stop the answer.

Every text a Bot writes for a card is redacted at open; an answer's `id` is only held to its pattern. A credential or a private link in an SVG picture, in `art` or in a page's CSS
refuses the open instead. The page is also checked as the dashboard will read it, decoded
(`decoded_parts`): a page that still holds a credential or a private link once decoded is refused.

### 4. One tray in every tab

`GET /api/decision-cards` lists the open cards of every Bot for the owner's dashboard. The gateway pushes the
`decision_cards_changed` event (`WS_EVENT`) over the owner's sockets whenever the list changes. Every tab reads the
same list in the same order. A list names the gateway run it comes from (`epoch`) and a number that only rises within
that run (`seq`), so a tab keeps the newest list of a run and takes any list of another run.

The dashboard mounts one tray (`DecisionTrayMount` in `website/src/App.tsx`, code in
`website/src/decisionCards/tray/`) at the bottom of the window, on every page of the main window; a pop-out or an
embed has none. It holds the owner's open cards from every Bot. On a computer a count on the left shows how
many cards wait, with the faces of up to three of their Bots, or the open card's Bot while one is open, and the small
cards stand in a row beside it. On a page at most 991 px wide an open card hides the count, and the cards stand open side
by side. A phone has no row of small cards: it shows the pill with the count or, with a card open, that card, the edges
of the ones beside it and the tray's buttons. There, and on that narrow page, a press on the pill opens the first card.

An open card shows who it is from, the question, the evidence, the answers and "Type a reply" (a box in the card for the
owner's own words, sent as its answer). One answer that is not `final`, or two answers with no `final` and no picture,
are buttons that send at one press (`CardActions.tsx`). Any other card's answers are one choice, sent
with one button (Send below). It names the answer that is picked, or reads Send when none is and on a card whose only
answer is `final`. A swipe
on a phone, or the Left and Right keys, goes from an open card to the one beside it; neither ever sends an answer. An
open card closes with Escape or a press beside it, on a computer with a press on its title, and with Minimize where that
is drawn, which is not on a narrow page with a card open. A finger that
pulls it down only scrolls what the card holds and never closes it.
On a phone an answered card gives up its place in the row the moment it takes off. Every other card goes to its new place
at once, together, so none leaves the screen and comes back.
The tray minimizes to a pill with the count in the top bar. On a phone's Bot page the
pill hangs under the Bot's name. Where the top bar has no room or no place for it, it hangs under the page's title,
beside a page header's title where it would cover a field or a button and that place is free, or under the bar when the page has no title. Most numbers the tray's layout and motion share are in
`website/src/decisionCards/tray/constants.ts`; the timing of opening is in `pace.ts` and the limits of a swipe in
`cardSwipe.ts`.

**When a new card opens, and the setting for it.** The next two paragraphs are
[accepted by maintainer buluoray on 2026-12-30](https://github.com/kirodotdev/KiroCrew/pull/62999#issuecomment-8236033458).

The tray stands over the page and takes no room from it, on a computer and on a phone. It is minimized until the owner
opens it or, with the second setting below on, a new card comes while they are free: they are not using a chat's input
box, no draft waits unsent in one on screen, no dialog is open and the page is in view. On a phone the cursor is also in
no field, no embedded frame has the focus, the keyboard has gone and no finger is on the page. A card that comes while
they are not free only raises the count, and opens once they are: on a computer or a tablet the tray comes up, on a
phone the card itself opens. No card does so twice in one browser, except in two windows that are in view at the same
time; a reload or a reconnect does not make a card new. With that setting off a new card only raises the count. When
only the count goes up on a phone, the pill grows a little and goes back unless the owner asked for reduced motion.

The tray has two settings, kept per browser (`traySettings.ts`): which end of the row a new card takes, and whether a
new card opens by itself. Until the owner sets the second, it is on for a computer or a tablet and off for a phone. Their
button stands under Minimize in the tray. With a card open on a phone or a narrow page it stands at the window's bottom
right, under the cards, and no card moves it.

A bin stands beside that button, for a question the owner will not answer. It is there only while a card is open, and
means that card. The first press asks: the key turns red and a red line stands round the card. A second press sends
it. A press anywhere else, another card or a few seconds take the question back. The card then shrinks and fades
where it stands, with a grey bin and no tick, because it is not an answer.

`GET /api/decision-cards/{card_id}/frame?open={open_id}` returns the page, `art` and answer pictures of that open of the
card, as stored; for a card opened again since under the same id it answers 404. The dashboard
draws a plain page with `CardPageText` and a drawn page in a locked frame, `CardFrame` (Security and privacy).
`GET /api/decision-cards/{card_id}/picture/{name}` returns one picture file that this stored card names, and no other file. The
evidence is on the card as it opens. A long one scrolls inside the card, and the title, the answers and Send stay in
view; in a window too short for that, the evidence and the answers scroll together. Where a card may
stand more than 397 px high, which a window of up to 640 px does not allow, a drawn page that holds an SVG with a
`viewBox` and is too high for its card by at most a tenth of its height is drawn that much smaller instead, so it shows
whole; never smaller than on a screen 360 px wide.

An answered card stays in its chat. A long page is not carried in the chat's own reads:
`GET /api/chat/slots/{slot}/answered-card/{card_id}/page` returns it when it is shown, and
`GET /api/chat/slots/{slot}/card-picture/{name}` returns a picture an answer put in that chat's attachments. Both are for
whoever may read that chat, as its history is.

**Recently answered.** *(amendment, 2027-01-01, accepted by maintainer buluoray on 2027-01-01, as recorded in https://github.com/kirodotdev/KiroCrew/pull/63941#issuecomment-8299898893; built in [#64032](https://github.com/kirodotdev/KiroCrew/pull/64032))* The rest of this section says
how the list works.

The tray has one more button, a clock. A press on it opens a list of the last five decision cards that were answered or
thrown away with the bin, newest first, from every Bot's own chat with the owner. In the tray the clock stands under the
settings button, and the bin of an open card then stands under the clock. With a card open on a phone or a narrow page,
the clock stands left of the buttons under the cards. The clock is there only while the tray is up, or on a phone while
a card is open. Once no card waits, the tray goes as it does today, and the clock goes with it. So a person who has just
answered the last card, or thrown it away with the bin, has no clock to press. They look in that Bot's chat, or open the
tray when the next card comes and press the clock there. What is lost: while no card waits, the list cannot be opened at
all. The reason is that the tray is there for cards that wait for an answer. It does not stay on every page for a list
that can only be read, and each answer is already in its Bot's chat. Nothing on a small card changes.

Each row shows the question, the answer, the Bot's picture and name, and how long ago the answer was given. A card that
was thrown away reads "Not answered". A card answered with "Type a reply" reads "Written reply", and the row does not
show the words. An answer that still waits for its Bot's turn reads "Waiting" in place of the time.

The list only shows. No row changes, repeats or takes back an answer. A press on a row opens that Bot's chat at that
answer, or at the chat's end while the answer waits. There the person can write what they want changed.

The list holds answers given on the dashboard and answers given from the owner's own client (section 5) alike, and a row
does not say who gave the answer. It does not hold a card that its Bot withdrew, a card that expired, a command card
(section 7), a card from an incognito or temporary chat, or a card of a Bot that was deleted.

`GET /api/decision-cards/recent` returns the rows and changes nothing. The gateway keeps no list for it, in memory or on
disk. Each time the list is opened, the gateway takes the answers that wait in the Bots' chats, and then reads those
chats from their ends. It reads the chat that was written last first, at most 4 MiB of each and 32 MiB of all together.
It stops once it has five answers and no chat left can hold a newer one. So no age ends a row: it is there while its
answer is in the part of the chat that is read and is one of the last five. When a chat is deleted, or is rewound to
before the answer, the row goes too. A restart, or closing the chat, keeps the row of an answer that its Bot's turn
took. An answer that still waited then is not in the list until its chat is open again. An answer with more than 4 MiB
of chat after it, or one that has moved to the chat's archive, is not in the list; it is still in the chat. Once 32 MiB
are read, no more chats are read. So with many Bots the list can hold fewer than five answers, or none, while a chat
that was not read still has one. Five rows, 4 MiB and 32 MiB are proposals.

### 5. What an answer does

An answer is not a route of its own. The browser posts `POST /api/chat` with `origin: "decision_card"`, the card id,
the answer id and the `open_id` of the card the owner saw, so an answer to a card replaced since is refused. It may also
send `steer`, the owner's busy-send choice for that chat. The browser sends a `sendId` too; the gateway puts one of its
own in its place, new for each send it lets through (`answer_send_id`). For an answer of the Bot's it sends no text. For a reply the owner typed
the answer id is `_typed`, and `message` holds the words. The gateway (`answer_text_or_refusal`)
does three things, not in this order:

1. takes the answer's label from the card, or the typed words as they are (only blank ones are refused);
2. checks that the card belongs to the chat the request names (`403 card_target_invalid` if not), and that the chat
   is the same chat that opened it, not a new chat reopened under its name;
3. runs the checks a Dashboard card's send gets (`card_send_refusal` in `card_send.py`): the owner's dashboard, an
   existing Bot chat, the text rules. It skips the per-Bot "one-click sends" switch, because the host draws a
   decision card's buttons from the card's own answers, and it never refuses a busy chat: while the Bot works, the
   answer is steered into its turn or queued for a later one, by the owner's busy-send choice for that chat
   (`decision_cards_busy.py`). It is queued, not steered, while the chat has an open approval, permission prompt or
   question, while other messages wait, while a stop is under way and while sub-agents run (`may_steer`), and its row
   retires no question card. A busy chat's answer is
   on disk before the press is told it was taken: for a chat that is kept for memory on its card's own record
   (`decision_cards_kept.py`), otherwise, or when the store has no room for it, in that chat's saved queue. When there
   is no room for it, or the save fails, the answer is refused, and the card opens again in its place once no saved copy
   of the answer is left.

The turn reads `[Decision card: <title>] <label>` (`decision_turn_tag`). It is one message in that Bot's own chat.
It is never an approval and never reaches another chat.

A card the owner will not answer goes the same way, with the answer id `_declined` (`DECLINED_ANSWER_ID`). The words
are the gateway's own (`DECLINED_WORDS`), whatever the send says: not answered, not a yes, not the recommended answer.
They tell the Bot not to do the step that needed the answer, not to ask it again, and to go on with the rest. A
question the owner leaves alone is not that: its card stays open until it is answered, withdrawn or expires. The chat
keeps one line, "Not answered: <title>".

An answer marked as an agent's send is refused
(`decision_answer_not_person`), and so is one with an `Idempotency-Key` (`decision_answer_idempotency_key`).

Two tabs cannot both answer one card. The first press reserves the card as `sending` on disk before the send runs;
a second press meanwhile gets `409 decision_card_answering`. The browser sends a press again by itself when no reply
comes, or one that a later try may get past (a busy or restarting gateway, say), always for the `open_id` that was pressed: a card open again since is answered only by a new press. Once the chat has the answer, a press with the same answer is
told that it was taken already and sends nothing, and one with another answer gets `409 decision_card_answered`. The
answer's row names the card. A card goes from `sending` back to open only when no turn read its answer: the chat refused
it, or it was dropped while it waited (`reopen_discarded`). It is finished once that row is in the chat's transcript on
disk (`settle_sending`). Its Bot may also withdraw it, and it may expire.

*(amendment, 2027-01-01, accepted by maintainer buluoray on 2027-01-01, as recorded in https://github.com/kirodotdev/KiroCrew/pull/63667#issuecomment-8286269154)* **From the owner's own client.** The machine owner can also read and answer the same
cards at `/v1/crew/owner/decision-cards` ("Decision cards without the dashboard" in [RFC: Crew API](rfc-crew-api.md)). That
answer makes the send above inside the gateway, with the same checks, so one place still decides. Three
things differ from the browser's send: only the machine owner may make it, not a Shared Crew teammate;
an `Idempotency-Key` is not read; and while the preview is off the owner gets `422
capability_unavailable`. Its body has a field, `confirm_final`, for an answer with `final` true.

### 6. Restart, withdraw and expiry

- **Restart.** Open cards load back from the file and its log. The gateway settles `sending` cards at startup from the chat's
  transcript. A restart reopens a `sending` card only when its record says that no turn read its answer. If an
  old copy of the file brings back a card that was already answered, a press on it sends nothing, by the same rule as a
  second press, so the Bot gets one answer, not two.
- **Withdraw.** A Bot withdraws its own card with `decision_card_withdraw`. A message the person types into the
  chat leaves the cards open; the Bot reads it and withdraws a card the message settles.
- **Expiry.** A card leaves the list seven days after it is saved, as a draft or open (`CARD_TTL_SECS`,
  `7 * 24 * 3600` seconds), `sending` cards included. One whose record keeps an answer that still waits stays until the chat's own file has that
  answer. The number is a proposal.

### 7. Command cards

Accepted 2026-12-31 by maintainer buluoray ([sign-off](https://github.com/kirodotdev/KiroCrew/pull/63483#issuecomment-8273537776)). The card for a command
that waits for approval, with the Bot's picture and colours, is built ([#63645](https://github.com/kirodotdev/KiroCrew/pull/63645)). So is the card for a command to run
oneself.

The tray also shows two kinds of card that are not decision cards. No app or tool can open or withdraw one. The words
of a reply open only the second kind, and the next message in that chat ends it. No Bot, app or tool can change the
command, the tool's name or the choices of an approval's card, and no field of a decision card makes it a command
card. Who may answer an approval does not change, and the tray gives no new caller a way to do it.

**A command that waits for approval.** The card is a second view of a pending approval the gateway already holds
(`pending_approval_info` on the chat's row). It has no store, and it is answered through no route of its own. The
command, the tool's name and the choices come from the gateway's record of the request. The title and the line under
it are the reason the Bot gave with the call. They stand under the Bot's name, apart from the command. A call with no
command is named by the tool's trusted name, or by the kind the engine gave, never by the title the engine shows for
the call, which the model may write. The command stands whole on a dark ground of its own, with a lock and the words
"exact command". When a secret in it is hidden, the card says so and does not call the text exact. When a rule refused
the command, the gateway's warning shows it instead, as in the chat.

The card offers what the approval card in the chat offers, and both draw the same component (`ApprovalChoices`). Where
one standing grant is left, the tray keeps it inside the Trust menu, while the chat shows it as a button; the grant
and its two clicks are the same. An answer goes through the approval path the chat uses, as the person who pressed,
with every check that path makes. It names one request, so it can never answer another. The choices appear only once
the page holds that very request.

No call that exists today starts to ask because of the card, and none asks more often: the card only shows a request
that already waits. The new tool `command_picture` brings no approval card of its own. Kiro Crew lists it, and tells
the Bot of it, only where the chat's engine reads the agent's grants and the agent has the grant for it. Where the
grant is missing, where the engine does not read grants (today every engine except kiro-cli and KAS, Claude Code
included), or where Kiro Crew cannot tell, the tool is not listed and the card stands without a picture. That holds in
every approval mode, Trust and YOLO included. A private copy of an agent, made before this tool, is given no new
grant. Kiro Crew checks this when it lists the chat's tools. If the owner later sets a rule that makes this tool ask,
a chat that already lists it may ask until its tools are listed again; that card is the owner's own choice. The
[2026-12-22 decision](../decisions/2026-12-22-only-the-owner-adds-an-approval-card.md) is about which calls ask and
how often, and for the calls of today this changes neither.

The card and the chat show one record. An answer in either place ends both. The card also ends when the turn is
stopped, when the gateway restarts and when someone else answers first. An approval that stays open after its turn
went on stays in the tray as it stays in the chat, and a late answer means what it means there: the next call of that
same command in that chat may use a late Allow once, while it lasts, without a new card. A card cannot be thrown away,
because that would not be a refusal.

The card can come from any chat whose approvals the owner can answer on this page: a Bot's chat, an ordinary chat, or
a worker a Bot dispatched. A Crew Mode worker's approval stays with its conductor, as today.

**A command to run oneself.** When a chat rests on a reply that hands a command to the person (a `run-yourself`
block), the tray shows that command. It does so for two kinds of chat only: the owner's main chat with a Bot, and an
ordinary chat the owner opened in the dashboard. A channel chat, an app's chat, a worker's chat and a subagent give no
such card; their replies show in the chat as today. It is not an approval: it has no lock, and it says that the
command comes from a reply in that chat. It offers Copy and Run in terminal. Run opens the confirm dialog the chat's
card opens. The command then runs in the owner's own terminal, or is copied for it when the owner's settings say so,
as from the chat. Without the Terminal it offers Copy alone. The owner may throw this card away; that browser then
does not show it again. The gateway puts the command on the chat's row only in the owner's views of the list. An app,
the Crew API, the event stream and a Shared Crew teammate never get it. The gateway leaves out a command that has a
secret in it, is longer than 4,000 characters, or stands in a reply whose readable time is more than seven days old. A
Shared Crew teammate gets no such card, because the Terminal is the owner's alone.

**The Bot's picture and colours.** From its own chat with the owner, a Bot may draw one picture for a command before
it runs it or hands it over, where `command_picture` is listed. The picture then stands in place of the line under the
title, and that line is read out with it. The picture belongs to that command, character for character, and to that
turn. For any other command, a changed one included, and in any later turn, the card has no picture. It is held in
memory and goes with the gateway's run. A picture that is late or refused never holds up the request, and a card on
screen never gains one.

The picture passes the checks of a decision card's pictures and is drawn as an image, which runs no script and takes
no press. It is 384 wide, 40 to 160 high and at most 16 KiB. Its text is checked: the picture is refused when that
text says the card's own words, names an answer or writes out a command. What protects the command is where the
picture stands. It stands above the command's ground and cannot cover, move or change the command or the choices. A
card that carries the gateway's own warning, about a rule or a command that cannot be undone, shows no picture and
none of the Bot's colours.

The card takes the colours of the Bot's own Dashboard page when they pass the contrast a decision card asks, else the
dashboard's default for light or dark. They never change the command's ground. Without a picture the card is the same
card with the command on a wider ground.

**What does not change.** The answer to a decision card is never a tool approval and never reaches another chat. A
decision card is still never for a tool approval, a permission or a credential.

## Security and privacy

- **Caller check on every route.** The owner's list and page routes (`_owner_refusal`) and the answer
  (`card_send_refusal`) accept only the owner's dashboard: the machine owner, or a Shared Crew teammate
  (`is_owner_dashboard_request`). An app token is refused on all of them. The caller is checked first, so a caller
  that is not let in gets the same `403` for a real card id and an unknown one, and no store, transcript or chat is
  read for it. The Bot routes accept only an attested Bot chat (`_caller_thread`).
  - The route that takes a command's picture accepts only an attested Bot chat (`_caller_thread`).
    The route that gives a card its picture and colours checks the caller as the owner's list does (`_owner_refusal`).
  - *(accepted by maintainer buluoray on 2027-01-01, as recorded in https://github.com/kirodotdev/KiroCrew/pull/63941#issuecomment-8299898893; built in [#64032](https://github.com/kirodotdev/KiroCrew/pull/64032))* The route of the recently answered list checks the caller as the owner's list does
    (`_owner_refusal`), before any chat is read. So the machine owner and a Shared Crew teammate can read it, and an app
    token cannot. The Crew API has no such list, and a Bot has no tool or route for it.
- **What the recently answered list shows.** *(accepted by maintainer buluoray on 2027-01-01, as recorded in https://github.com/kirodotdev/KiroCrew/pull/63941#issuecomment-8299898893; built in [#64032](https://github.com/kirodotdev/KiroCrew/pull/64032))* A row holds the question, the answer's label,
  the Bot, the time and the place in the chat. It holds no evidence, none of the card's pictures and none of the words a
  person typed. Every one of these is already in the Bot's chat, which the same people can read today. What is new is
  that, while a card waits, the last five can be shown together on any page. Anyone who looks at the owner's screen, or
  to whom it is shared, can then see them, and a teammate sees what the owner answered for every Bot. This risk stays.
- **The answer is only a message.** It goes through the one chat send path, into the chat that opened the card.
  While that chat is busy and has an open approval, permission prompt or question it is queued for a later turn, never
  steered. In an idle chat it starts a turn of its own, once nothing holds that chat's queue. Either way its row retires no question, so it can never answer
  one. A steer carries the owner's composer identity and
  nothing more, so the turn's approvals stay as they were; its row is not marked as typed by a person, and it does not
  release approvals a loop holds until the person is back. A turn of its own is a card's turn with no directive authority, as when the Bot is idle.
- **A plain page is drawn from an allow-list.** `CardPageText` (`website/src/decisionCards/CardPageText.tsx`)
  parses the page with `DOMParser`, whose document has no browsing context, so nothing in it loads or runs. It draws
  only the allowed elements. Any other node shows as its source text. A link shows its text and address as text,
  and is not clickable. No button inside the page can send.
- **A drawn page stands in a locked frame.** `CardFrame` (`website/src/decisionCards/CardFrame.tsx`) uses the sandboxed
  iframe that chat widgets and Dashboard pages use: its own opaque origin, no form, no popup, no navigation of the
  dashboard, and a content policy that admits only the frame's own scripts, inline styles, `data:` and `blob:` images and
  `data:` fonts, so no script of the page runs and nothing is asked of the network. The frame takes no press and no keyboard focus, so a drawn button or link does
  nothing. The check at open is the second lock and tells the Bot what would not draw.
- **A picture is an image.** `art` and the answer pictures are drawn as `<img>`, where an SVG runs no script and loads
  nothing. They are checked at open by stricter rules than a drawn page: no style, no text in `art`, and at
  most 500 characters of text in an answer's picture. A raster image in a `data:` URL is one still of at most 2 million
  pixels. A picture file named by path is never shown as it was sent: the gateway draws it again (section 1).
- **A drawing holds a short list of shapes.** A few hundred bytes of SVG can ask for far more drawing than their size
  says, with copies of copies or a million dashes on one line. So every SVG, in a page or a picture, holds only plain
  shapes, text, gradients, at most 20,000 dashes, and one use of a pattern of one box or line, with a tile of at least 8
  each way (`src/kiro_crew/dashboard/decision_card_shapes.py`). It has at most 60 uses of `opacity` and no `<svg>` inside
  another; in a page it may also hold styles, and has at most 100 elements inside one another. A pattern that a shape names never names another. As elements,
  copies (`use`), markers, masks, clips and filters are refused; as attributes of an SVG they are refused too. The limits
  hold for all the SVG of one page together, and for each picture by itself. They do not bound what a page's own CSS asks
  of the browser, so they do not promise a page that draws quickly. Whether such a page slows only its frame or the whole
  tab depends on the browser and was not measured for this document.
- **A Bot cannot draw over the dashboard's parts.** The evidence stays inside its own box. The Bot's name, the title,
  the answers and the buttons are the dashboard's own elements. The `art` stands behind them, and inside the card's
  outer 6 px no point of it shows at more than one fifth, so it can neither hide them nor show words of its own that
  read as theirs.
- **What a card says is the Bot's word.** The gateway checks the form of a chart, not whether it is true, and redacts
  every word in it, and the dashboard draws it with its own components. An `ok` in a `checks` chart, like a tick the Bot
  draws on its own page, is what the Bot says.
- **The store is hidden from sandboxed agent code.** The `decision-cards` directory is in
  `_CREW_HIDDEN_LEAVES` (`src/kiro_crew/sandbox_leaves.py`), in every sandbox mode. A Bot reaches its cards only
  through its tools. The records are still signed, so a record the gateway did not write is dropped on load.
- **Redaction.** Every text a Bot writes for a card is redacted at open, or the open is refused where it cannot be cut
  (section 3).

## Rollout

The feature is the `decision_cards` Feature Preview (Settings > Developer > Feature previews,
`dashboard.feature_previews.decision_cards`, in `src/kiro_crew/config/sections_dashboard.py`). It is off by default
and off in an LTS build.

Off means:

- every decision-card route, and a `POST /api/chat` with `origin: "decision_card"`, answers a caller it would let in
  with `404 decision_cards_preview_off` (`decision_cards_gate.py`) before the store is loaded; the two routes that read
  an answered card back from its chat are part of the chat's history and still answer;
- no card is opened, listed, answered or settled, and no store file is created. Cards from a time when the preview was on
  are touched in six cases only: when a Bot's chat is built late in the same run, its waiting answer goes back in its
  queue; a waiting answer that was read or dropped is taken off its card, so that no later start
  sends it again; one that is moved in its chat's queue is written with its new place; an answered card's page is read for its chat; the log is put into the file at a planned stop; and when
  the owner deletes a chat, its waiting answers are taken off the disk;
- the store module is not imported at boot, nor by a chat send that is not queued;
- the Bot's three tools and `command_picture` are not listed, the two routes for a command's picture answer
  `404 decision_cards_preview_off` to a caller they let in, no new picture is stored, and the chat's row carries no
  command to run oneself (a waiting approval stays on the row as today);
- the tray loads nothing and draws nothing.

Cards stored before the switch went off stay in the file and show again once it is back on, until they expire. Turning the
switch on settles at once. The switch does not tell a runtime that is already running that the Bot's tool list has
changed, so such a chat may see the tools only after its runtime starts again.

## Backward compatibility

Every route, the `decision_card` origin, the three tools and `command_picture` are new. All are off by default, except
the two routes that read an answered card from its chat, which find none until a card was answered. A Dashboard card's
send (`origin: "dashboard_card"`) is unchanged and still needs the per-Bot switch. `has_open_decision` and the
`waiting` fold do not count decision cards.

*(amendment, 2027-01-01, accepted by maintainer buluoray on 2027-01-01, as recorded in https://github.com/kirodotdev/KiroCrew/pull/63667#issuecomment-8286269154)* The Crew API routes and events are additions. No route, event or step of the
dashboard changes.

*(amendment, 2027-01-01, accepted by maintainer buluoray on 2027-01-01, as recorded in https://github.com/kirodotdev/KiroCrew/pull/63941#issuecomment-8299898893; built in [#64032](https://github.com/kirodotdev/KiroCrew/pull/64032))* The clock and its route are additions behind the same
preview. Off, there is no clock, and the route answers a caller it would let in with `404 decision_cards_preview_off`
before any chat is read, as every decision-card route does. The one thing on screen that moves is the bin: in the tray
it stands one place lower.

## Alternatives considered

1. **The `[OPTIONS: ...]` line.** It costs nothing to build, but the question is a line of one chat and scrolls
   away. A person with several Bots goes from one marked chat to the next.
2. **The `ask_question` card.** It is shown well, but it blocks the Bot's turn until the person answers or its wait
   ends, and it belongs to that chat. A decision card lets the Bot keep working, and the person answers when they have
   a moment.
3. **For section 7: only a link in the tray, to the card in the chat.** It is less to build. But a person who works on
   another page then needs one more step, and has to leave that page. It would also keep one place to answer, beside
   the conversation that explains the request. But two places would not offer different choices: both would draw the
   same `ApprovalChoices` from one record, and the card has a button that opens the chat.
4. **For section 7: let Kiro Crew's gate pass `command_picture` in every approval mode.** It does so today for its own
   `nothing_to_do` tool, unless a rule asks for it. Every engine could then show a picture on a command card. But the
   tool would run with no grant from the agent or the owner, which is more permission than this proposal gives. A
   maintainer would have to decide that on its own.

## Open questions

1. **Answering several cards at once.** A list view with one-tap or answer-all controls is later work. It must keep
   the rule that each answer reaches only its own Bot, exactly once.
