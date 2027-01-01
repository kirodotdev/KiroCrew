# Status views (CI, deploys, tickets, jobs)

Shape: verdict header, stat row, the problem first, everything else, next step.

- The `h1` says the verdict in words ("e2e failed, the merge is blocked"). Put
  it in a `.row.between` with a `.badge` for the overall state. The `.lead`
  says the counts in one line.
- Under the header, a segmented `.progress` (one `span` per item, colored by
  status) gives the whole picture at a glance.
- A `.grid` of three `.card.stat`: passed, failed, running, each value colored
  by status (`.ok-text`, `.danger-text`, `.warn-text`).
- A `.list`: failing rows first (`.list-row.danger`), then running, then
  passed. Each row is a `.status-icon`, a `.grow` with `.title` and `.sub`
  (what happened), and a `.meta` (the duration).
- Put a failure's details (the failing tests, the error line) right under its
  row, in a `.card.danger` or a short nested list, as `code`.
- Durations or sizes worth comparing: a small `barX` chart or `.bars`.
- Close with a `.callout` for the next step. At most one `data-action` button
  that pre-fills the fix request.
- Identifiers (commit, PR, run id) in `.mono`, linked when the URL is known.

```html
<div class="kc">
  <div class="row between">
    <div class="header">
      <div class="eyebrow">PR #1234 · CI</div>
      <h1>e2e failed, the merge is blocked</h1>
      <p class="lead">12 passed, 1 failed, 1 running</p>
    </div>
    <span class="badge danger"><span class="dot"></span>Failed</span>
  </div>
  <div class="progress"><span class="ok" style="flex:12"></span><span class="danger" style="flex:1"></span><span class="warn" style="flex:1"></span></div>
  <div class="grid">
    <div class="card stat"><span class="stat-label">Passed</span><span class="stat-value ok-text">12</span></div>
    <div class="card stat"><span class="stat-label">Failed</span><span class="stat-value danger-text">1</span></div>
    <div class="card stat"><span class="stat-label">Running</span><span class="stat-value warn-text">1</span></div>
  </div>
  <div class="list">
    <div class="list-row danger">
      <span class="status-icon danger"><i data-lucide="x"></i></span>
      <div class="grow"><div class="title">e2e</div><div class="sub">3 tests failed in <code>checkout.spec.ts</code></div></div>
      <span class="meta">12m 10s</span>
    </div>
    <div class="list-row">
      <span class="status-icon warn"><i data-lucide="loader-circle"></i></span>
      <div class="grow"><div class="title">macOS tests</div><div class="sub">running</div></div>
      <span class="meta">4m</span>
    </div>
  </div>
  <div class="callout warn"><i data-lucide="triangle-alert"></i><div><strong>Next</strong> fix the checkout test, then re-run e2e.</div></div>
</div>
```
