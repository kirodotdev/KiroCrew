# Kiro Crew dashboard design

## Overview

Kiro Crew is a dashboard for people who run coding agents all day. The design goal is to stay out of the way: flat bordered surfaces, one accent, small type, and no decoration that does not carry state. Every screen is the same three parts: a **rail** on the left (navigation), a **top bar** across the top (history, search, notifications), and a **page** of bordered cards on the canvas.

**Key characteristics**
- **One accent, used for state.** `--accent` (violet `#8e48ff`) marks the active nav row, the primary button, the send button, the focus ring and links. It is never a section background.
- **Depth by borders and a three-step surface ladder**, not by shadow: `bg` (canvas), `bg-elevated` / `card` (cards, rail, sidebar), `panel` and `bg-hover` (lanes, hover). Shadows exist (`shadow-sm/md/lg`) but cards use at most `shadow-sm`.
- **Small, dense type.** Body is 14px, labels and buttons are 13px, captions 12px. Nothing is below 10px (see [Typography](#typography)).
- **Floating chrome.** The rail and the Sessions sidebar are separate rounded cards (16px radius) with an 8px margin to the window edge, not full-height strips.
- **Twenty-one themes, two modes each.** The default theme is Kiro. Components read CSS variables, so a theme or mode change never touches a component.
- **Show, don't describe.** Screens carry as little prose as the user can act without ([frontend-conventions § UI copy](docs/frontend-conventions.md#ui-copy-show-dont-describe)).

Source of truth in code: `src/styles/design-tokens.css` (shared tokens), `src/styles/theme-palettes.css` (every theme), `src/tailwind-theme.css` (Tailwind mapping), `src/components/ui.tsx` and `src/kirocrew-ui/index.ts` (shared components). This file describes them and names, in each section, the file its values come from. If this file and the code disagree, the code wins and this file is the bug. The rules for changing them are not repeated here: see [Do's and Don'ts](#dos-and-donts).

## Colors

Values below are the default **Kiro** theme, light and dark. Every token has a Dark and a Light value in each of the 21 themes, defined in `src/styles/theme-palettes.css`: Emerald (the plain `dark` and `light` palette, in `src/styles/design-tokens.css`), Monokai, Solarized, Amber, Dracula, Nord, Rosé Pine, Catppuccin, Tokyo Night, Gruvbox, Ice, AMOLED, Kiro, IntelliJ, High Contrast, Everforest, AMOLED Midnight, AMOLED Grey Calm, Nu Disco, Amethyst OLED and Color-blind safe. The other 20 are in `src/styles/theme-palettes.css` and are not copied here. Components read these tokens rather than a hex ([theming-contract](docs/theming-contract.md)).

Source: `src/styles/theme-palettes.css` (the `[data-theme="kiro-light"]` and `[data-theme="kiro-dark"]` blocks), `src/styles/design-tokens.css` (derived tokens), `src/tailwind-theme.css` (Tailwind names).

### Surfaces
| Token | Light | Dark | Use |
|---|---|---|---|
| `--bg` | `#ffffff` | `#19161d` | Page canvas |
| `--bg-accent` | `#f5f5f5` | `#1c1922` | Quiet band on the canvas |
| `--bg-elevated` | `#ffffff` | `#211d25` | Rail, sidebar, composer, popovers |
| `--bg-hover` | `#f0f0f0` | `#28242e` | Hover and pressed fill |
| `--card` | `#ffffff` | `#211d25` | Cards and inputs |
| `--panel` / `--panel-strong` | `#fafafa` / `#f5f5f5` | `#211d25` / `#28242e` | Lanes, grouped panels |
| `--chrome` | `rgba(255,255,255,.95)` | `rgba(25,22,29,.95)` | Top bar glass (74% in the glass strip) |

### Text and borders
| Token | Light | Dark | Use |
|---|---|---|---|
| `--text` | `#4a464f` | `#dcdadf` | Body |
| `--text-strong` | `#19161d` | `#f2f1f4` | Titles, active rows |
| `--muted` | `#5e5966` | `#938f9b` | Secondary text, idle icons |
| `--border` | `#e4e4e7` | `#352f3d` | 1px card and input borders |
| `--border-strong` | `#d4d4d8` | `#4a464f` | Hover and emphasized borders |

### Accent and status
| Token | Light | Dark | Use |
|---|---|---|---|
| `--accent` | `#8e48ff` | `#8e48ff` | Active, primary, focus |
| `--accent-hover` | `#7a35e0` | `#9f63ff` | Primary hover |
| `--accent-subtle` | `rgba(142,72,255,.12)` (`#f1e9ff` flattened on white) | `rgba(178,127,255,.16)` | Active row fill |
| `--ok` | `#008543` | `#008543` | Success, connected |
| `--warn` | `#a38a00` | `#e0b94d` | Needs attention, queue |
| `--danger` | `#d92544` | `#f94359` | Errors, destructive |
| `--info` | `#285092` | `#6f9ae0` | Neutral information |
| `--aim` | `#8041e6` | `#c19aff` | Crew and agent-initiated work |

Each status colour has a `-subtle` tint for fills. **Text on a tint uses the derived `--ok-text`, `--danger-text`, `--warn-text` and `--info-text`** (defined in `design-tokens.css`), which darken the hue in light mode so the text clears 4.5:1. Never put the plain hue on its own tint in light mode. For the default Kiro theme the light values are `#005028` (`--ok-text`), `#524500` (`--warn-text`), `#771425` (`--danger-text`) and `#172e55` (`--info-text`); in dark mode each equals its plain hue.

Derived tokens (computed from the above, set by no theme): `--danger-ink`, `--danger-body` (ErrorNotice), `--minor-link`, `--notice-btn-border`, `--notice-ring`. Code and terminal colours (`--json-*`, `--term-*`) and diff colours (`--diff-*`) are per theme.

## Typography

- **UI face:** Space Grotesk. **Code face:** JetBrains Mono. Both come through `--font-body` and `--mono`; a theme pack may replace them, so components do not name a family.

| Token | Size / line | Weight | Use |
|---|---|---|---|
| `heading-page` | 24 / 32 | 700, tracking -0.025em | Page title |
| `heading-card` | 16 / 24 | 700 | Card title |
| `heading-dialog` | 15 / 20 | 700 | Dialog title |
| `heading-section` | 14 / 20 | 700 | Section title |
| `body` | 14 / 20 | 400 | Descriptions, details |
| `body-base` | 14 / 21.7 | 400 | Unclassed text (line-height 1.55) and the composer |
| `label` / `label-strong` | 13 / 20 | 400 / 500 | Labels, buttons, rail and sidebar entries |
| `caption` | 12 / 16 | 400 | Badges, captions |
| `caption-sm` | 11 / 15 | 400 | Row status lines, shortcut hints |
| `micro` | 10 / 14 | 500 | The smallest permitted text |
| `mono` | 13 / 20 | 400 | Code blocks |

The sizes match [frontend-conventions § Typography scale](docs/frontend-conventions.md#typography-scale), which also holds the rules for using them.

Source: `src/styles/design-tokens.css` (`--font-body`, `--mono`, `--script-fallbacks`), `src/styles/font-faces.css` (the faces), `src/tailwind-theme.css` (`--text-*`), and the `text-[…]` classes in `src/components/ui.tsx`.

## Layout

Source: the file named beside each value below; spacing and breakpoints are in `src/tailwind-theme.css` (`--spacing`, `--breakpoint-*`).

### Shell geometry
| Part | Size | Notes |
|---|---|---|
| Rail track | 236px expanded, 74px collapsed | Track includes the card's 8px side margins |
| Rail **card** | **220px** expanded, **58px** collapsed | `bg-bg-elevated`, 1px border, `rounded-xl`, `shadow-sm` |
| Rail row | 202px / 40px wide, py-2 px-2.5, gap-2.5 | Collapsed row = icon (20px) centred between 10px paddings |
| Top bar | 42px high | Three tracks: left cluster, centre search (clamp 240-480px), right cluster |
| Search trigger | 28px high, `rounded-lg`, 13px text | Glass chip, no border |
| Sessions sidebar card | 260px | Same card recipe as the rail |
| Session row | `pl-3.5 pr-3 py-2`, `rounded-md` | 13/20 title, 11/16 status line |
| Composer | `rounded-2xl` (16px), 23px when one row | Context shelf (agent, project, model chips) sits under it |
| Chat column | 800px messages, 816px composer | Content width "Compact" (default) at the default 14px message size, `CONTENT_WIDTH` in `pages/chat/ChatSettings.tsx`; Compact scales with the message size, and the phone layout fills the pane (`chatColumnWidth` in `pages/chat/contentWidth.ts`); Comfortable is 84% / 85%, Full 92% / 93% |
| Sessions header | 40px high plus a 2px top margin, `px-2` | `LIST_HEADER_CLS` in `components/listShell.ts` |
| Folder row | `px-3.5 py-1.5`, `gap-2`, 14px glyph, `text-sm text-muted`, 11px count | `pages/chat-sidebar/folderBlocks.tsx` |
| Follow-up chip | `px-3 py-1.5`, 1px border, 8px radius | `components/FollowUpBar.tsx` |
| Jump to bottom | 32px glass circle, 14px arrow, 40px above the follow-ups | `app-sdk/ChatScrollChrome.tsx` |
| Turn minimap | ticks 10px wide and 2.5px high, gap 6px, 8px from the left edge | `pages/chat/TurnNavigationMinimap.tsx` |
| Request pill | 28px high, `px-2.5`, 12px text, 13px glyph, glass | `components/FeedbackPill.tsx` |

Every value in this table is read from the file named beside it, not measured from a screenshot. A screenshot may be at another page zoom, so compare ratios, never pixels.

The rail card and the Sessions card share one recipe: `bg-bg-elevated border border-border rounded-xl shadow-sm` (`LIST_SHELL_CLS` in `src/components/listShell.ts`). A side panel next to the sessions card copies the same width, height, radius and structure.

### Spacing
Base unit 4px; steps used: 2, 4, 6, 8, 10, 12, 14, 16, 20, 24, 32, 40, 48, 64. The page gutter on a narrow layout is 16px. Settings content is 720px wide, a Modal 640px, an InfoTip bubble 300px.

### Page layout
A page is a vertical stack on the canvas: page header (title 24px, one-line subtitle, actions on the right), then bordered cards. Read [page-layout](docs/page-layout.md) before changing a page, panel or header and [narrow-viewport](docs/narrow-viewport.md) for gutters, zoom and touch.

## Elevation & Depth

Source: `src/styles/design-tokens.css` and `src/styles/theme-palettes.css` (`--shadow-*`), `src/styles/liquid-glass.css`, `src/components/ui.tsx`.

| Level | Treatment | Use |
|---|---|---|
| 0 | No shadow, no border | Text on the canvas |
| 1 | `--bg-elevated` or `--card` + 1px `--border` | Cards, inputs, rail, sidebar |
| 2 | Level 1 + `--shadow-sm` | Rail and sidebar cards |
| 3 | `shadow-lg` | Menus, popovers, hover tips |
| 4 | `shadow-2xl` | Dialogs and modals |
| Float | `--shadow-float` | Floating layers over the chat (dark mode adds a ring) |
| Focus | 2px `--accent` outline, 2px offset (`:focus-visible`) | Every interactive element |

The composer and the search chip use Liquid Glass (`src/components/Glass.tsx`): no border and no fill of their own, a soft `0 0 18px` shadow, `glass-hover` for the hover step.

## Shapes

Source: `src/styles/design-tokens.css` (`--radius-*`), `src/tailwind-theme.css` (`--radius`), the `rounded-*` classes in `src/components/ui.tsx`.

`rounded` 4px (tags), `rounded-md` 8px (buttons, inputs, rows, chips), `rounded-lg` 12px (cards, search chip, composer buttons), `rounded-xl` 16px (rail, sidebar, composer, the grouped Settings box), 24px (large panels), `rounded-full` (badges, send button, avatars). In code `--radius-sm/md/lg/xl` are 6/8/12/16px.

## Components

The shared components live in `src/components/ui.tsx`. Apps import a subset of them through `@kirocrew/app-sdk/ui`; its export list is `src/kirocrew-ui/index.ts`. Rules for using them: [frontend-conventions § Shared components](docs/frontend-conventions.md#shared-components).

- **Buttons:** `<Btn>` (default, `primary`, `danger`), `<SendBtn>`, `<IconButton>` / `<IconButtonGroup>`.
- **Cards and headers:** `<Card>`, `<CardTitle>`, `<StatCard>`, `<PageHeader>`, `<PanelSectionHeader>`, `<EmptyState>`.
- **Forms:** `<Input>`, `<SearchInput>`, `<Toggle>`, `<Select>`, `<SegmentedControl>`; Radix-based `field`, `label`, `form`, `native-select`, `select` in `src/components/ui/`.
- **Feedback:** `<ErrorNotice>`, `<Badge>`, `<SourceBadge>`, `<Skeleton>`, `<ContentSkeleton>`, `<InfoTip>`, `progress`.
- **Overlays:** `<Modal>`, `dialog`, `dropdown-menu`, `context-menu`, `popover` (Radix wrappers in `src/components/ui/`).
- **Navigation and data:** `tabs`, `table`, `separator`, `collapsible`.
- **Settings:** `SettingsSection`, `SettingsCard`, `SettingsInput`, `SettingsToggle`, `SettingsSelect`.
- **Shell parts:** `NavItem` (`src/shell/nav/navRow.tsx`), `SessionRow` (`src/pages/chat-sidebar/SessionRow.tsx`), the composer (`src/components/ChatInput.tsx`).

A button is 30px high with `rounded-md` and a 13px label; hover steps the fill, disabled dims it.

States every control defines: default, hover, focus-visible, active/pressed, disabled. A row in a list adds selected (`bg-accent-subtle`, `text-text-strong`).

## Do's and Don'ts

The rules for building a screen are not repeated in this file. They live where the checks that cite them can find them:

- [`AGENTS.md`](AGENTS.md): what to read before touching an area, and the rules every change follows.
- [theming-contract](docs/theming-contract.md): themes, tokens, stable class hooks.
- [frontend-conventions](docs/frontend-conventions.md): shared components, accessibility, styling, animation, UI copy and the typography scale.

For the visual shape of a screen, see Overview ("Key characteristics") and the sections above.

## Responsive Behavior

Source: `website/docs/narrow-viewport.md` and the breakpoints in `src/tailwind-theme.css`.

| Name | Width | Change |
|---|---|---|
| Phone | below 768px | The rail becomes a drawer opened from the top bar; the top bar keeps two controls |
| Desktop | 768px and up | Full shell; the rail can be collapsed by the user to its 58px icon card |

768px is the fallback, not the only rule. A touch-first device (coarse primary pointer, no hover) takes the form its browser or the person asks for, at any width: Settings > Display > View > Touch screen layout set to Phone layout, or Automatic with a browser in mobile mode, keeps the phone shell above 768px (an unfolded foldable at about 950px). Desktop layout, and Automatic in a desktop-mode browser, leave the width to decide. A device with a mouse always uses the width. Source: `src/lib/touchLayoutForm.ts`, `src/hooks/useIsMobile.ts`.

Touch targets are at least 24px (WCAG 2.5.8). Gutters, page zoom and touch gestures: [narrow-viewport](docs/narrow-viewport.md).

## Design source

Community resources, not maintained in this repository. The code stays the source of truth.

- **Figma:** [Kiro Crew Design System](https://www.figma.com/community/file/1715709999151605414/kirocrew-design-system), a community file built from the code.
- **Documentation site:** [kirocrew.bakikaradeniz.com](https://kirocrew.bakikaradeniz.com), a community site that renders the tokens, themes and shared components from the same source files.

## Related documents

[frontend-conventions](docs/frontend-conventions.md) (components, accessibility, styling, animation) · [theming-contract](docs/theming-contract.md) (themes, stable class hooks) · [page-layout](docs/page-layout.md) · [narrow-viewport](docs/narrow-viewport.md) · [i18n-catalog](docs/i18n-catalog.md) · [decisions](../docs/decisions/README.md)
