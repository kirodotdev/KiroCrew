# Out-of-date Dashboard fields leave Feature previews and are on by default

Summary: Marking a Bot's out-of-date Dashboard fields and waking it to rewrite them leave Feature previews and are on by default with no switch (a stored `dashboard_stale_fields` switch is ignored; supersedes the 2026-12-20 entry in part: the preview and its card).
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-21
Supersedes: 2026-12-20-one-out-of-date-fields-preview-marks-the-fields-and-wakes-the-bot.md (in part: the Feature Preview and its card)

## Decision

Marking a Bot's out-of-date Dashboard fields and waking the Bot with a short turn to
rewrite them leave Settings > Developer > Feature previews and are on by default:
there is no switch, and a stored `dashboard_stale_fields` switch is ignored. The mark
and the wake stay one feature with the limits of the 2026-12-20 entry.

## Why

- The maintainer ruled on 2026-12-21 that this is a default feature and does not
  belong in Feature previews.

## Evidence

- https://github.com/kirodotdev/KiroCrew/pull/56603#issuecomment-7916563018 -- the
  maintainer's ruling, restated on the pull request that adds this entry.
- https://github.com/kirodotdev/KiroCrew/issues/56575 -- the issue, quoting the
  maintainer's ruling: "这个不应该默认功能吗 不应该在 preview 里啊" (this should be a
  default feature, it should not be in preview).
