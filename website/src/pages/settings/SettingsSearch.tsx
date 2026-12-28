import { useCallback, useContext, useEffect, useMemo, useRef, useState, type ChangeEvent } from 'react'
import { useNavigate } from 'react-router-dom'
import { useSettingsSearchGovernance } from '../../components/commandPalette/useSettingsSearchGovernance'
import { Search } from 'lucide-react'
import { SETTINGS_REGISTRY } from '../../components/commandPalette/settingsRegistry.gen'
import {
  scoreSettingEntry,
  settingEntryOffered,
  type SettingsSearchGovernance,
} from '../../components/commandPalette/settingsSearchCore'
import { settingsRoute } from '../../components/commandPalette/settingsRoute'
import { settingsSubtitle } from '../../components/commandPalette/settingsTabLabel'
import type { SettingEntry } from '../../components/commandPalette/settingsTypes'
import { makeScoreThenNameComparator } from '../../utils/fuzzyMatch'
import { useListKeyboardNav } from '../../hooks/useListKeyboardNav'
import { useCrewMode, usePreviewFlagRevision } from '../../hooks/usePreviewFlag'
import { SidePanelDockContext } from '../../components/SidePanelLayout'
import { SearchInput } from '../../components/ui'
import { i18nT } from '../../i18n/t'
import { useLanguageGeneration } from '../../i18n/useLanguageGeneration'

/**
 * SettingsSearch — in-page search over SETTINGS_REGISTRY. On desktop it is the
 * Settings sidebar-top slot (SidePanelLayout's `navTop`, dock 'nav'), pinned
 * above the tab list; on the narrow layout it is the floating bottom capsule
 * (`headerRight` + dock 'bottom-float').
 *
 * Search and ranking are the command palette's, literally: both surfaces call
 * `scoreSettingEntry` in settingsSearchCore, so a query ranks identically here
 * and in Search Everywhere, and every keyword/scoring fix lands once for both.
 * The corpus carries the LOCALIZED label and tab name, so non-English users
 * can search in their own language while the English keyword overlay keeps
 * working.
 *
 * Activation stays inside the page: navigating to `settingsRoute(entry)`
 * REPLACES the query string with a fresh set of params (tab + entry.params +
 * highlight) — stale params from the previous tab (channel=, section=, …)
 * cannot ride along and stop the target panel from mounting. The highlight
 * param hands off to `useSettingHighlight`, which SettingsPage already mounts
 * to scroll to and flash the target row.
 */

/** Dropdown cap. Enough to show every plausible hit for a specific query
 *  without the menu growing past its max height into a second scroller. */
const MAX_RESULTS = 12

const LISTBOX_ID = 'settings-search-results'

interface Match {
  entry: SettingEntry
  /** Label as rendered in the active locale — what the row displays. */
  label: string
  score: number
}

const compareMatches = makeScoreThenNameComparator<Match>(
  m => m.score,
  m => m.label,
)

function searchSettings(query: string, governance: SettingsSearchGovernance): Match[] {
  const out: Match[] = []
  for (const entry of SETTINGS_REGISTRY) {
    if (!settingEntryOffered(entry, governance)) continue
    const s = scoreSettingEntry(query, entry)
    if (!s) continue
    out.push({ entry, label: s.localizedLabel, score: s.score })
  }
  out.sort(compareMatches)
  return out.slice(0, MAX_RESULTS)
}

