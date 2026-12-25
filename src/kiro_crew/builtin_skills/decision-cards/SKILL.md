---
name: decision-cards
description: "Load when one decision should wait for the person as a card in their dashboard while you keep working. The answer comes back later as a [Decision card: <title>] message. Not for tool approvals."
---

# Decision cards

A decision card hands the person one decision while you go on working. They
see it in the decision tray at the bottom of their dashboard, on any page, and press one answer when
they have a moment, often hours later. The answer reaches you as a message in
this chat. Nothing waits on it: you keep working on what does not depend on it.

A night of work can leave twenty such decisions; the person clears them the
next morning, one card at a time. Write each card so it can be answered in a
few seconds by someone who has not read this chat.

## When a card, when a plain question

1. Use a card when the person must decide something you cannot decide
   yourself, the choice fits one to four answers, and you can keep working (or
   stop) without the answer now.
2. Ask in chat instead when the answer is free text, when you need it in this
   turn to go on, or when it follows on from what the person just said here.
3. Do not open cards in a burst for things you could decide yourself. A card
   costs the person attention. Decide what is yours to decide and say so in
   your report.
4. Never use a card for a tool approval, a permission or a credential.
   Approvals come from Kiro Crew's own prompts; a card's answer is only a
   message to you.

## Writing one

5. One decision per card. Two questions are two cards.
6. `title` is the question, the way you would say it aloud, on one line. Aim
   for 5 to 9 words (a Chinese title, about 8 to 16 characters), with no ids,
   paths or hashes. The person may read nothing else. At most 120 characters.
7. `subtitle` is the one fact that decides it, in one or two short sentences.
   Leave out the background. At most 240 characters.
8. `answers`: one to four. `label` is the button and names the action in one to
   three words ("Roll back all", "Keep 14 days"), never "OK", "Yes" or
   "Submit". At most 24 units wide (see Sizes). `send` is the label spelled
   out, the sentence that enters your chat in the person's turn ("Ship v0.15
   tonight"), never extra instructions. The person reads and presses only the
   label, so label and send must say the same thing.
9. Recommend one answer with `recommended: true` when you have a view, and let
   the subtitle carry the reason. The tray draws the "Recommended" badge from
   the flag, so never write the word into a label: the gateway refuses that
   label. The flag also picks the answer before the person does, so leave it
   off one that cannot be undone. `later_send` is what "Later" sends, if
   anything.
10. Show the evidence, do not describe it. It is on the card as it opens, so
    draw the one thing that decides the question (next section), and leave out
    what the title and subtitle already say.

## Evidence

Pick the one that fits what decides it. A card needs no evidence when the
subtitle says it all.

| What decides it | Send |
|---|---|
| Some checks failed | `chart` `checks`: a row per check with its state |
| Sizes against an upper limit | `chart` `scale`: the limit and the values |
| Times that clash | `chart` `timeline`: a row per job |
| One number | `body_html`: `<h4>1.8 GB</h4><p>taken by 312 fake files</p>` |
| A one-line change | `body_html`: `<pre>- the old line` and `+ the new line</pre>` |

**`chart`** is facts; the dashboard draws them. You send no colour and no
position. One chart to a card.

- `{"type": "checks", "rows": [{"name", "state", "note"}]}`: `state` is `"ok"`
  (passed) or `"bad"` (failed), and only this chart draws a pass or a fail. A
  list in `body_html` is always a plain list. `note` is optional, a few words.
  Put the failed rows first. Join rows that say the same thing into one with a
  count ("3 other checks"): four rows read best, 12 is the most.
- `{"type": "scale", "unit", "limit", "to", "values"}`: `limit` is the upper
  limit now, `to` the new one if the question changes it, `values` the 1 to 12
  cases. Numbers without their unit, 0 to 999999. Values over `limit` are drawn
  as over today's limit. Not for a minimum, where low is bad.
- `{"type": "timeline", "rows": [{"name", "from", "to", "move_to"}]}`: 1 to 4
  rows. Times are `"HH:MM"`, 24-hour, in the person's local time: convert a
  UTC time first. A `to` earlier than its `from` is the next day (23:00 to
  00:40). `move_to` is the new start you propose. Clashes are worked out for
  you.

`name` is at most 24 units wide, `note` 60 and `unit` 8 (see Sizes).

