---
name: decision-cards
description: "Hand the person one decision as a card in their dashboard and keep working: decision_card opens it, decision_card_list finds your open cards, decision_card_withdraw takes one back. The answer arrives later in your chat as a [Decision card: <title>] message. Never for a tool approval."
triggers: decision card, decision_card, ask the owner to decide, needs your decision, waiting on you to decide, pick one, ship it or not, overnight decisions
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
6. `title`: one question, on one line, with no ids or paths. At most 120
   characters.
7. `subtitle`: at most two short sentences that say what differs between the
   answers. At most 240 characters.
8. `answers`: one to four. `label` is the button: two or three words, at most
   24 units wide (see Sizes). `send` is the label spelled out, the sentence that enters
   your chat in the person's turn ("Ship v0.15 tonight"). It is never "Yes" and
   never extra instructions. The person reads and presses only the label, so
   label and send must say the same thing.
9. Recommend one answer with `recommended: true` when you have a view, and say
   why in the subtitle. The tray draws the "Recommended" badge from the flag,
   so never write the word into a label: the gateway refuses that label.
   `later_send` is what "Later" sends, if anything.
10. `body_html` is optional evidence, behind "Show details": a number, a short
    list, or a diff in `pre`. It takes plain HTML: paragraphs (`p`, `br`), bold
    and italic (`b`/`strong`, `i`/`em`), lists (`ul`/`ol`/`li`), headings
    (`h1`-`h6`, shown as a bold line), `code` and `pre`. A link shows its text
    and its address and cannot be clicked. Markdown syntax shows as plain text.
    Any other element (a table, an image, a script, `<svg>`), a comment, an
    `<mcwidget>` block or a control character is refused.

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
  badge (a proposal, from the approved layout). "部署到测试环境" (14 units)
  fits; "先在测试环境部署然后再观察一天的数据" (36 units) is refused, and the
  message gives its width and the limit. The gateway refuses, it never cuts.
- Never paste a report, a log or a paragraph of background into a card. Put
  it in this chat, where the person can read it when they ask.
- The card draws no picture: an image in `body_html` is refused. A chart or
  a screenshot goes in this chat.
- One chat's open cards may use at most a quarter of the store. Past that
  share an open is refused with `decision_card_bot_limit`: withdraw one of
  your cards or shrink `body_html`.
- If an answer only makes sense with an explanation, a card is the wrong tool.
  Ask in chat.

Every card names its `kind`, which is required: `choose` (pick one of several
answers), `go` (go ahead or not), `value` (pick a value, such as a number) or
`confirm` (confirm a step before it runs).

A good card:

```json
{"kind": "choose",
 "title": "Ship the new landing page?",
 "subtitle": "Both pass the checks. B loads 200 ms faster.",
 "answers": [{"id": "a", "label": "Ship A", "send": "Ship landing page A"},
             {"id": "b", "label": "Ship B", "send": "Ship landing page B",
              "recommended": true}]}
```

A bad card: the subtitle is three paragraphs of test output, and a label
reads "Ship B (Recommended, faster)". The gateway refuses both fields. Move
the test output to this chat, and set the flag instead of writing the word.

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
- `invalid_card`: the message names the field and its limit. Shorten the
  field, put the detail in this chat, and call again.
- `decision_cards_preview_off`: decision cards are turned off. Ask in chat.
