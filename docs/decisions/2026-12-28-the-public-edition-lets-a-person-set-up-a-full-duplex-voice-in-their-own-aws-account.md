# The public edition lets a person set up a full-duplex voice in their own AWS account

Summary: The public edition can let a person set up a full-duplex voice for Ask Kiro Crew on their own AWS, and giving an AWS profile is enough (replaces the RFC line of 2026-12-23, "builds the interface and no backend").
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-28

## Decision

The public edition can let a person set up a full-duplex voice for Ask Kiro Crew on their own AWS, and giving an AWS profile is enough. This replaces one line of 2026-12-23 in `docs/request-for-change/rfc-computer-use-ask-app.md`, which has no entry here: "builds the interface and no backend".

## Why

- The owner's words: "我觉得公开版可以让用户配置自己的aws full duplex? 传入aws profile就行了" (the public edition can let people set up a full-duplex voice on their own AWS; giving an AWS profile is enough).
- The owner listened to samples of the Chinese voice and accepted it: "行" (fine), and then said to build it: "开做吧" (start building).

## Evidence

- The owner's decision, on the pull request that adds this entry: https://github.com/kirodotdev/KiroCrew/pull/61943#issuecomment-8174904031
- The design: `docs/request-for-change/rfc-computer-use-ask-app.md` (Owner decisions, and D.10).
