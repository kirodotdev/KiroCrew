# The agent behind Ask Kiro Crew sees screenshots by default

Summary: The agent behind the Ask Kiro Crew panel gets screenshots of the windows it works in unless the person turned them off; a window where a password field is found gives no picture.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-30

## Decision

The agent behind the Ask Kiro Crew panel gets screenshots of the windows it works in unless the person turned them off, instead of only after they turned them on.

## Why

- The owner's answer, 2026-12-30: "同意" (agreed), to a numbered list in which each point had a recommendation. The point was: "面板默认看不到屏幕截图。有两次 Word 任务就是因此失败，打开后约 10 秒做完。我建议默认给它看；有密码框的窗口照样不截。代价是窗口画面会发给模型。" (By default the panel does not see screenshots. Two Word tasks failed for that reason, and were done in about 10 seconds once they were on. I recommend to let it see them by default; a window with a password field is still not captured. The cost is that pictures of windows are sent to the model.)
- What stays: the look for a password field, and a window where one is found gives no picture. Whoever turned the panel's screenshots off keeps them off.
- On a Mac, for a person who never touched the switch, the pictures begin once Run check in Settings > Computer Use has passed there. No picture is taken without the Screen Recording permission.
- It replaces no entry. The old rule stood in `docs/request-for-change/rfc-computer-use-desktop-agent.md` (settled point 4, "A per-person screenshot switch, off by default").

## Evidence

- https://github.com/kirodotdev/KiroCrew/pull/63180#issuecomment-8243747009 -- point 2, and the owner's answer. An agent posted it for the owner, as it says itself.
- https://github.com/kirodotdev/KiroCrew/pull/63180 -- the pull request that builds it.
