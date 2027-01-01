# The quick path of Ask Kiro Crew judges the control it would press, not the words of the request

Summary: A request to the Ask Kiro Crew agent may take the quick path whatever words it holds: the closed list of words is held against the control that would be pressed, not against the request, and a control that sends or deletes still stops the quick path.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-30

## Decision

A request to the Ask Kiro Crew agent may take the quick path whatever words it holds: the closed list of words is held against the control that would be pressed, not against the request, and a control that sends or deletes still stops the quick path.

## Why

- The owner's answer, 2026-12-30: "同意" (agreed), to a numbered list in which each point had a recommendation. The point was: "请求里只要有“发送”“删除”“回复”这类词，就不走 1 秒的快速通道。词表有 529 个。我建议不看你说了什么词，只看它真正要按的按钮，按钮本身是发送或删除才停。" (A request with words such as "send", "delete" or "reply" does not take the one-second quick path. The list has 529 words. I recommend: do not look at the words you said, only at the button it would really press; stop only when the button itself sends or deletes.)
- A word in a request says little about what a step does: "open the reply from Ana" sends nothing, and a request without any such word can still come to a Send button.
- What stays: the quick path presses no control whose name says that it sends, deletes, buys, signs in or only answers a question, nor one that the decision model does not clearly call undoable. It never works in a terminal or in the apps on its closed list, such as System Settings, Passwords and the App Store.
- Not part of this decision: who goes on after the quick path stopped.
- It replaces no entry. The old rule stood in `docs/request-for-change/rfc-computer-use-desktop-agent.md` (section 8, "As built": "A request that names such an act does not start a run").

## Evidence

- https://github.com/kirodotdev/KiroCrew/pull/63180#issuecomment-8243747009 -- point 3, and the owner's answer. An agent posted it for the owner, as it says itself.
- https://github.com/kirodotdev/KiroCrew/pull/63180 -- the pull request that builds it.
