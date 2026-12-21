---
title: An agent proposes a theme-pack install as a change card
status: draft
author: leozhad
created: 2026-12-20
last-audited: 2026-12-20
audited-at: fcd05f70cb
doc-pr:
implementation-prs: [46235]
tracking-issues: [46229]
supersedes: []
superseded-by: []
---

# RFC: An agent proposes a theme-pack install as a change card

- Status: draft. Nothing of it is on main. Its implementation is open as
  [#46235](https://github.com/kirodotdev/KiroCrew/pull/46235), which waits on
  this decision. Acceptance needs a maintainer, because the change moves a
  trust boundary: today a theme pack is installed only by the owner's own
  Settings action, and the card puts an agent's proposal in front of the
  owner's press. Claims about main were checked at `fcd05f70cb`; claims about
  #46235 at its head `6b59955ec6`.
- Author: leozhad
- Answers: [#46229](https://github.com/kirodotdev/KiroCrew/issues/46229)
  (`tier:T3`, `parked`). Triage pointed it to the request-for-change process.

## 1. Summary

Add a change-card kind, `theme.install`. An agent that built or edited a theme
pack in a local folder proposes the card. The card shows what would be
installed. Only the owner's press installs it, through the existing Settings
install route, under the owner's session. The agent gets no token and no new
route, and sees only the card's outcome.

## 2. Problem

### 2.1 Today

- `POST /api/themes/install` (`api_themes_install` in
  `dashboard/handlers/themes.py`) installs a pack from a local folder or a
  `github.com` URL; `POST /api/themes/install-zip` installs an uploaded archive.
  Both run `_theme_install_admission` first, which consults the
  `capabilities.theme_install` governance row (`capability_default=True` in
  `SCOPE_CATALOG`, off in the LTS baseline `BASELINE_CONTROLS`).
- An agent shell has no dashboard token, so its call to the install route is
  refused with `403 Token required` (`crew_api_auth`). That is by design.
- Change cards already let an agent propose a change that only the owner's
  press applies. `change_card_middleware` refuses every caller but the
  dashboard owner and requires the request to equal the card's plan step.
  None of the kinds in `change_card_catalog_kinds` installs a theme pack.
- The built-in `theme-pack-authoring` skill tells the agent: "Install via
  Settings → Display → Appearance → Install Theme ... re-install overwrites,
  which is the update path."

### 2.2 What goes wrong

- Every build or edit of a pack costs the owner a manual round trip: open
  Settings, type the path, press Install. Re-install is the update path, so an
  iterative theme session pays it on every change.
- The agent cannot finish the work it was asked to do. It stops one step
  short and asks the owner to click.

## 3. Goals and non-goals

Goals:

- An agent can put a ready-to-install pack in front of the owner as one press.
- What the press installs is exactly what typing the same folder into
  Settings installs, and only if it still matches what the card showed.

Non-goals:

- No token for agents and no agent-callable install route. The token
  requirement on `/api/themes/install` does not change.
- No second install path. The card adds no copy, staging or promotion code.
- No change to the selected theme. The card installs; the owner picks the
  theme in the picker.
- No Undo. The install route has no identity-checked delete step.
- GitHub and ZIP sources on the card (option B, §5).

## 4. Proposal: the `theme.install` change card

This is the shape #46235 builds.

### 4.1 Parameters

`source` is `{type: "local", path}`, kept exactly as given, and nothing else.
A `github` or `zip` source and any extra key are refused.

### 4.2 Preview

The preview (`preview_theme_install`, read by
`change_cards_readers._theme_install_context`):

1. runs the install route's own governance admission first, so a policy that
   bans theme installs refuses the card before any source is read;
2. passes the folder through the same path screens as the Settings field
   (`_resolve_local_source`);
3. reads one file, `theme.json`, through the existing pinned, no-link,
   size-capped reader, and checks its format version, level, name and emoji;
4. labels the card **Install** or **Update** from whether the destination slot
   holds a pack, and records which install it holds (the directory's device,
   inode and mtime, from one `lstat` that follows no link). The destination
   comes from the install's own rule, so a pack that continues the legacy
   `custom` slot shows as an Update of `custom`.

It does not walk, copy or stage the folder. A refused proposal returns one
fixed message, `invalid_theme`, with no validator reason and no text from the
folder. A slug an editor theme (`themes/<slug>.json`) already holds is refused
as `theme_name_taken`, because the press could never apply it.

### 4.3 What the card shows

Theme name and slug, Install or Update, the source, and the declared level. A
declared Level 2 pack (sandboxed overlays, audio, persona) is marked with the
existing `code_exec` risk and a **May run script** row. Settings' validator
refuses a pack whose files need a higher level than it declares, so the
declared level is the most the press can install.

### 4.4 The press

The plan's only step is `POST /api/themes/install` with the previewed body,
sent by the owner's browser with the card headers, so `change_card_middleware`
checks the owner and the exact plan. The handler runs the Settings
local-folder install (`_do_install`) with the card's preview passed in as an
optional `expect`:

- The install compares its staged, validated copy with the preview's slug,
  level, name and emoji.
- Holding the destination's slug lock right before the swap, it checks that
  the destination is the previewed slot and still holds the install the card
  recorded: none for Install, the same directory for Update. Every install
  swaps a fresh stage into place, so a reinstall changes that record.
- Any mismatch removes the stage and answers `409 changed_since_preview`.

So the agent cannot swap `theme.json` after the preview, a card shown as a new
install never replaces a pack that appeared after it, and an Update card never
replaces a newer install made in Settings after the preview.

### 4.5 What the agent sees

The usual card outcome, such as `Done: installed theme "X"` or `Failed: ...`,
through `get_change_status`. It never gets a token.

### 4.6 Docs and skill

`theme-pack-authoring` tells the agent to propose the card for a pack in a
local folder. The theming contract, the themes and governance specs, the
security spec and the feature map describe the card.

## 5. Options

| Option | What it is | Cost | Verdict |
|---|---|---|---|
| A | The card, local folder only (§4) | One new kind; the press reuses the Settings install | Proposed |
| B | A, plus GitHub and ZIP sources | The card must fetch or stage remote and uploaded content before the press, which is new code on a trust boundary | Later, as its own decision (§6 question 4) |
| C | A token or an agent-callable install route | Gives an agent the install itself, the line the `403` draws | Rejected |
| D | Keep the manual Settings step | Nothing to build; the round trip stays on every edit | The fallback if A is declined |
| E | A plus a "Select it after install" box | Changes what the owner sees on the card's press, beyond the install | Dropped from #46235; the owner selects in the picker |

Earlier revisions of #46235 gave the card its own validated stage and a
no-replace promotion. Review rounds kept finding filesystem races in that new
code, so it was cut in favour of running the existing Settings install.

## 6. Decision this needs

A maintainer's answer to these four questions:

1. Does Kiro Crew take the `theme.install` kind at all? A yes moves #46229 off
   `parked`.
2. May the card offer a Level 2 pack, marked `code_exec` and **May run
   script**, or must Level 2 stay Settings-only?
3. Is binding the press to slug, level, name, emoji and the install in the
   destination slot enough? Any other file the declared level allows can change between the
   preview and the press and still install, as it would from Settings. The
   stricter choice binds the press to a digest of the whole staged pack.
4. Local folder only for now, with GitHub and ZIP (option B) a separate
   decision?

## 7. What #46235 needs from the decision

| Answer | What happens to #46235 |
|---|---|
| Accepted as written | It is driven to merge as is. It fixes its open review findings, and in the same PR sets this document's `status`, `implementation-prs`, `last-audited` and `audited-at`. |
| Accepted with changes (for example no Level 2 on the card, or a digest bind) | It changes to match before it is driven to merge. This document records the changed answer. |
| Declined | #46235 closes, and #46229 stays parked or closes. The skill keeps the Settings step. This document records the answer and the reason. |

Until then, #46235 keeps its checks green and answers its reviews.

## 8. Migration plan

- **Phase 1, the card for a local folder:** #46235. Exit criteria: an agent's
  `propose_change` of `theme.install` stores a card without installing
  anything; the agent's own `POST /api/themes/install` is refused `403`; the
  owner's press installs exactly what Settings installs from that folder; a
  press after the slug, level, name, emoji or the install in the destination slot
  changed answers `409` and installs nothing; a policy that bans theme installs refuses the
  card before any source is read.
- **Phase 2, GitHub and ZIP sources:** blocked on §6 question 4. Its own RFC
  revision and its own PR.

## 9. Backward compatibility

Compatible. Settings, GitHub and ZIP installs behave as on main. `_do_install`
gains an optional `expect` argument that only the card's press passes. A
frontend that does not know the kind shows it as it shows any new kind.
Nothing is removed.

## 10. Security considerations

- The agent gets no token and no install route. The install runs only from
  the owner's press, under the owner's session, through the one existing
  route, with the plan matched exactly.
- The card's parameters cannot reach beyond what Install Theme accepts.
- The preview reads one file without following links and tells the agent only
  whether the proposal was accepted, so it learns nothing about the folder
  beyond its own manifest.
- The `capabilities.theme_install` governance row covers the card's preview as
  well as both install routes, through the one admission helper.
- A Level 2 pack runs sandboxed script in the dashboard. The card marks it,
  and §6 question 2 asks whether the card may carry one at all.

## 11. Open questions

The four questions in §6.
