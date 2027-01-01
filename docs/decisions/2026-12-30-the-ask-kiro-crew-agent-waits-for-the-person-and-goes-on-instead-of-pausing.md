# The Ask Kiro Crew agent waits for the person and goes on by itself instead of pausing

Summary: While the person clicks or types in an app Ask Kiro Crew works in, its next action there waits, and goes on by itself after 2 seconds of quiet; a scroll does not make it wait, and only the person's own Pause stays on.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-30

## Decision

While the person clicks or types in an app that Ask Kiro Crew is working in, its next action there waits, and goes on by itself once they have been quiet for 2 seconds; a scroll does not make it wait, and nobody has to press Resume.

## Why

- The owner's answer, 2026-12-30: "同意" (agreed), to a numbered list in which each point had a recommendation. The point was: "你在它用的应用里点一下或滚一下，它就一直暂停，要按 Resume 才继续。我建议：滚动不算；你停手 2 秒后它自动继续；Stop 和 Pause 不变。" (You click or scroll once in an app it uses, and it stays paused until you press Resume. I recommend: a scroll does not count; once you are quiet for 2 seconds it goes on by itself; Stop and Pause do not change.)
- A person who only read along on the page the agent worked on paused the whole request without knowing it.
- How #63180 reads it, which was not asked: an action on another window of that app that takes neither the keys nor the pointer does not wait.
- What stays: Stop and Pause do what they did, and the person's own pause does not end by itself.
- It replaces no entry. The old rule stood in `docs/request-for-change/rfc-computer-use-desktop-agent.md` (section 10, "sets a sticky pause") and `docs/system-specs/modules/computer-use.md`.

## Evidence

- https://github.com/kirodotdev/KiroCrew/pull/63180#issuecomment-8243747009 -- point 1, and the owner's answer. An agent posted it for the owner, as it says itself.
- https://github.com/kirodotdev/KiroCrew/pull/63180 -- the pull request that builds it.
