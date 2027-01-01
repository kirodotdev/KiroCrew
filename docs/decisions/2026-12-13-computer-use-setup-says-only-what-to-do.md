# The Computer Use setup card and dialog say only what the user needs to do

Summary: The Computer Use setup card and dialog say only what the user needs to do: a short title for each step and its buttons, with no explanatory text for each button.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-13

## Decision

The Computer Use setup card and dialog say only what the user needs to do: a short title for each step and its buttons, with no explanatory text for each button.

## Why

- The maintainer's direction: "UI界面太多文字了 只需要简单明了的说需要什么就行了 不需要说明性文字给每个按钮" (the screens carry too much text; say simply and clearly what is needed, with no explanatory text for each button).
- A step is a short heading that says what to do, naming the app to turn on where macOS named one, followed by its buttons. One short line more appears only where the person cannot act without it, and a click's answer or a failure stays short. The why lives in the Computer Use guide; the text the agent reads (tool errors, the setup document's reasons) keeps its detail.

## Evidence

- [#51882 (comment)](https://github.com/kirodotdev/KiroCrew/pull/51882#issuecomment-7677209072) -- the maintainer's direction.