export default function SettingsSearch() {
  const navigate = useNavigate()
  const [query, setQuery] = useState('')
  // Escape/blur/outside-click dismiss the dropdown without clearing the text;
  // any edit re-opens it. Tracked separately from the query so a dismissed
  // dropdown stays closed while the input still shows what was typed.
  const [dismissed, setDismissed] = useState(false)
  const rootRef = useRef<HTMLDivElement>(null)

  // The governance every settings search shares, so this search and the panels
  // it lands on hide a row together.
  const governance = useSettingsSearchGovernance()
  // `settingEntryOffered` reads preview flags (Display > Explore, Session
  // Environments), so a flipped switch must rerun the open search too.
  const previewRev = usePreviewFlagRevision()
  // And reads conductor mode, which turns on once the gateway's edition lock is known.
  const crewMode = useCrewMode()
  // And reads the active locale's search words, so a language switch reruns it.
  const languageGen = useLanguageGeneration()

  const q = query.trim()
  const results = useMemo(
    () => (q ? searchSettings(q, governance) : []),
    // The revisions are invalidation tokens: the flags live in localStorage and
    // the locale lives in i18next.
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [q, governance, previewRev, crewMode, languageGen],
  )
  const open = q.length > 0 && !dismissed

  const activate = useCallback((m: Match) => {
    // settingsRoute builds the full deep link (tab + entry.params + highlight)
    // and navigation REPLACES the query string, so stale params from the
    // previous tab (channel=, section=, …) cannot ride along and stop the
    // target panel from mounting. useSettingHighlight (mounted by
    // SettingsPage) scrolls to the row, flashes it, then strips the param.
    navigate(settingsRoute(m.entry))
    setQuery('')
  }, [navigate])

  const close = useCallback(() => setDismissed(true), [])

  // Shared Arrow/Enter/Escape handling. Escape closes the dropdown only —
  // focus never leaves the input, so the user can keep typing.
  const { selected, setSelected, itemRefs, hoverSelect } = useListKeyboardNav({
    open,
    count: results.length,
    wrap: true,
    onChoose: i => { const m = results[i]; if (m) activate(m) },
    onClose: close,
  })

  // New query → selection back to the top, so Enter always takes the best match.
  useEffect(() => {
    if (open) setSelected(0)
  }, [q, open, setSelected])

  // Click-outside closes (same document-mousedown pattern as ProjectPicker).
  // Row clicks land inside rootRef, so they never trip this.
  useEffect(() => {
    if (!open) return
    const handler = (e: MouseEvent) => {
      if (rootRef.current && !rootRef.current.contains(e.target as Node)) close()
    }
    document.addEventListener('mousedown', handler)
    return () => document.removeEventListener('mousedown', handler)
  }, [open, close])

  // In the mobile root list's floating bottom capsule the host owns the
  // chrome (border, blur, capsule shape), so the input goes full-width and
  // borderless — and the results panel opens UPWARD: anchored to the bottom
  // of the screen, a downward panel would be off-screen.
  const dock = useContext(SidePanelDockContext)
  const floating = dock === 'bottom-float'
  // Desktop sidebar-top slot: full-width boxed input, dropdown opens downward
  // and spans the rail (left-0 right-0) so it stays inside the 200px sidebar
  // rather than spilling into the clipped content area.
  const inNav = dock === 'nav'

  const inputProps = {
    type: 'text',
    role: 'combobox',
    'aria-label': i18nT('pages.settingsPage.search.aria_label'),
    'aria-expanded': open,
    'aria-controls': LISTBOX_ID,
    'aria-activedescendant': open && results.length > 0 ? `settings-search-option-${selected}` : undefined,
    placeholder: i18nT('pages.settingsPage.search.placeholder'),
    value: query,
    onChange: (e: ChangeEvent<HTMLInputElement>) => { setQuery(e.target.value); setDismissed(false) },
    // Choosing a row never blurs: rows activate on mousedown and
    // preventDefault, so a genuine blur means focus left the widget.
    onBlur: close,
  }

  return (
    // `settings-search` (index.css) turns the boxed input's `focus-ring` neutral:
    // Settings is where the user hunts for a switch, and its desktop search bar
    // keeps a focus ring (darker border, soft neutral halo) that is never the
    // theme colour; the mobile glass capsule shows no focus change at all.
    <div ref={rootRef} className="settings-search relative shrink-0">
      {floating ? (
        // The capsule host owns the chrome, so this input stays borderless;
        // SearchInput has no way to drop its own box.
        <>
          <Search className="absolute left-2.5 top-1/2 -translate-y-1/2 w-3.5 h-3.5 text-muted pointer-events-none" />
          <input
            {...inputProps}
            // focus-cue-ok: maintainer decision -- the SidePanelLayout glass
            // capsule holding this input does not change on focus (no ring, no
            // colour step, no shadow step, never the accent), in glass mode and
            // in the solidifying fallbacks alike; the caret is the indicator.
            // The ancestor sits in another file, so the gate can't see it.
            className="w-full bg-transparent border-none rounded-full pl-8 pr-4 py-2.5 text-[14px] text-text placeholder:text-muted focus:outline-hidden"
          />
        </>
      ) : (
        <SearchInput {...inputProps} className={inNav ? 'w-full' : 'w-44 sm:w-56'} />
      )}
      {open && (
        <div
          id={LISTBOX_ID}
          role="listbox"
          aria-label={i18nT('pages.settingsPage.search.aria_label')}
          // In the nav the panel is only as wide as the 200px rail, so rows run
          // taller than in the w-80 header panel; it gets more height (bounded
          // by the viewport) so a broad query still shows a screenful of hits.
          className={`absolute overflow-y-auto bg-card border border-border rounded-lg shadow-lg z-50 py-1 ${floating
            ? 'max-h-80 bottom-full mb-2 left-0 right-0'
            : inNav
            ? 'max-h-[min(60vh,28rem)] top-full mt-1 left-0 right-0'
            : 'max-h-80 right-0 top-full mt-1 w-80 max-w-[calc(100vw-2rem)]'}`}
        >
          {results.length === 0 ? (
            <div className="px-3 py-3 text-[12px] text-muted">{i18nT('pages.settingsPage.search.no_results')}</div>
          ) : results.map((m, i) => {
            const subtitle = settingsSubtitle(m.entry)
            return (
              <div
                key={m.entry.id}
                id={`settings-search-option-${i}`}
                role="option"
                aria-selected={i === selected}
                tabIndex={-1}
                ref={el => { itemRefs.current[i] = el }}
                className={`px-3 py-2 cursor-pointer transition-colors ${i === selected ? 'bg-accent-subtle' : 'hover:bg-bg-hover'}`}
                onMouseMove={e => hoverSelect(i, e)}
                onMouseDown={e => { e.preventDefault(); activate(m) }}
              >
                {/* The narrow nav rail wraps instead of truncating, but bounded:
                    label to two lines, subtitle (tab + help text) to one, so a
                    long description cannot turn one hit into a screenful. The
                    clamp is visual only: the full text stays in the DOM (the
                    option's accessible name), and `title` shows it on hover. */}
                <div
                  className={`text-[13px] font-medium text-text-strong ${inNav ? 'line-clamp-2 break-words' : 'truncate'}`}
                  title={inNav ? m.label : undefined}
                >{m.label}</div>
                <div
                  className={`text-[11px] text-muted ${inNav ? 'line-clamp-1 break-words' : 'truncate'}`}
                  title={inNav ? subtitle : undefined}
                >{subtitle}</div>
              </div>
            )
          })}
        </div>
      )}
    </div>
  )
}
