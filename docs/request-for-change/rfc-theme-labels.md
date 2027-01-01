---
title: Theme labels — an opt-in theme.json block that renames four navigation words
summary: "Nothing built; it changes no code. Answers [#43681](https://github.com/kirodotdev/KiroCrew/issues/43681) (`tier:T3`, parked); acceptance requested from a maintainer. Verified at `12aa002179`: a theme pack can change only `branding.botName` (sanitized in `_theme_asset_descriptor`), install ignores unknown manifest keys, navigation words come from `surfaceLabel()`, and the Experience parts are `sounds`, `overlays` and `persona`. Proposes an opt-in Level 2 `labels` block for four navigation words (`sessions`, `bots`, `schedule`, `workflows`) behind an off-by-default Labels switch that never appears in the first-activation dialog, with accessible names that start with the visible label and keep the built-in word; leaves the \"New\" button decision as recorded and proposes a narrow superseding entry for the Bot decision."
status: draft
author: doshiparth12
created: 2026-11-28
last-audited: 2026-12-01
audited-at: 12aa002179
doc-pr: null
implementation-prs: []
tracking-issues: [43681]
supersedes: []
superseded-by: []
---

# RFC: Theme labels

**Status:** draft. Nothing built; this document changes no code. It is the design
that [#43681](https://github.com/kirodotdev/KiroCrew/issues/43681) (`tier:T3`,
parked) needs before any code, and it answers, one section each, the four points of
the maintainer decision on that issue: the recorded names (§4), which words and
surfaces change (§5), accessible names (§6), and how an off-by-default part fits the
theme Experience settings (§7). Every claim was checked at `upstream/main`
`12aa002179`. Citations name a file and a symbol, not a line.

## Summary

A Level 2 theme pack may ship `labels`: a map from a **closed list of four slots**
(`sessions`, `bots`, `schedule`, `workflows`) to short plain-text words, with
optional per-locale overrides. A label shows only in the navigation rail row, the
title bar, and the one panel or page heading that names the same surface (§5). It
shows only after the person turns on a new **Labels** switch in the theme's
Experience settings; the switch is off by default and never appears in the
first-activation dialog (§7). A renamed element's accessible name starts with the
visible label and keeps the built-in word after it (§6). Everywhere else, and
whenever the theme or the switch is off, the built-in localized word shows exactly
as it does today.

## Motivation

### Current state

- **The one text a pack can change today is the bot name.** `branding.botName` is a
  Level 1 key (tier table in `website/docs/theming-contract.md`). It is sanitized,
  not refused: `_theme_asset_descriptor` in `src/kiro_crew/dashboard/theme_validate.py`
  strips it, cuts it to `_THEME_BOTNAME_MAX` (48) and drops it unless
  `isprintable()`.
- **Install ignores unknown manifest keys.** `_check_theme_dir` (called by
  `_validate_theme_dir`) checks `formatVersion`, `level` against `_THEME_MAX_LEVEL`
  and the named blocks it reads with `manifest.get(...)`; there is no allowlist of
  top-level keys. `theme.json` itself is capped at 16 KB (`_THEME_FILE_CAPS`); the
  whole pack is capped per level (`_THEME_TOTAL_BYTES_BY_LEVEL`).
- **Navigation words resolve per render.** `surfaceLabel()` in
  `website/src/surfaces/registry.ts` returns `i18nT(labelKey)`, which
  `website/src/i18n/navLabels.test.tsx` pins so nav labels do not freeze at import
  time. `i18nT` in `website/src/i18n/t.ts` falls back to English, then to the key,
  and caches no-vars lookups per language (`plainCache`).
- **The first paint never carries Level 2 parts.** `renderCacheProjection` in
  `website/src/hooks/themeRenderCache.ts` keeps only an allowlist of Level 1 keys,
  so a new asset key is dropped from the cache without any change there.
- **Experience parts.** `ExperiencePart` in `website/src/utils/themeConsent.ts` is
  `sounds | overlays | persona`, stored per slug under `mc-theme-experience-`.
  Once a choice is stored, "a part the record does not list is off". Before a
  choice, `readExperience` asks about every shipped part when the pack ships sounds
  or a persona, and shows overlays straight away when overlays are the only part.
- **Where the Experience settings appear.** `ThemeExperienceSettings` renders only
  when the active theme is an installed Level 2 pack or a registered theme with
  overlays, and then one switch per shipped part. The first-activation dialog
  (`ConsentDialogShell` in `website/src/components/ThemeExperienceLayer.tsx`) starts
  every asked part checked: an untouched part counts as checked.
