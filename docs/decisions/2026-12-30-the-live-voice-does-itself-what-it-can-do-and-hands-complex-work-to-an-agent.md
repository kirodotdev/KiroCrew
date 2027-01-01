# The live voice does itself what it can do, and hands complex work to an agent

Summary: In the live voice of Ask Kiro Crew, the model that talks with the person does itself what it can do, may call the decision model, and hands complex work to Kiro Crew's agents; its own steps in an app show no approval card, and deleting, sending, paying and pushing code still need a click.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-30

## Decision

In the live voice of Ask Kiro Crew, the model that talks with the person does itself what it can do, may call the decision model, and hands complex work to Kiro Crew's agents; its own steps in an app show no approval card, and deleting, sending, paying and pushing code still need a click.

## Why

- The owner's words, 2026-12-30: "我觉得你现在的方向不对。你把Nova的双工模型当作Speech to Text的东西来做。" (I think your present direction is wrong. You use Nova's duplex model as a speech-to-text thing.) With them came a design: the voice model is a foreground agent that talks with the person, holds a few management tools and hands work to Kiro Crew's agents, which report back; simple actions it does itself, complex work goes to an agent.
- "它能做的就让它做了 这样操作速度快得多， 也让它能调用JEV" (what it can do, let it do; that is much faster; and let it call the decision model).
- On the card the owner was asked on 2026-12-31 whether the live voice shows none when it presses a button or types in an app itself, with deleting, sending, paying and pushing code still left to a click. The answer: "同意" (agreed).
- "Nova 自己聊、自己做、自己派活 优先做" (Nova talks, acts and hands out work by itself: do this first).
- What needs a click was named to the owner when the owner agreed to spoken approval: deleting, sending, paying and pushing code.
- It replaces, for the live voice, the rule that the agent stays the only one that thinks and acts, and the line of `docs/system-specs/modules/computer-use.md` by which the voice only talks and hands out work. What of the screen goes to the voice service was not asked here; https://github.com/kirodotdev/KiroCrew/pull/63380 names it.

## Evidence

- https://github.com/kirodotdev/KiroCrew/pull/62946#issuecomment-8230272608 -- the owner's words, points 1, 2 and 4, and in point 3 what was named for a click. The comment stands under the owner's account and says that the agent that works for the owner recorded it.
- https://github.com/kirodotdev/KiroCrew/pull/63380#issuecomment-8264508397 -- the question about the card and the answer.
- `docs/decisions/2026-12-30-a-spoken-yes-may-approve-an-ordinary-operation.md` -- the entry on point 3.
- https://github.com/kirodotdev/KiroCrew/pull/63380 -- the pull request that builds it.