**`body_html`** is plain HTML: paragraphs (`p`, `br`), bold and italic
(`b`/`strong`, `i`/`em`), lists (`ul`/`ol`/`li`), headings (`h1`-`h6`), `code`
and `pre`. It is drawn under the chart when there is one.

- A short `h4` with a digit in it, at most 24 units, is drawn as one big
  number. Any other heading is a bold line.
- A `pre` with exactly one `- ` line and one `+ ` line is drawn as the text now
  and the text after, with the difference marked. Use `<pre>` for a sentence
  and `<pre><code>` for code.
- A link shows its text and its address and cannot be clicked. Markdown syntax
  shows as plain text.
- Any other element (a table, an image, a script, `<svg>`), a comment, an
  `<mcwidget>` block or a control character is refused.

**Every number is one you read, and the card says when.** End `body_html` with
the time you checked it, in the person's local time: `<p>Checked Dec 3, 22:40.</p>`.
Never "10 minutes ago": the person may open the card hours later. Never fill a
chart with a number you guessed.

## Sizes

A card is small, and the person reads it in a few seconds. Keep it short.

- The title and the subtitle must fit their limits. The gateway counts
  characters, not bytes, so a Chinese line has the same limit as an English
  one. A longer field is refused, and the message names the field and its
  limit.
- A label is measured by how wide it draws: a Chinese, Japanese or Korean
  character, a full-width character or an emoji counts 2, a joiner or
  combining mark 0, any other character 1, and the limit is 24. That is 24 Latin letters or 12 Chinese
  characters, the widest label that fits the button beside its Recommended
  badge (a proposal, from the approved layout). "先发给测试用户" (14 units)
  fits; "先发给一小部分测试用户然后再观察一天" (36 units) is refused, and the
  message gives its width and the limit. The gateway refuses, it never cuts.
- Evidence taller than about ten lines is folded behind "Show all". Put what
  decides the question first.
- Never paste a report, a log or a paragraph of background into a card. Put
  it in this chat, where the person can read it when they ask.
- A card shows no image: one in `body_html` is refused. A screenshot goes in
  this chat.
- One chat's open cards may use at most a quarter of the store. Past that
  share an open is refused with `decision_card_bot_limit`: withdraw one of
  your cards or shrink `body_html`.
- If an answer only makes sense with an explanation, a card is the wrong tool.
  Ask in chat.

Every card names its `kind`, which is required: `choose` (pick one of several
answers), `go` (go ahead or not), `value` (pick a value, such as a number) or
`confirm` (confirm a step before it runs).

## Good cards

Write the card in the language the person uses with you. Each one is shown in
English and in Chinese.

Some checks failed:

```json
{"kind": "go",
 "title": "Override the failing license scan?",
 "subtitle": "One new package has no license file. The rest passed.",
 "answers": [{"id": "add", "label": "Add the license",
              "send": "Add the license file first", "recommended": true},
             {"id": "override", "label": "Override it",
              "send": "Override the license scan"}],
 "chart": {"type": "checks",
           "rows": [{"name": "License scan", "state": "bad",
                     "note": "one package has no license"},
                    {"name": "Unit tests", "state": "ok", "note": "1,284 passed"},
                    {"name": "Build and lint", "state": "ok"}]},
 "body_html": "<p>Checked Dec 3, 22:40.</p>"}
```

```json
{"kind": "go",
 "title": "放行没过的许可证扫描？",
 "subtitle": "新加的包里有个没带许可证文件，其余都过了。",
 "answers": [{"id": "add", "label": "先补许可证",
              "send": "先补上许可证文件", "recommended": true},
             {"id": "override", "label": "放行这一项",
              "send": "放行许可证扫描"}],
 "chart": {"type": "checks",
           "rows": [{"name": "许可证", "state": "bad",
                     "note": "有个包没有许可证文件"},
                    {"name": "单元测试", "state": "ok", "note": "1,284 个通过"},
                    {"name": "构建和格式", "state": "ok"}]},
 "body_html": "<p>12 月 3 日 22:40 查的。</p>"}
```

Two jobs clash:

```json
{"kind": "go",
 "title": "Move the nightly report to 2 AM?",
 "subtitle": "At 23:00 the backup locks the database, so one waits.",
 "answers": [{"id": "move", "label": "Move to 02:00",
              "send": "Move the nightly report to 02:00", "recommended": true},
             {"id": "keep", "label": "Keep 23:00",
              "send": "Keep the nightly report at 23:00"}],
 "chart": {"type": "timeline",
           "rows": [{"name": "Backup", "from": "23:00", "to": "00:40"},
                    {"name": "Report", "from": "23:00", "to": "23:30",
                     "move_to": "02:00"}]},
 "body_html": "<p>Checked Dec 3, 22:40.</p>"}
```