- **Label in Name is tested for one control only.**
  `website/src/i18n/crewAttentionLabelInName.test.ts` asserts, in every shipped
  locale, that the crew header attention button's accessible name contains its
  visible text. No repo-wide check exists.

### Problem

A themed workspace still says "Sessions", "Bots", "Schedule" and "Workflows" in its
navigation. A pack author who wants the theme's own words can only patch the built
bundle, and every update wipes the patch (#43681).

## Goals

- A pack can rename four navigation words, per locale, with a fallback to the
  built-in word.
- Each person opts in; nothing changes for anyone who does not.
- A bad block is refused at install with a named error.
- Speech-input and screen-reader users keep working names (§6).

## Non-goals

- A general string override, or any slot outside the closed list in §5.
- Renaming in page body text, dialogs, settings, errors, toasts, notifications,
  tooltips other than the rail's own, the command palette, CLI output, agent
  prompts, user-facing docs or docs links.
- Renaming the Sessions sidebar "New" button, a History view or Subagents (§4, §5).
- Any change to routes, `navId`s, i18n keys, API paths or machine values
  (`surfaceMachineValue`).
- `labels` at Level 0 or 1, or on registered (compiled) themes.
- Any text that reaches the model.

## Design

### 1. Manifest shape

```json
{
  "level": 2,
  "labels": {
    "sessions": "Missions",
    "schedule": "Rota",
    "locales": { "de": { "sessions": "Einsätze" } }
  }
}
```

### 2. Lookup

The overrides are never written into the i18next resources: that would change every
use of a shared key, aria strings included, and leave `plainCache` stale. One
helper, `themeLabelT(slot, key)`, returns the override when the Labels switch is on
and a value exists, else `i18nT(key)`. Only the call sites in §5 call it. The
override map lives in React state beside the active theme, so flipping the switch
re-renders without touching the i18n cache.

For the active language `L` the order is `labels.locales[L]`, then
`labels.locales[<primary subtag of L>]`, then the top-level value, then `i18nT(key)`
(built-in `L`, then English). Open question 1 asks whether the top-level value
should apply in every language.

### 3. Install validation and limits

Stricter than `botName`: a bad block is **refused at install** with a named error.

- Each value is a string of 1 to 24 characters after trim, `isprintable()`, with no
  newline and no bidi control (U+202A–U+202E, U+2066–U+2069).
- An unknown slot, a value that is not a string, or a `labels` block on a pack below
  Level 2 is refused.
- A `locales` key must be a code in `SUPPORTED_CODES`
  (`website/src/i18n/languages.ts`) that is not `devOnly`, so the `en-XA`
  pseudo-locale is refused. The Python validator cannot read that TypeScript list;
  it carries its own copy, and a test fails when the two differ.
- `_theme_asset_descriptor` re-applies the same rules, as it does for `botName`, so
  a hand-edited install still cannot inject anything. React renders the values as
  text, never HTML.

### 4. Recorded names

**Sessions sidebar "New" button
([2026-07-20](../decisions/2026-07-20-sessions-sidebar-create-button-says-new.md)):
respected, not amended.** The button keeps the visible label "New"
(`pages.chatSidebar.new`), the `title` "New chat" and the accessible name "New chat
session" (`SidebarHeader` in `website/src/pages/chat-sidebar/SidebarHeader.tsx`).
The earlier draft had a `newSession` slot that renamed only the visible text; that
would have left a visible word missing from the accessible name, which §6 forbids,
and changing the name would amend the decision. The slot is dropped.

**The standing agent is called a Bot
([2026-10-30](../decisions/2026-10-30-the-standing-agent-is-called-a-bot.md)):
amended, narrowly, by the `bots` slot.** That entry says that everywhere a person
reads it, the agent is a Bot, untranslated in every locale. A pack label on the
Bots rail row and page heading is a different word a person reads, so the `bots`
slot amends the entry. The design keeps the amendment as small as it can be: "Bot"
stays the word in every other place, stays untranslated, and stays in the
accessible name of the renamed elements (§6), and nobody sees another word until
they turn the Labels switch on. Decision entries are immutable, so the amendment is
a new entry a maintainer writes, in its own pull request, only if this RFC is
accepted. Proposed text:

> **A theme's labels may rename the Bots navigation row, for a person who turns them on.**
> Supersedes, in part: 2026-10-30-the-standing-agent-is-called-a-bot.md.
> When a person turns on the Labels switch of an installed Level 2 theme, the Bots
> navigation row, the title bar and the Bots page heading may show the theme's word.
> Their accessible name still contains "Bots"; every other place keeps "Bot",
> untranslated, as the 2026-10-30 entry says.

The same applies, by the same reading, to the product-words rule in
[rfc-crewmates-launch.md](rfc-crewmates-launch.md) §3 ("They apply to every
user-visible string, in every locale"), which the `sessions`, `schedule` and
`workflows` slots also touch. If maintainers decline the amendment, the `bots` slot
is dropped and the other three stand; if they decline any pack word in the product
vocabulary, this RFC closes as declined (open question 2).

### 5. Which words and surfaces change: the closed list

Four slots. Each overrides only the keys named here and only at the call sites
named here. Every other use of the same key, including every `aria-label` that
reads it, keeps the built-in word. A later slot or call site needs its own pull
request and an edit to this table.

| Slot | Keys (English) | Call sites that change |
|---|---|---|
| `sessions` | `nav.sessions` "Sessions"; `pages.chatSidebar.sessions` "Sessions" | rail row (`renderNavRow` in `website/src/shell/nav/navRail.tsx`, and the collapsed rail in `website/src/App.tsx`); Sessions panel heading (`SidebarHeader`) |
| `bots` | `nav.crew_members` "Bots"; `pages.membersPage.title` "Bots" | rail row; title bar (`panelLabel` in `website/src/shell/appShell.tsx`); page heading (the `h1` in `website/src/pages/members/MembersPageRoster.tsx`) |
| `schedule` | `nav.schedule` "Schedule" | rail row; title bar |
| `workflows` | `pages.capabilitiesPage.workflows_label` "Workflows" | Customize tab label (`website/src/pages/CapabilitiesPage.tsx`); its rail sub-item (`CAPABILITY_SUB_ITEM_NAV` in `website/src/surfaces/surfaceData.ts`) |

What does **not** change, so the list stays closed:

- **History.** There is no History navigation row. The "Older Sessions" pane
  (`website/src/pages/chat-sidebar/HistoryPane.tsx`) keeps its words. The
  issue's `history` slot is dropped.
- **Subagents.** There is no Subagents navigation row. The word appears as a label
  in the crew layout editor (`ELEMENT_META` in
  `website/src/components/crew/layout/LayoutEditor.tsx`), where it is also
  interpolated into the move and remove buttons' accessible names, and as a
  settings key (`pages.settings.chatPanel.subagents`). Both keep the built-in word;
  the earlier draft's `subagents` slot is dropped.
- **Everything outside the table:** page body text and dialogs; other uses of the
  same keys (for example `nav.sessions` in the app SDK chat embed messages, the
  command palette, the pin button and `SessionFlyout`); `aria-label`s that read
  `pages.membersPage.title` in `CrewmateSwitcher` and `TeamView`; the guide plans;
  the docs, CLI and notifications. These read the built-in word so that help text,
  docs and support threads still match something on screen next to the label (§6).

### 6. Accessible names

WCAG 2.5.3 (Label in Name): a speech-input user says what they see, so a control's
accessible name must contain its visible text. The rule for every element in §5:

- **The accessible name starts with the visible label, verbatim, and ends with the
  built-in localized word**, through one new key, `components.themeLabels.name` =
  `"{{label}}, {{builtin}}"` in English, translated like any other key (a locale
  may change the separator, never the order). Example: "Missions, Sessions".
- When the label equals the built-in word ignoring case, the name is the label
  alone.
- Rail rows and tabs set the name with `aria-label`. A heading cannot carry
  `aria-label` usefully, so the built-in word goes in a visually hidden span after
  the visible text inside the same heading.
- No element outside §5 changes its name, so no visible word anywhere else is
  missing from its own name.
- A test, modeled on `crewAttentionLabelInName.test.ts`, asserts for every shipped
  locale that `components.themeLabels.name` starts with `{{label}}`, contains
  `{{builtin}}`, and holds nothing else but punctuation and spaces; a render test
  asserts each §5 element's name starts with its visible text with the switch on.

This also keeps "Bots" in the name the 2026-10-30 entry protects (§4), and keeps
the word the docs use audible to a screen-reader user.

### 7. How the off-by-default part fits the Experience settings

- **A fourth part.** `labels` joins `ExperiencePart` and `EXPERIENCE_PARTS`, and
  `shippedParts` lists it when the pack ships a valid block. It needs no consent
  hash: unlike a persona, nothing reaches the model.
- **Off by default, with or without a stored choice.** `readExperience` returns
  `labels: false` until the person turns it on, including the case today where
  overlays show before any choice. A re-install never turns it on, like the other
  parts.
- **Never in the first-activation dialog.** `labels` is excluded from `ask`, so it
  never appears in `ConsentDialogShell`, never starts checked there, and a pack whose
  only Level 2 part is `labels` opens no dialog. The dialog's "untouched part counts
  as checked" rule stays as it is for the other parts.
- **Placement.** A **Labels** switch, the last row of the Experience section in
  `ThemeExperienceSettings`, after Persona, with a one-line hint: "Shows this theme's
  names in the navigation. The usual names stay available to screen readers." It
  appears under the existing gate: the section already renders for installed Level 2
  packs, and its "any part shipped" check gains `pack.labels`. Registered themes
  cannot ship labels (non-goals), so their Overlays-only section is unchanged.
- **Off states.** Switch off, theme switched or uninstalled, or no value for a slot:
  the result is exactly `i18nT(key)`, today's UI. The render cache never seeds
  `labels` (`renderCacheProjection` already drops it), so a cold load paints the
  built-in words and swaps them when the theme detail arrives.

## Migration plan

One implementation pull request, a two-way door for the code, behind the
off-by-default switch. Blocked on open question 2 and on the §4 amendment decision.

**Exit criteria**

- Backend (pytest): a valid block installs; an unknown slot, an unknown or `devOnly`
  locale, an over-length value, a control or bidi character, and `labels` at Level 1
  are each refused with a named error; the descriptor re-sanitizes; the Python
  locale list matches `SUPPORTED_CODES`.
- Frontend (vitest): the fallback order per locale; switch off, theme off or no
  value gives exactly `i18nT(key)`; only the §5 call sites change, and a settings
  key, an error string and the "New" button are unchanged with the switch on; the
  §6 name tests; the render cache never seeds `labels`; a re-install keeps the
  switch off; the first-activation dialog never lists `labels`.
- Docs in the same pull request: a "Labels" section and the tier table in
  `website/docs/theming-contract.md`, and the levels paragraph and limits sentence of
  `src/kiro_crew/builtin_skills/theme-pack-authoring/SKILL.md`.
- The decision entry of §4, if accepted, lands in its own pull request by a
  maintainer before or with the implementation.

## Backward compatibility

An older build ignores unknown manifest keys, so a pack with `labels` installs there
and shows the stock words. No `formatVersion` bump. The slot names become a public
`theme.json` contract: renaming or removing one later breaks shipped packs, which is
why slots are named for the surface, not the word (a future rename of "Bots" does not
break a pack).

## Security considerations

Values are pack-author input. They are validated at install and again in the
descriptor, rendered as text, and never reach the model, the backend or a URL.
Refusing bidi controls stops a label from reordering neighbouring text.

## Alternatives considered

- **Write the overrides into the i18n resources.** Rejected: every use of a shared
  key would change, aria strings included, and the per-language cache would serve
  stale values.
- **A general string override map.** Rejected: unbounded surface, breaks the docs
  and support match everywhere, and every accessible name in the product would need
  the §6 rule.
- **Rename only the visible text and leave accessible names alone.** Rejected: it
  breaks WCAG 2.5.3 for speech input.
- **On by default for packs that ship labels.** Rejected: the person who reads the
  docs or a support thread would see a different word without having chosen it.

## Risks

- **Support and docs mismatch.** A thread says "open Sessions" and the person sees
  "Missions". Mitigated by the off default, the built-in word in the accessible
  name, and the Settings hint.
- **Vocabulary churn.** The product vocabulary in `rfc-crewmates-launch.md` is
  `partial`; surface-named slots survive a rename of the built-in word.
- **Tests that match visible text.** 27 web test files query "Sessions", "Bots",
  "Schedule" or "Workflows" by visible text or name (for example
  `website/src/test/App.test.tsx`). They stay green because the switch is off by
  default; new tests turn it on explicitly.

## Open questions

1. Should the top-level value apply in every language, or only when the pack ships
   no `locales` at all? This draft applies it everywhere, as the issue asks.
2. Do maintainers accept a pack overriding the product vocabulary at all, even
   opt-in and limited to §5? If not, this RFC closes as declined.
3. Is the §4 amendment of the Bot entry acceptable, or should the `bots` slot be
   dropped and the other three ship?
