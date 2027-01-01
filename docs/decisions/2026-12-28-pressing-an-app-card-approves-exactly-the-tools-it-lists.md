# Pressing an app card approves exactly the tools it lists

Summary: Pressing the change card that installs, updates or enables an app is the owner's per-tool approval for exactly the tools it lists, in every mode; a tool added or changed later asks again (supersedes the 2026-12-20 pinned-app tools and 2026-12-03 detail-page approval entries in part).
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-28
Supersedes: 2026-12-20-a-pinned-apps-new-or-changed-agent-tools-wait-for-the-owners-approval.md (in part: the per-tool approval can also be given by pressing the change card that installs, updates or enables the app)
Supersedes: 2026-12-03-an-apps-waiting-permissions-are-marked-on-its-library-tile-and-sidebar-row-and-approved-only-on-its-detail-page.md (in part: the change card that installs, updates or enables an app also approves the tools it lists, outside the detail page)

## Decision

When the agent installs, updates or enables an app through a change card, the card lists every agent tool the app will expose and what each may reach, and the owner's press is the per-tool approval for exactly those tools; a tool the app adds or changes later is not covered and asks again. The press is needed in every approval mode: Trust, YOLO and Approve for me never press it. The app's page keeps its own per-tool approval. This holds from the pull request that builds it (tracked in #61005); until then the current behaviour stands.

## Why

- The owner's words: "应用的工具和权限在任何模式下都要你点" (an app's tools and permissions need your click in every mode).
- A separate trip to the app's page after the card would be a second click for the same yes, which the owner ruled out: "不能让用户跑去别的地方跑命令或者点击" (the user must not have to go somewhere else to run a command or click).

## Evidence

- The owner's ruling, restated on the pull request that adds this entry: https://github.com/kirodotdev/KiroCrew/pull/61009#issuecomment-8137384658
- The design: `docs/request-for-change/rfc-agent-self-change.md` (Apps).
