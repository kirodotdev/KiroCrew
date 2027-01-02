# The worker grill and worker guidance graduate from Feature previews and are on by default

Summary: The worker grill and worker guidance for conductor chats leave Feature previews and are on by default wherever conductor mode is offered, with no switch (a stored switch is ignored); the pinned `conductor_worker_guidance_desc` copy and the doc link move unchanged to the worker guidance popover.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-20

## Decision

The worker grill (`worker_grill`) and worker guidance for conductor chats
(`conductor_worker_guidance`) leave Settings > Developer > Feature previews and are on
by default wherever conductor mode is offered: there is no switch for either, and a
stored switch for either is ignored. A conductor's dashboard turn always carries the
offer to let workers grill a costly choice, and a conductor mode chat always reads
`conductor.md` and the `workers/` guidance files and takes `work_dispatch(guidance=)`.

## Why

- The maintainer ruled on 2026-12-20 that both features ship on by default.
- The ruling does not name the LTS edition. Both features are part of conductor mode,
  which the LTS edition does not offer
  (2026-11-14-conductor-mode-graduates-from-feature-previews.md), so they stay off there.
  That follows from the 2026-11-14 entry and is not a new ruling.
- The pinned description `pages.developer.featurePreviewsTab.conductor_worker_guidance_desc`
  (2026-12-17-copy-that-names-the-data-folder-says-kiro-crew-is-its-default.md) keeps its
  key and its words in every language. It moves, with the link to
  `conductor-rules-and-worker-guidance.md`, from the removed Settings row to the worker
  guidance popover, which already lists the same folders and `conductor.md` files, so the
  2026-12-17 entry is unchanged.

## Evidence

- https://github.com/kirodotdev/KiroCrew/pull/56407#issuecomment-7900403622 -- the
  maintainer's ruling, quoted on the pull request that adds this entry.
- https://github.com/kirodotdev/KiroCrew/issues/56367 -- the issue, opened by the
  maintainer, quoting the ruling: "17+18 我觉得可以放出来默认打开了" (17 is the worker
  grill, 18 is worker guidance for conductor chats).
