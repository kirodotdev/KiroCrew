---
title: Bot Dashboard pages bigger than one tool call, and a template field cap that keeps the card
summary: "`dashboard_save` can read a Bot's Dashboard page from a file (`view_file`) in the chat's working directory or the session's scratch folder, never from the browser snapshot directory. On main since [#54927](https://github.com/kirodotdev/KiroCrew/pull/54927)."
status: implemented
author: buluoray (drafted with an agent session)
created: 2026-12-09
last-audited: 2026-12-20
audited-at: df31e2c1f6
doc-pr: 49752
implementation-prs: [54927]
tracking-issues: [49739]
supersedes: []
superseded-by: []
---

# RFC: Bot Dashboard pages bigger than one tool call

Status: implemented. Accepted on 2026-12-16 by maintainer bolichen97 in
[his sign-off](https://github.com/kirodotdev/KiroCrew/pull/49752#issuecomment-7758920291), with the answers in §5 as proposed and one condition for the
build: the `view_file` roots are the chat's working directory and the session's
own scratch allocation only, never the browser snapshot directory that
`outbound_files.approved_roots` also returns. The build landed in
[#54927](https://github.com/kirodotdev/KiroCrew/pull/54927): `view_file` on
`dashboard_save` (`mcp_panel.py`), read through the gate in
`dashboard/handlers/dashboard_view_file.py`; the 64-field template cap with
`left_out` and `left_out_count` (`dashboard_templates/manifest.py`,
`MAX_FIELDS`); and `DASHBOARD_VALUE_LIMIT` at 128 (checked at `df31e2c1f6`). It answers
[#49739](https://github.com/kirodotdev/KiroCrew/issues/49739).

Every code reference was read at `becee8762a` (origin/main,
2026-12-08T23:54Z). Code paths without a leading directory are under
`src/kiro_crew/`.

## 1. The problem

A Bot composes its Dashboard page and stores it with `dashboard_save`
(`mcp_panel.py`, the `dashboard_save` branch). The page travels as a tool
argument: `model`, `view` and `theme` are objects inside one call. The store
accepts a `view.html` of up to 3 MiB (`artifact_store/dashboard_package.py`,
`MAX_VIEW_HTML_BYTES`), but the model has to write the whole page inside one
tool call. The reporter's page is 113,684 bytes and was cut off at about 110 KB.

Their workaround splits the page into 18 `code_N` fields of 7,000 characters,
writes each one with `dashboard_write`, and joins them with a small loader. It
uses 20 of the 64 model fields (`MAX_MODEL_FIELDS`), costs about 18 tool calls
per page change, and breaks when a field's whitespace is trimmed.

The second limit is in operator templates (`panel-templates`). A template's
manifest may declare at most 24 fields (`dashboard_templates/manifest.py`,
`MAX_FIELDS`). Past 24, `parse_manifest` adds a problem and raises
`ManifestError`, so the whole template is refused and its card does not appear.
`docs/system-specs/modules/dashboard-templates.md` says so: "the host refuses an
over-cap card whole, so a page one field too large stops appearing rather than
degrading". The reporter needs 39 fields.

## 2. What changes

### 2.1 `dashboard_save` reads `view.html` from a file

`dashboard_save` gets one optional argument, `view_file`: an absolute path to an
HTML file. When it is given, the page's `view` is `{"html": <the file's text>}`.
Sending both `view` and `view_file` is refused by name. Nothing else about the
save changes: the package goes through the same write gate
(`canonical_package_content`), the same 3 MiB cap, the same `dashboard_verify`
run, and the page still goes live only on `dashboard_apply`.

The `model` and `theme` stay tool arguments. They are small.

**Who reads the file, and why it needs a gate.** The save route runs in the
gateway, and a shared MCP server runs outside the agent's sandbox, so either
reader can open files the agent itself cannot. A path the agent names is
caller-supplied. The read therefore uses the gate Kiro Crew already applies
when an agent names a local file that a channel will upload,
`messaging/outbound_files.py`:

1. **Allowed roots, taken from the vetted caller.** The path must lie inside one
   of the roots the gateway derives from the session it already vetted for this
   save (`_resolve_dashboard_caller`): the session's working directory and the
   session's own `$KIROCREW_SCRATCH` allocation (`approved_roots`,
   `session_scratch_root`). The request never names a root. A path outside every
   root is refused.
2. **Sensitive paths are refused** with `security.is_sensitive_path`: the
   credential homes, the governance trust-root leaves, the data home's hidden
   leaves and installed apps' credential masks.
3. **No link is followed**, and the read is pinned to the descriptor that was
   opened (`safe_read_file_bytes_nolink`), so a final-component swap after the
   check is refused.
4. **A refused path reads exactly like a missing one**, and no existence probe
   runs before the gate. That is the order `_promote_verdict` already uses in
   `dashboard/handlers/artifacts_parts/dashboard_package_gate.py`.
5. The read is bounded by `MAX_VIEW_HTML_BYTES`, so an oversized file is refused
   before it is allocated. The bound guards gateway memory and is the same cap
   the store already applies.

The sensitive-path list alone would be a denylist. Internal authorization
guidance says a denylist is never an authorization mechanism and that at least
one side of the check must come from a source the caller cannot set. Point 1
supplies that side: the roots come from the vetted session, not from the
request.

When the route cannot derive a root for the caller, the file path is refused
and an inline `view` still saves. The Bot's work keeps going.

The page text is HTML the Bot wrote, exactly as it is today when it arrives as
an argument. It renders in the same sandboxed frame. Reading it from a file
changes where the bytes come from, not where they are drawn.

### 2.2 The template field cap keeps the card

**What the 24 guards.** Nothing that a larger number would not guard as well.
The field values of a template card are read from the crew log fold:

- each value is at most 8 KiB once serialized (`DASHBOARD_VALUE_BYTES`,
  `crew_log/entry_types_surfaces.py`);
- the fold keeps values for at most 64 field names (`DASHBOARD_VALUE_LIMIT`);
- the frame's document budget is sized for `MAX_MODEL_FIELDS` (64) fields of one
  crew-log entry each (`dashboard_frame.py`, the comment above `MAX_PAGE_BYTES`).

An agent-composed package already carries up to 64 fields under those bounds.
The 24 is a second, smaller ceiling that only templates have.

**Change:**

1. Templates use the package's own limit, `MAX_MODEL_FIELDS` (64). The template
   cap of 24 is removed. The 64 is the real bound: the frame's document budget
   is computed from it.
2. Past 64, the template **still loads**. Its first 64 fields, in manifest
   order, are kept. The fields left out are named: `parse_manifest` returns them
   instead of raising, the catalog logs them once per manifest change, and
   `dashboard_fields` lists them under a `left_out` line, so the Bot sees which
   fields it cannot write. No new UI is added: the card renders what it has, and
   the line goes away when the manifest is edited back under the limit.
3. `DASHBOARD_VALUE_LIMIT` goes from 64 to 128. Its comment wants it wider than
   the manifest cap, so that a rename keeps the value written under the old
   name. With the manifest cap at 64 it would be equal, not wider.
4. The spec line in `dashboard-templates.md` changes in the same commit.

### 2.3 What stays

- **8 KiB per `dashboard_write` value stays.** It guards the crew-log line: one
  entry is at most 64 KiB (`crew_log/schema.py`, `MAX_ENTRY_BYTES`), and a value
  with no natural width could otherwise fill it.
- **64 model fields stay.** The frame budget is computed from them.

## 3. Not in this RFC

- An owner or script route that saves a Bot's package (the second half of ask 1
  in #49739). Today only the Bot's own chat may save. Changing who may save is an
  authorization change and is tracked in
  [#35586](https://github.com/kirodotdev/KiroCrew/issues/35586).
- A field filter on `dashboard_fields` (`names=[...]`, ask 4). Small and
  separate.
- Raising the 8 KiB per value or the 64 model fields (ask 3), for the reasons in
  §2.3.

## 4. The build

One pull request against main:

- `mcp_panel.py` and the `DASHBOARD_SAVE_SCHEMA`: the `view_file` argument and
  its refusal when both are sent.
- `dashboard/handlers/agent_panel_dashboard.py`, `api_dashboard_save`: the gated
  read in §2.1, reusing `outbound_files.approved_roots` and the no-follow read.
- `dashboard_templates/manifest.py`: §2.2 points 1 and 2.
- `crew_log/entry_types_surfaces.py`: §2.2 point 3.
- Specs: `dashboard-templates.md` and the `dashboard_save` section of the tool
  docs.
- Tests: a file save round-trips; a path outside the roots, a sensitive path and
  a link are each refused the same way a missing file is; a 39-field manifest
  loads; a 70-field manifest loads its first 64 fields and names the other six.

The maintainers build it. The reporter of #49739 offered to test a build on
their 39-field page before it merges.

## 5. Open questions / 待定问题

The author proposes an answer to each. A maintainer may still change any of them.
作者对每个问题都给了提议，维护者仍可改。

1. **Which roots? / 允许哪些目录？** Proposal: the session's working directory
   and the session's own scratch allocation, nothing else. A Bot's workspace
   folder gets no extra root: when it is the session's working directory, it is
   already inside. The request never names a root.
   提议：只允许会话的工作目录和会话自己的 scratch。Bot 的 workspace 目录不另加：
   它是会话工作目录时已经包含在内。请求本身不能指定目录。
2. **Past 64 fields / 超过 64 个字段时** Proposal: keep the first 64 fields in
   manifest order and name the rest, as §2.2 says. A manifest gets the same
   answer every time it loads, and no new refusal is added at write time.
   提议：按 manifest 顺序保留前 64 个字段，列出其余的（见 §2.2）。同一份 manifest
   每次加载结果相同，也不需要在写入时新增拒绝。
3. **Both limits at 128? / 两个上限都到 128？** The reporter of #49739 asked
   whether the field cap of a page (the template cap this RFC sets to
   `MAX_MODEL_FIELDS`) can go to 128 as well, not only `DASHBOARD_VALUE_LIMIT`.
   What each one guards, read at `11fe076d531`:
   - `MAX_MODEL_FIELDS` sizes one drawn document. The one-document cap is 8 MiB
     (`_MAX_BYTES` in `dashboard/handlers/sandbox_doc.py`): a page at
     `MAX_PAGE_BYTES` (3 MiB), about 20 KB the host adds, and a data island of
     64 fields at one crew-log entry (`MAX_ENTRY_BYTES`, 64 KiB) each, which is
     4 MiB. `test_a_dashboard_page_at_the_frames_ceiling_fits_one_document` pins
     it. At 128 fields the island alone can be 8 MiB, so a full page with full
     fields is refused at the mint (413). Making 128 safe means a larger
     one-document cap, which also raises `_MAX_TOTAL_BYTES` (four documents) and
     is shared by every MCP App, or a new bound on what one field may carry.
   - `DASHBOARD_VALUE_LIMIT` is how many field names one slot's fold keeps a value
     for. It is meant to be wider than the field cap, so a renamed field keeps
     its old value. It is cheap: the slot fold cache charges about 8,400 bytes per
     value (`"agentic"` in `crew_log/projection_budget.py`), so 128 is about
     1.1 MiB per slot against a 256 MiB shared ceiling
     (`DEFAULT_SLOT_FOLD_CACHE_BYTES`). With a field cap of 128 it would need 256
     to stay wider.

   Proposal: this RFC keeps 64 fields per page and 128 kept values. 128 fields per
   page is a follow-up that first re-measures the document budget and changes it
   in its own pull request, and that change takes `DASHBOARD_VALUE_LIMIT` to 256.
   The page in #49739 needs 39 fields, which 64 holds.
   提议：本 RFC 仍是每页 64 个字段、保留 128 个值。每页 128 个字段放到后续改动：先重新
   测量单个文档的预算（8 MiB 上限，所有 MCP App 共用），在单独的 PR 里改，同时把
   `DASHBOARD_VALUE_LIMIT` 提到 256。#49739 的页面需要 39 个字段，64 够用。
4. **The field filter / 字段过滤** The reporter asked why the `dashboard_fields`
   filter (`names=[...]`, ask 4 in #49739) is left out. It stands alone: it is a
   new argument on `dashboard_fields` (`DASHBOARD_FIELDS_SCHEMA`,
   `api_dashboard_fields` in `dashboard/handlers/agent_panel_dashboard.py`),
   which today returns every field's current value. It shares no code with
   `view_file` or the field cap, and it needs no new gate: the same caller reads
   the same rows, only fewer. It grows more useful as pages hold more fields
   (64 values at 8 KiB is up to 512 KiB in one read), but it does not depend on
   this change.

   Proposal: its own issue and pull request, which can land before or after this
   one.
   提议：单独开 issue 和 PR，先于或晚于本 RFC 合并都可以。
