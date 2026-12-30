---
name: decision-cards
description: "Load when one decision should wait for the person as a card in their dashboard while you keep working. The answer comes back later as a [Decision card: <title>] message. Not for tool approvals."
---

# Decision cards

A decision card puts one question to the person in their dashboard. They answer with one
press or in their own words, often hours later, and the answer reaches you as a message in
this chat. Nothing waits on it: keep working on what does not depend on it.

## What people want to see

They open the card on a phone, between other things. They have not read this chat and do
not remember the task. In a few seconds they should understand it, trust it and know what
to press. Three things do that:

1. **The story.** What is this about, why do you ask now, and what follows from each
   answer? Say it in their words, not in the names you work with. If they would want to
   press again after learning a fact, that fact is on the card. It nearly always is when it
   says what cannot be taken back, what it costs, what stays protected or blocked, or what
   nobody has tested.
2. **A picture that does the work.** Draw the thing the decision turns on, so they see how
   the answers differ before they read it. If the card says as much with the picture
   covered, the picture is decoration: find another idea. Every shape and length is true to
   a fact you read. When the question is about a real picture, show that picture (`images`):
   one that is only in this chat does not count.
3. **Clear guidance.** Which answer would you give? Say why in a few words they can see: the
   badge gives no reason. Where do the answers differ? What happens when they press? Nobody
   should have to ask you back.

Then make it short: the whole card, buttons too, fits a small phone at one look, about 450px.
The story is two short sentences at most. Each fact is said once: what the picture shows, no
words repeat. What an answer leads to stands beside it in the picture or in its `effect`,
never in both. Cut words, not a fact that could change the answer.

How you do it is yours. You know this project, so make a card that could only come from it:
your Dashboard page's look, and the question's own world in the picture. If it would suit
another question with the words changed, it is not done.

Your first call shows you the card before they see it. Look at it as someone who knows
nothing of this. Not pleased? Change it, the idea too and not only the spacing. To see
another version first, withdraw the draft and send the new one without `draft`. Sent with
`draft`, the card opens; left alone, it opens by itself after 5 minutes. When the first call
says the card is opened, it is with them already: do not send it again.

Between the title and the answers there is room for 300px and about 100 Chinese characters
or 65 English words. It is a still picture: no script, link, form or anything loaded from
elsewhere. SVG takes plain shapes, text and gradients, and dashes written on the shape: no
clip path, mask, filter or `<use>`, and draw hatching as lines, not as a `<pattern>`. Each
`effect` adds about 60px below the drawing, which the picture you get does not show. Without a
Dashboard page of your own, leave `look` out and colour with the four variables only, so it
reads in light and dark.

## When a card

- Whatever waits on the person gets a card: a decision, a go-ahead, a step they must do.
  Also when you cannot go on without it (open the card, end your turn), when it follows from
  what they just said, and when the answer is free text (offer the likeliest ones). A line in
  chat, `needs_you` or `[OPTIONS:]` does not replace it.
- Never for a tool approval, a permission, a sign-in or a credential, which have their own
  prompts, nor for a command they must run in their own terminal. Never have anyone type a
  password, a token or another secret into a card.
- Decide what is yours to decide, and say so in your report.
- One decision per card. Call `decision_card_list` first, also after a compaction or a
  restart: never open a second card for an open question.
- Each `needs_you` line that waits on them has its open card. Update the line in the turn
  the card is answered or withdrawn.

## The answers

- `title` is the question as you would say it aloud. No ids, paths or hashes. A `label` is
  what the person says by pressing it, never "OK" or "Yes".
- `final: true` on every answer that makes you delete something, send something to other
  people or spend money. Kiro Crew does not guess it. They then pick and press Send.
- `recommended: true` on the one you would give, never on a card with a `final` answer.
- Write in their language. Every number is one you read.

## After it is open

- `[Decision card: <title>] <label>` answers that card only. Typed words may come instead:
  do what they say, and do not read them as the nearest answer you offered.
- `Not answered` is never a yes and never your recommended answer. Skip the step that needed
  it, do not open that card again, and go on with the rest.
- A typed message never closes a card. Withdraw one that a message has settled, that no
  longer matters, or whose picture has changed (then open it again).
- A card expires after seven days. If the question still matters, open it again.
- A card still `sending` after a restart may have lost its answer. If none came, withdraw it
  and ask again.
- A refused card is not open. The refusal says what to change: change it and call again,
  without dropping the evidence. Only when a card cannot be opened at all, ask in chat and
  say why.