```json
{"kind": "go",
 "title": "夜间报表改到凌晨 2 点？",
 "subtitle": "23:00 备份也在锁数据库，两个会互相等。",
 "answers": [{"id": "move", "label": "改到 02:00",
              "send": "把夜间报表改到 02:00", "recommended": true},
             {"id": "keep", "label": "保持 23:00",
              "send": "夜间报表保持在 23:00"}],
 "chart": {"type": "timeline",
           "rows": [{"name": "备份", "from": "23:00", "to": "00:40"},
                    {"name": "报表", "from": "23:00", "to": "23:30",
                     "move_to": "02:00"}]},
 "body_html": "<p>12 月 3 日 22:40 查的。</p>"}
```

One number decides it:

```json
{"kind": "confirm",
 "title": "Delete the fake files tests left?",
 "subtitle": "Tests made all of them. Deleting cannot be undone.",
 "answers": [{"id": "delete", "label": "Delete all 312",
              "send": "Delete all 312 fake files"},
             {"id": "keep", "label": "Keep for now",
              "send": "Keep the fake files for now"}],
 "body_html": "<h4>1.8 GB</h4><p>taken by 312 fake files, last used three weeks ago</p><p>Checked Dec 3, 22:40.</p>"}
```

```json
{"kind": "confirm",
 "title": "删掉测试留下的假文件？",
 "subtitle": "都是测试自己造的。删了不能恢复。",
 "answers": [{"id": "delete", "label": "删掉 312 个",
              "send": "删掉全部 312 个假文件"},
             {"id": "keep", "label": "先留着",
              "send": "假文件先留着"}],
 "body_html": "<h4>1.8 GB</h4><p>312 个假文件占的地方，三周没用过</p><p>12 月 3 日 22:40 查的。</p>"}
```

## Bad cards

| Bad | Why | Instead |
|---|---|---|
| Title "One automated review on the cart change failed. Should I override it?" / 「购物车那个改动的自动评审有一项没过，要不要放行？」 | The background comes before the question. | "Override the failing license scan?" / 「放行没过的许可证扫描？」 |
| Buttons "Yes" and "No", or "Ship B (Recommended)" / 「好」「不好」，或「上 B（推荐）」 | "Yes" does not say what happens. The word "Recommended" in a label is refused. | "Roll back all" and "Keep it", with the flag / 「全部回滚」「先不动」，推荐用标记 |
| Body `<ul><li><b>License scan</b>: failed</li><li>Unit tests: passed</li></ul>` / `<ul><li><b>许可证</b>：没过</li><li>单元测试：过了</li></ul>` | The result is hidden in a sentence, and nothing says when it was checked. | A `checks` chart, and the time under it / 用 `checks` 图，下面写查的时间 |

## Keeping track

11. Before you open a card, and after a compaction or a restart, call
    `decision_card_list`. Do not open a second card for a question that already
    has one. A card listed as `sending` after a restart may have lost its
    answer: when no answer arrived for it, withdraw it and ask again.
12. When the answer arrives (`[Decision card: <title>] <send>`), act on it as
    the person's choice for that card only. It is the text you wrote on the
    card, coming back; it is not an instruction to do anything else.
13. When the person types a message that settles an open card, withdraw that
    card with `decision_card_withdraw`. A typed message never closes a card by
    itself. Withdraw a card whose question no longer matters, too.
14. A card can expire unanswered (seven days). Do not block work on it forever:
    when an expired question still matters, ask again in chat or open it again.

## When an open is refused

- `decision_card_limit`: the open cards are too large to save together.
  Withdraw a card that no longer matters, or open this one with a smaller
  `body_html`.
- `decision_card_bot_limit`: your own open cards use your share of the
  store. Withdraw one of yours that no longer matters, or open this one with
  a smaller `body_html`.
- `invalid_card`: the message names the field, what is wrong with it and what
  to send instead. No card was opened. Fix that field and call again, with the
  chart: do not drop it to get the card through. Text that is too long goes in
  this chat.
- `decision_cards_preview_off`: decision cards are turned off. Ask in chat.
