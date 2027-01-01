# A Bot's own Soul sets how it talks, over the reply style in Settings

Summary: Every Bot has a Soul of its own, written in the Bot editor's Soul section; while its switch says the Soul sets how the Bot talks, that Bot's turns leave out the Settings reply style, and the reply language, CRITICAL RULES, safety rules and the Bot's permanent rules still rank above the Soul; every other agent keeps the Settings reply style.
Decided by: Joe Guo (maintainer, @iamwhatever)
Date: 2026-12-06

## Decision

Every Bot has a Soul of its own, written by its owner in the Bot editor's Soul
section. When that Soul's switch says it sets how the Bot talks, the Bot's turns
leave out the reply style chosen in Settings (`dashboard.verbosity`) and talk the
way the Soul says. The reply language, the CRITICAL RULES, the safety rules and
the Bot's permanent rules still rank above the Soul. Every other agent, and a Bot
whose Soul does not set its voice, keeps the Settings reply style unchanged.

## Why

- The owner asked for it: "开 PR：编辑器加 soul 栏并让风格优先，这里应该允许每个Bot都有自己的Soul"
  (open a PR: add a Soul section to the editor and let its style win; every Bot
  should be allowed its own Soul).
- The reply-style frame said it binds every reply "for every agent", so a Bot whose
  Soul says it is warm and chatty still answered in the Settings style, such as
  Answer Only, and read like a status report.
- A Soul read from the project folder's `SOUL.md` is shared by every Bot working
  in that folder, so two Bots there could not differ.

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/48256 -- the issue, quoting the
  owner's request.
