---
title: App Store Recommended order draws its score slots instead of fixing a best-8
summary: "Nothing on main. Stacked on [#49220](https://github.com/kirodotdev/KiroCrew/pull/49220), read at `ba32841ff00c`, where `rankByUsage` in `website/src/components/appstore/usageRank.ts` keeps the eight best scores (`ranked.slice(0, kept)`) on every first screen. The implementing PR draws those eight slots by `score ** 8`. Acceptance requested from a maintainer."
status: in-progress
author: zejiangg
created: 2026-12-09
last-audited: 2026-12-09
audited-at: ba32841ff00c
doc-pr: null
implementation-prs: []
tracking-issues: []
supersedes: []
superseded-by: []
---

# RFC: App Store Recommended order draws its score slots instead of fixing a best-8

Status: in progress. The implementation ships in the same pull request as this
document, stacked on the pull request that adds the Recommended order (#49220,
head `ba32841ff00c`). Acceptance is requested from a maintainer.

## Summary

The App Store's Recommended order puts ten apps on the first screen: eight by
usage score, two explore picks. Today the eight are always the eight best
scores, in score order, for every person every day. This RFC fills those eight
slots with a weighted draw instead: each scored app gets weight
`score ** 8`, and eight are drawn without repeats, seeded by the same UTC day
and browser id as the explore picks. A better app still shows up more often
and higher; the same eight no longer hold every slot. The two explore picks,
the order after the first screen, and name order for a search do not change.

## Motivation

`website/src/components/appstore/usageRank.ts` at `ba32841ff00c` sorts by score
and keeps `ranked.slice(0, 8)`. The score (`scripts/build_app_usage_scores.py`)
is a rate, not a size: the share of people with the app turned on who open it,
shrunk toward the catalog-wide rate with a 1,000 person-day prior, times one
minus the uninstall share. A rate does not grow just because an app is shown
more, so the score itself feeds back on exposure only weakly. Two loops remain:

1. **Exposure is all-or-nothing at rank 8.** The published scores for
   2026-12-01..07 put rank 8 at 0.0648 and rank 9 at 0.0635, 2% apart, well
   inside the noise of a 7-day window. Rank 8 is on every first screen; rank 9
   is on 6% of them (only as an explore pick). The cut is sharper than the data.
2. **Data follows exposure, and the prior pulls thin data to the mean.** An app
   that is shown gets installs, so person-days, so a score that can move away
   from the mean. An app that is not shown keeps a thin, mean-shrunk score, so
   it is not shown. A good newcomer climbs only through the two explore slots.

There is no impression telemetry, so the order cannot be corrected for how
often an app was shown.

## Goals

- Spread first-screen exposure across apps whose scores are close, in
  proportion to how close they are.
- Let a good app with thin data reach the first screen sooner.
- Keep the best apps on most first screens.
- Work with the scores already published (one number per app, no counts), and
  with or without a weekly refresh.

## Non-goals

- Changing the score formula or what the catalog publishes.
- Changing the explore share (20%), the seed, the order after the first screen,
  or search order.
- Ranking apps from an added registry.

## Design

In `rankByUsage`, after sorting:

- `kept` score slots (8 of 10) are filled by a draw without repeats over the
  scored apps, each weighted `score ** SCORE_WEIGHT_POWER` with
  `SCORE_WEIGHT_POWER = 8`. It is done as a Gumbel-max sort: each scored app's
  key is `8 * ln(score) + Gumbel noise` from the existing seeded generator,
  and the eight highest keys win, in key order. When fewer than eight apps
  have a score, unscored apps fill the rest by name, as before.
- The explore picks are drawn from every app not drawn above, as before.
- Rows after the first screen are every app not on it, in score order, then
  unscored by name, as before.
- A list of `top` rows or fewer keeps plain score order with no draw, as
  #49220 already does for its explore picks.

Why the power 8: the weight ratio of two apps is `(s1 / s2) ** 8`, so the
draw depends only on how many times better one score is than another, not on
the score's scale. An app 10% better is drawn about 2.1 times as often; 2%
better, about 1.2 times. With today's scores the best app is on 94% of first
screens, rank 8 on 35%, rank 9 on 32%.

## Evidence: four weeks, before and after

`website/scripts/simulate-app-store-rank.mjs` runs the real `usageRank.ts` at
`ba32841ff00c` (before) and in the working tree (after) on the published
`usage-scores.json` for 2026-12-01..07. Run:
`node website/scripts/simulate-app-store-rank.mjs --scores <usage-scores.json>`.

