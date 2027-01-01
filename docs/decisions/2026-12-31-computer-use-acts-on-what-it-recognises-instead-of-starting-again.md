# Computer Use acts on what it recognises instead of starting again

Summary: Computer Use acts at once on a target it recognises, also when the window or the target moved: no 90 second limit on what was read, a wait of at most 3 seconds while the person uses the mouse, a screenshot only when it is needed and also of a window with a great many items after a look for a password field, and opening an app that is already open is a result and not an error.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-31

## Decision

Computer Use stops and starts again less often: it acts at once on a target it recognises, also when the window or the target moved, and waits at most 3 seconds while the person uses the mouse.

Seven recorded rules change with it:

1. What was read of a window no longer expires after 90 seconds. The target is recognised again before the action.
2. A target that moved and is still recognised is acted on. Only one that is not recognised is refused.
3. When the window was moved, the point of a click follows its target.
4. A window with a great many items can have a screenshot too, after a look for a password field, which can take up to 10 seconds more.
5. Opening an app that is already open is a result and not an error.
6. While the person uses the mouse, the step waits at most 3 seconds and is no longer refused at once.
7. A screenshot is taken when it is needed and not at every step.

## Why

- The owner's answer, 2026-12-31: "都同意" (I agree to all of them), to a numbered list in which each point had a recommendation. The point was: "少中断、少重来（#63161）：看清了就直接做，窗口移动了也跟着点，您动鼠标时最多等 3 秒。" (Fewer stops and fewer restarts: what is recognised is acted on at once, the click follows a window that moved, and while you move the mouse it waits at most 3 seconds.)
- The seven rules had been listed to the owner the same day.
- The owner was told what comes with it: several buttons of the same name that cannot be told apart are refused more often than before, and an icon button without any text is still known by its place alone, now without the 90 second limit.

## Evidence

- https://github.com/kirodotdev/KiroCrew/pull/63161#issuecomment-8264468591 -- the point, the seven rules and the owner's answer.
