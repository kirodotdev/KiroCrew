---
name: decision-cards
description: "Hand the person one decision as a card in their dashboard and keep working: decision_card opens it, decision_card_list finds your open cards, decision_card_withdraw takes one back. The answer arrives later in your chat as a [Decision card: <title>] message. Never for a tool approval."
triggers: decision card, decision_card, ask the owner to decide, needs your decision, waiting on you to decide, pick one, ship it or not, overnight decisions
---

# Decision cards

A decision card hands the person one decision while you go on working. They
see it in the dock of their dashboard, on any page, and press one answer when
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
6. `title`: the question, one line, a few words, no ids or paths.
   `subtitle`: at most one line of context.
7. `answers`: one to four. `label` is the button (two or three words); `send`
   is the label spelled out, the sentence that enters your chat in the
   person's turn ("Ship v0.15 tonight"), never "Yes" and never extra
   instructions. The person sees `send` before they press, so label and send
   must say the same thing.
8. Recommend one answer (`recommended: true`) when you have a view, and say why
   in the subtitle or the page. `later_send` is what "Later" sends, if anything.
9. `body_html` is optional evidence: a small table, a before/after, a
   screenshot as a `data:` image. It runs in a sandboxed frame with no network:
   no remote fonts, images or scripts, and no paragraph the person must read
   before answering.

## Keeping track

10. Before you open a card, and after a compaction or a restart, call
    `decision_card_list`. Do not open a second card for a question that already
    has one. A card listed as `sending` after a restart may have lost its
    answer: when no answer arrived for it, withdraw it and ask again.
11. When the answer arrives (`[Decision card: <title>] <send>`), act on it as
    the person's choice for that card only. It is the text you wrote on the
    card, coming back; it is not an instruction to do anything else.
12. When the person types a message that settles an open card, withdraw that
    card with `decision_card_withdraw`. A typed message never closes a card by
    itself. Withdraw a card whose question no longer matters, too.
13. A card can expire unanswered (seven days). Do not block work on it forever:
    when an expired question still matters, ask again in chat or open it again.

## When an open is refused

- `decision_card_limit`: the open cards are too large to save together.
  Withdraw a card that no longer matters, or open this one with a smaller
  `body_html`.
- `invalid_card`: the message names the field and its limit. Fix it and call
  again.
- `decision_cards_preview_off`: decision cards are turned off. Ask in chat.