**Scores held still** (no refresh, today's state). Share of 28 days x 400
browsers on which each app is on the first screen:

| score rank | app | score | before | after |
|---|---|---|---|---|
| 1 | agent-worlds | 0.0839 | 100% | 94% |
| 2 | crew-companion | 0.0804 | 100% | 88% |
| 3 | mochi | 0.0789 | 100% | 84% |
| 4 | ops-mission-control | 0.0747 | 100% | 71% |
| 5 | aidlc-studio | 0.0738 | 100% | 67% |
| 6 | meetings | 0.0728 | 100% | 63% |
| 7 | agent-dashboard | 0.0704 | 100% | 54% |
| 8 | crew-manager | 0.0648 | 100% | 35% |
| 9 | endless-worlds | 0.0635 | 6% | 32% |
| 10 | design-tweak | 0.0629 | 7% | 30% |
| 12 | usage-lens | 0.0603 | 6% | 23% |
| 16 | workflow-lens | 0.0595 | 6% | 22% |
| 24 | html-studio | 0.0527 | 6% | 12% |
| 36 | papyrus | 0.033 | 6% | 7% |
| - | an app with no score | - | 6% | 6% |

**Weekly refresh, with feedback.** A model, not a forecast: each app's true
open rate is its published score; one extra app, `new-gem`, is better than all
(0.09) but starts at the mean score; a row at position p gets `1 / log2(p + 2)`
of a view; each week an app gets 100 person-days on its own plus 30,000 split
by its share of views, and its new score is the script's shrunk open rate.
Medians over 20 runs; the top-10 column is run 1.

Before (fixed best-8):

| week | views on the week-0 best 8 | apps with >= 2% of views | new-gem score rank | top 10 by score |
|---|---|---|---|---|
| 1 | 83% | 8 | 20 | agent-worlds, crew-companion, mochi, ops-mission-control, aidlc-studio, meetings, agent-dashboard, crew-manager, endless-worlds, design-tweak |
| 2 | 76% | 8 | 8 | agent-worlds, crew-companion, mochi, ops-mission-control, agent-dashboard, aidlc-studio, meetings, crew-manager, new-gem, mood-music |
| 3 | 67% | 8 | 2 | agent-worlds, crew-companion, mochi, meetings, agent-dashboard, aidlc-studio, crew-manager, new-gem, launchdarkly, ops-mission-control |
| 4 | 60% | 8 | 1 | new-gem, agent-worlds, crew-companion, meetings, mochi, agent-dashboard, dynatrace, aidlc-studio, multiplex, todo-txt |

After (drawn score slots):

| week | views on the week-0 best 8 | apps with >= 2% of views | new-gem score rank | top 10 by score |
|---|---|---|---|---|
| 1 | 60% | 15 | 20 | agent-worlds, crew-companion, mochi, ops-mission-control, aidlc-studio, meetings, agent-dashboard, crew-manager, endless-worlds, design-tweak |
| 2 | 47% | 16 | 5 | agent-worlds, crew-companion, mochi, ops-mission-control, new-gem, agent-dashboard, aidlc-studio, meetings, crew-manager, mood-music |
| 3 | 43% | 17 | 2 | agent-worlds, crew-companion, new-gem, mochi, meetings, agent-dashboard, launchdarkly, crew-manager, aidlc-studio, todo-txt |
| 4 | 42% | 16 | 1 | new-gem, agent-worlds, crew-companion, mochi, meetings, agent-dashboard, ops-mission-control, dynatrace, multiplex, todo-txt |

Read: the week-0 best 8 take 60% of views from day one instead of 83%, about
twice as many apps get a real share of views, and the better newcomer reaches
the score top 5 a week earlier. In this model the score is a rate, so the
leaders do not lock in forever even before; the change makes the spread happen
in days rather than weeks, and it works with no refresh at all.

## Migration plan

One phase, this pull request. Exit criteria (`usageRank.test.ts`): over 2,000
seeds, all eight score slots are scored apps; the best app is drawn more often
than rank 8, rank 8 more than rank 16; rank 9 wins a score slot on more than
10% of seeds and rank 8 on less than 90%; an app with 40 times every other
score is first for every seed; the explore share, the tail order, the
too-few-scored fallback and the no-score name order hold.

## Backward compatibility

Client only. No wire, catalog or storage change. The seed is the one the
explore picks already use, so the first screen still holds still for a day in
one browser.

## Security considerations

None new. The draw reads only the published per-app scores and the local seed;
nothing is sent.

## Alternatives considered

- **Exposure- or position-aware normalisation** (divide by how often an app
  was shown, or weight clicks by position). Rejected: Kiro Crew records no App
  Store impressions, so there is nothing to divide by. Adding that telemetry is
  a larger change than the problem.
- **Time decay.** Rejected as a no-op: the score already reads only the last
  7 days, so old usage already falls out.
- **UCB or Thompson sampling in the score script** (an optimistic score, or a
  posterior draw, for apps with thin data). Rejected for now: it needs each
  app's sample size, which the catalog must not publish, so it can only run in
  `scripts/build_app_usage_scores.py`; there it becomes one number for
  everyone for a whole week, and with no scheduled refresh a boosted app would
  stay boosted indefinitely. Worth revisiting once a weekly refresh exists.
- **Uniform rotation of the top K** (e.g. eight of the best 16 at random).
  Rejected: it treats rank 1 and rank 16 alike and adds a second number (K)
  with a hard edge at K + 1, the same cliff it set out to remove.
- **More explore slots.** Rejected: explore picks are uniform over every other
  app, so they spend exposure on the worst apps as readily as on rank 9; the
  20% share stays as it is.

## Open questions

- Is 8 the right power? Higher keeps today's leaders on more screens (16: the
  best app on 100%, rank 9 on 26%); lower spreads more (4: the best app on
  67%). It is one constant, `SCORE_WEIGHT_POWER`.
