# The default click may use sky_click as its second step

Summary: On macOS, when a click at a point has no control to press there, the default click method (`auto`) goes on to `sky_click` by itself as its second step; it still never moves the real mouse pointer by itself (`global`).
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-31

## Decision

On macOS, when a click at a point has no control to press there, the default click method (`auto`) goes on to `sky_click` by itself as its second step; it still never moves the real mouse pointer by itself (`global`).

## Why

- The owner's answer, 2026-12-31: "都同意" (I agree to all of them), to a numbered list that held this point: "按位置点击没生效时，自动换第二种点法再试一次。" (When a click at a point has no effect, try once more by itself with the second way to click.)
- What was told with it: `sky_click` uses an interface that Apple does not document, so a click can miss when Apple changes it. It borrows the focus of the target window for about 0.3 seconds; 108 keys typed at the same time in another window all arrived, in order. It is the second step only: first the control at that point is pressed. On the one Mac where it was measured, the documented ways did not arrive in 168 tries and `sky_click` did in all 4.
- It replaces the rule of `docs/system-specs/modules/computer-use.md` and `docs/request-for-change/rfc-computer-use-background-operation.md` that `auto` never resolves to `sky_click`.

## Evidence

- https://github.com/kirodotdev/KiroCrew/pull/63343#issuecomment-8264469016 -- the point as it was put to the owner, the answer, and what was told with it.
