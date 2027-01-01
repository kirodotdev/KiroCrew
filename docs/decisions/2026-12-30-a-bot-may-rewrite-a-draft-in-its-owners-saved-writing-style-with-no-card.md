# A Bot may rewrite a draft in its owner's saved writing style, with no approval card, and three points of it are accepted

Summary: A Bot may rewrite a draft in its owner's saved writing style with no approval card. Accepted with it: the note and each draft can go to another company's model, nothing checks names, numbers and links in the result, and the saved note is the owner's alone (supersedes, in part, the 2026-12-26 entry on a teammate's rights).
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-30
Supersedes: 2026-12-26-a-teammate-has-the-owners-rights-except-security-settings-and-destroying-work-for-good.md (in part: a Bot's saved writing style is a third thing that stays the owner's, because it is the owner's private text; the two kinds of action named there are unchanged)

## Decision

A Bot's owner may save a writing style, and the Bot may then have a draft rewritten in it with no approval card. The rewrite uses no tools, sends nothing by itself, works only in the Bot's own chat with its owner, and is off while the Crew is shared.

These three points are part of the decision:

1. The style note, up to three example lines and each draft go to the model of the background harness, which can be another company than the one that serves the chat.
2. The rewritten text sounds like the owner, and nothing checks that names, numbers and links are still right. On Trust, the Bot can send it with its usual tools and no card, as it can any text today.
3. The saved note belongs to the owner alone. A Shared Crew teammate neither reads nor changes it. It is private text.

## Why

- The owner was asked whether the feature should be built and answered: "要做，改写不弹卡片" (build it, and the rewrite shows no card).
- The owner was then shown the three points above and answered: "三点都接受，审完全绿就合并" (I accept all three; merge it once it is reviewed and green).

## Evidence

- [#54654](https://github.com/kirodotdev/KiroCrew/pull/54654) -- the pull request that builds it. The owner's answers are restated in [this comment](https://github.com/kirodotdev/KiroCrew/pull/63009#issuecomment-8234734280). An AI agent posted that comment from the owner's account with their permission; the owner did not type it.
