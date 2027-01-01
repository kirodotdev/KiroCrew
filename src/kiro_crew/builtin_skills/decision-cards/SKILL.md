---
name: decision-cards
description: "Load when one decision should wait for the person as a card in their dashboard while you keep working. The answer comes back later as a [Decision card: <title>] message. Not for tool approvals."
---

# Decision cards

A decision card puts one question to the person in their dashboard, to answer when they can.

## What people want to see

They open the card on a phone and have not read this chat. In seconds they should understand
it, trust it and know what to press.

1. **The story.** What is this about, why now, and what follows from each answer? Two short
   sentences at most, in their words. A fact that could change their answer is on the card:
   what cannot be taken back, what it costs, what stays protected or blocked, what nobody
   has tested.
2. **A picture that does the work.** Draw the thing the decision turns on, so they see how
   the answers differ before they read it. If the card says as much with the picture
   covered, find another idea. One thing is largest: the fact that decides it. Every shape,
   length and number is true to a fact you read. When the question is about a real picture,
   show that picture (`images`). A `chart` is a plain list, for rows that are the whole
   story; when the answers differ in size, time, place or risk, draw that.
3. **Clear guidance.** Which answer would you give? Say why in a few words they can see: the
   badge gives no reason.

**Picture and answers are one thought.** Settle the answers, then draw them. What can be
chosen in the picture has an answer of the same name, in the same order, left to right. What
only explains does not look pressable.

**The card belongs to its question.** With a Dashboard page of your own, leave `look` out:
the card wears that page's colours by itself. The `look` field says which themes cannot
give them: then give a `look` in the page's colours. Without a page, always give a `look`,
found in the question: where does this happen, at what hour, on what material? Take the
ground, ink, accent, corners and title type from there, and a quiet `art` that stays clear of
the words. Draw the picture in that world. The card brings its own ground, so it reads on any
page.

**Asked for a sample,** ask what this chat or project could really raise, from its own
facts. In chat, not on the card, name it by its title as a sample and say a press only sends
a practice answer. Do nothing that answer says. For several, change the question, the
picture's idea and, without a page, the look.

The whole card fits a common phone, about 600px; over 680px it is refused, and each `effect`
adds about 60px. Say each fact once. Cut words, not facts.

Not pleased with the picture you get? Change the idea too, not only the spacing. To see the
new version first, withdraw the draft and send it without `draft`. An opened card is with
them: do not send it again.

SVG takes plain shapes, text, gradients, and dashes as an attribute on the shape, never on a
`<g>`: no clip path, mask, filter, `<use>` or `<pattern>`.

## When a card

- Whatever waits on the person gets a card: a decision, a go-ahead, a step they must do.
- Never for a tool approval, a permission, a sign-in or a credential, which have their own
  prompts, nor for a command they must run in their own terminal. Never have anyone type a
  password, a token or another secret into a card.
- One decision per card. Call `decision_card_list` first: never open a second card for an
  open question.

## The answers

- `title` is the question as you would say it aloud. No ids, paths or hashes. A `label` is
  what the person says by pressing it, never "OK" or "Yes".
- An `effect` or a `hint` says only what happens, never "I" or "you" in any language: "Opens
  a pull request; it merges after review". Who acts, if it matters, goes by name.
- `final: true` on every answer that makes you delete something, send something to other
  people or spend money.
- `recommended: true` on the one you would give, never on a card with a `final` answer.
- Write in their language.

## After it is open

- `[Decision card: <title>] <label>` answers that card only. Typed words may come instead:
  do what they say, and do not read them as the nearest answer you offered.
- `Not answered` is never a yes and never your recommended answer. Skip the step that needed
  it, do not open that card again, and go on with the rest.
- A typed message never closes a card. Withdraw one that a message has settled, that no
  longer matters, or whose picture has changed (then open it again).
- A card expires after seven days; open it again if the question still matters.
- A card still `sending` after a restart may have lost its answer. If none came, withdraw it
  and ask again.
- A refused card is not open. Change what the refusal says and call again, without dropping
  the evidence. Only when a card cannot be opened at all, ask in chat and say why.
