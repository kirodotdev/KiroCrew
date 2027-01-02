# A frame that cannot be checked is left blank in a browser screenshot, and the screenshot is taken

Summary: A frame of a page that cannot be checked for a password or another secret is left blank in the agent's browser screenshot, instead of the whole screenshot being refused; the checks of the secret fields that are seen are unchanged.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-31

## Decision

When a page holds a frame that Kiro Crew cannot check for a password or another secret (a video, a map, an ad or a sign-in widget of another site), the agent's screenshot of the page is taken with that frame left blank, instead of being refused as a whole.

## Why

- The owner's answer, 2026-12-31: "都同意" (I agree to all of them), to a list whose point on the browser ends: "截图里检查不了的部分留白，不再整张拒绝" (the parts of a screenshot that cannot be checked are left blank, and the whole picture is no longer refused).
- The owner on such rules in general, 2026-12-30: "我们不需要这么多人为的workflow去阻碍用户流畅体验" (we do not need so many artificial workflows that get in the way of a smooth experience).
- One frame of another site was enough to refuse the picture of the whole page, and many pages have one.
- No picture of the frame leaves the computer either way. What the agent loses is the frame alone, not the page around it.
- What stays: the checks of the secret fields that Kiro Crew does see are unchanged, so a password or code field that holds a value, or whose value cannot be read, still refuses the screenshot, and so does a frame for which it is not certain that it comes out blank. Typing into a frame that cannot be checked stays refused. No entry is replaced, since the old rule stood only in `docs/system-specs/modules/browser.md`.

## Evidence

- https://github.com/kirodotdev/KiroCrew/pull/63328#issuecomment-8264470581 -- the point, the owner's answer, and what was told with it: a frame that cannot be checked is left blank, and the screenshot itself is no longer refused. An agent posted it for the owner, as it says itself.
- https://github.com/kirodotdev/KiroCrew/pull/63420 -- the pull request that builds it.
