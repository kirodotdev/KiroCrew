---
title: "System metrics card: show Kiro Crew's own share of memory"
summary: "Nothing built; answers part of [#27355](https://github.com/kirodotdev/KiroCrew/issues/27355). Verified at `86efecfa2f`: the top-bar `MetricsCard` (`website/src/shell/topbar/metricsReadout.tsx`) shows machine CPU, MEM and DSK only; this proposes a Kiro memory total plus one line per part under MEM, read from `/api/sessions/memory` when the card opens, with no backend change."
status: draft
author: l3aki
created: 2026-12-19
last-audited: 2026-12-19
audited-at: 86efecfa2f
doc-pr: null
implementation-prs: []
tracking-issues: [27355]
supersedes: []
superseded-by: []
---

# RFC: System metrics card, Kiro Crew's own share of memory

**Status:** `draft`. Nothing here is built; this document changes no code. Measured against main `86efecfa2f`. Answers part of [#27355](https://github.com/kirodotdev/KiroCrew/issues/27355) (`tier:T3`, parked). Only the first item of that issue's "Proposed behaviour" is in scope here (section 4 lists the rest as out of scope).

## 1. Summary

The top-bar System metrics card shows machine-wide CPU, MEM and DSK. When MEM is high, the card cannot say how much of it is Kiro Crew, or which part. This RFC adds, under MEM, one **Kiro** total and one line per part (sessions, warm pool, other agents, MCP gateway, gateway, gateway helpers, desktop), the same parts the System page's Sessions tab already breaks memory into. The card fetches them when it opens and does not poll. No backend change, no new setting, no new route. The three machine rows keep their meaning.

CPU and disk are not covered (section 4).

## 2. Motivation

### Current state (at `86efecfa2f`)

- **The card.** `MetricsCard` in `website/src/shell/topbar/metricsReadout.tsx` renders `CPU`, `MEM` and `DSK` rows, then the machine name, OS and core count. Its data is one query, `['system-metrics']`, from `api.system()` (`GET /api/system`, `_collect_system_metrics` in `src/kiro_crew/dashboard/handlers_system.py`), refetched every 30 s while the card or readout is open and every 60 s otherwise. The frame mapper keeps `mem_used_gb`, `mem_total_gb`, `cpu_pct`, the disk fields, the resource posture and the subagent cap. It drops `proc_mem_mb` and `proc_cpu_pct`.
- **What `/api/system` knows about Kiro.** `proc_mem_mb` and `proc_cpu_pct` describe the gateway process alone. The agent runtimes (one `kiro-cli` plus its MCP servers per session or subagent, see #23484), the MCP gateway daemon, app backends and the desktop shell are not in them.
- **Where the whole figure already exists.** `GET /api/sessions/memory` (`api_sessions_memory`, `src/kiro_crew/dashboard/handlers/sessions_parts/memory_route.py`) feeds the System page, Sessions tab (`website/src/pages/system/SessionsTab.tsx`, polled every 5 s). Its `totals.breakdown` is "everything the product runs on this host" (`src/kiro_crew/dashboard/memory_breakdown.py`): `sessions`, `warm_pool`, `other_agents`, `mcp_gateway`, `gateway`, `gateway_helpers` and `desktop`, each process counted once, with `total_mb`, `host_pct` and a `partial` flag. On macOS each process is read as `phys_footprint`, the figure Activity Monitor shows, so the total is comparable with the OS's own figure for the app.
- **Who may read it.** `/api/sessions/memory` is an owner surface (`guard_owner_surface_routes`). The top bar is the owner's dashboard, and the route is already allowed through the Instances pane (`instance_pane_allow_data.py`), so an embedded instance's card reads its own gateway.

### Problem

The reporter's top bar (#27355) turns orange on high MEM, and the only way to learn whether Kiro Crew is the cause is Activity Monitor. The data to answer it is already computed, one page away from where the question comes up. Memory is the resource that runs short for Kiro Crew, which is why this RFC covers memory only.

## 3. Goals

- On the System metrics card, a person sees Kiro Crew's memory next to the machine's, in total and per part.
- The Kiro MEM figure matches the Sessions tab's total, so the two never disagree.
- A closed card costs nothing extra.

## 4. Non-goals

- A CPU share. The author's decision: memory is the bottleneck for Kiro Crew, so CPU is left out. It would also need new backend work, since CPU exists today only per session and task row and not per part.
- A DSK share. Nothing here measures Kiro Crew's disk use (scratch, session logs, memory stores). A separate document, if wanted.
- Per-session rows, Close or Stop actions, or a link from the card to the System page. The Sessions tab has the per-session list today.
- The issue's other proposals: the plug icon, the "Tight" and "cap: 32" wording, per-session token use. They are separate changes.
- Any change to the three machine rows, their colours, or `/api/system`.

## 5. Design

### 5.1 What the card shows

Under the MEM row, a **Kiro** line with the total, then one indented line per part, in the card's existing mono style. Parts the gateway reports no processes for are left out (`memory_breakdown.build` already skips an empty part).

```
CPU                          19%
MEM             9.5/16GB     59%
  Kiro           2.8GB       18%
    Sessions     1.9GB       12%
    MCP gateway  0.4GB        3%
    Gateway      0.3GB        2%
    Desktop      0.2GB        1%
DSK          288/460GB       63%
```

The numbers above are layout only, not measurements.

- **Labels.** The part names the Sessions tab already uses (`categoryText` in `website/src/pages/system/MemoryBreakdown.tsx`, `pages.sessionsTab.breakdown_*` strings), so the two views name each part the same way. A part id the client does not know is shown by its id, as there.
- **Values.** Each part's `mb` from `totals.breakdown.categories`, the total from `total_mb`, and the total's percentage from `host_pct`. Part percentages are the part's `mb` over the machine's memory the card already holds (`mem_total_gb`). Same `fmtUnit`, `fmtPercent` and `metricColor` as the machine rows.
- **Unknown.** A part with `mb: null` shows a dash. If `breakdown.partial` is true (Windows leaves `gateway_helpers` and `desktop` unmeasured), the total reads `>= 2.8GB`. If the payload has no `breakdown` (an older gateway, or the breakdown could not be taken), the Kiro lines are not drawn.
- **No floor, no collapse.** The Kiro lines are always shown. The author's decision: Kiro's share is never small enough to hide. The card grows by the Kiro total plus the parts that have processes, usually four to six lines.

### 5.2 When it is fetched

A second query, key `['sessionsMemory']`, the key the Sessions tab already uses, so both views share one cache entry. It is `enabled` only while the card is open (`metricsCardOpen` or `metricsPopoverOpen`). It has no polling interval and a short `staleTime`, so a hover that opens the card twice within seconds does not fetch twice. A closed card, and the inline readout alone, add no request. The author's decision: fetch on open, nobody opens the card and waits on it.

### 5.3 Backend

None. `totals.breakdown` and its per-part `mb` are on main and typed in `website/src/api/client/sessions.ts`.

### 5.4 Tests

`website/src/test/App.metricsPopover.test.tsx` already covers the card. The implementing PR adds: rows render from a fixture, one line per reported part and none for an absent one, a dash for `mb: null`, `>=` on `partial`, no Kiro lines without `breakdown`, no request while the card is closed, one request per open, and the shared cache key.

## 6. Risks and rollback

- **Sampling cost is not measured here.** The sampler walks the host process table (`proc`, `breakdown` phases). Its payload reports `timings_ms` per phase and in total. The implementing PR reports those figures on the author's machine with the card open. This design makes one request per open and none after, against the System page's one every 5 s.
- **RSS is an upper bound** on Linux (`rss_is_upper_bound` is always true in the payload). The Kiro lines inherit that. A tooltip says "upper bound" there.
- **Two measuring methods on one card.** The machine MEM row and the Kiro lines can come from different probes (the machine row from `/api/system`, the Kiro lines from `phys_footprint` on macOS). A Kiro figure slightly above its share of the machine row is possible. The tooltip says where each number comes from.
- **Rollback.** One component. A revert removes it.

## 7. Alternatives considered

- **Use `proc_mem_mb` from `/api/system`.** No new request, but it is the gateway process alone, which is the smallest part of Kiro Crew's footprint when sessions are open (#23484 measured about 0.55 GB per runtime). It would answer the question with a number that is too low.
- **A new backend route for the card.** Another sampler to maintain beside one that already exists, and two numbers for the same thing.
- **A link only.** A "see Sessions" link with no numbers. Cheapest, but the person still has to leave the page to learn whether it matters.

## 8. Decisions and open questions

Decided by the author, 2026-12-19: memory only, no CPU; show every part separately; no hiding floor and no collapse; fetch on open, not on a poll; no link to the System page.

Open: none from the author. A maintainer may ask for any of the above to change.
