import { Select, SelectTrigger, SelectValue, SelectContent, SelectItem } from './ui/select'
import { NativeSelect, NativeSelectOption } from './ui/native-select'
import { useIsTouchDevice } from '../hooks/useIsTouchDevice'
import { SourceBadge } from './ui'
import { forwardRef, type ForwardedRef } from 'react'
import { ChevronDown } from 'lucide-react'
import { forwardUiLocation } from '../uiLocations/uiLocation'
import { cn } from '../lib/utils'

/**
 * Thin Radix Select wrapper with the retired StyledSelect's props shape.
 *
 * Shared by SettingsSelect (settings pages) and the standalone dropdowns in
 * PublishHub / ArtifactDeployPage / KiroCrewAgentsPage. Holds the sentinel
 * plumbing in one place:
 *
 * - Radix reserves value '' for "no selection", but callers legitimately use
 *   '' as a real option value (mic "System default", per-row deploy profile).
 *   '' maps to EMPTY_VALUE_SENTINEL on the way in and back on the way out.
 * - `clearLabel` reproduces StyledSelect's selectable placeholder row: a top
 *   item that sets '' and renders in the trigger while value is ''.
 * - `action` reproduces the "+ New workspace…" row: selecting it fires
 *   action.onSelect instead of onChange.
 *
 * ON TOUCH DEVICES THIS RENDERS `ui/native-select` INSTEAD of the Radix popup,
 * because the popup's list is a `position:fixed` overflow scroller inside a
 * scroll lock and a finger drag does not reliably move it on iOS Safari — a
 * 40-row list like the STT language codes is then unreachable past the first
 * screenful.
 *
 * shadcn ships the two as separate components and leaves the choice to each
 * call site. The choice is made HERE instead, on purpose: this wrapper is
 * already the single choke point every dropdown in Settings goes through, and
 * ~30 call sites each having to remember the touch case is ~30 chances to
 * reintroduce the bug. A caller that wants styled option rows — the one thing
 * the native list cannot do — asks for them with `optionBadges`, and gets the
 * text form on touch instead. Optional identity icons decorate desktop rows;
 * on touch, the selected icon sits beside the native control, whose options
 * stay text.
 */

const EMPTY_VALUE_SENTINEL = '\u0000simple-select-empty'
const ACTION_SENTINEL = '\u0000simple-select-action'

export interface SimpleSelectProps {
  options: string[]
  /** Optional display labels for each option (same order as options). Falls back to the option value. */
  optionLabels?: string[]
  /** Decorative identity icons in option order. Text labels remain the accessible
   * names and typeahead values. Touch keeps the native list plus the selected icon. */
  optionIcons?: React.ReactNode[]
  /** Muted text after a row's label in the open list (same order as `options`),
   *  e.g. a key that tells two rows with the same label apart; leave an entry
   *  undefined for a row with nothing to add. The native list appends it after
   *  a space, since an `<option>` holds plain text only. */
  optionNotes?: (string | undefined)[]
  /** A second line under a row's label in the open list, in muted smaller text
   *  (same order as `options`); undefined for a row with none. One line
   *  only. The native list appends it after " — ". It joins the row's text, so
   *  a screen reader reads it after the label, once. */
  optionSublines?: (string | undefined)[]
  /** Rows shown but not pickable (same order as `options`), e.g. a mode this
   *  field cannot hold; say why in that row's `optionSublines` entry. */
  optionDisabled?: boolean[]
  /** Let each `optionSublines` line wrap instead of cutting it with an ellipsis,
   *  for descriptions a narrow list must still show whole. */
  wrapSublines?: boolean
  value: string
  onChange: (value: string) => void
  /** Optional action at top of dropdown (e.g. "+ New workspace…"). Fires onSelect instead of onChange. */
  action?: { label: string; onSelect: () => void }
  /** Selectable top row that clears the value to '' and shows in the trigger while value is ''. */
  clearLabel?: string
  /** Trigger text when the current value has no matching option (legacy values). */
  triggerFallback?: string
  /** Show `optionLabels` only in the open list, keeping the collapsed trigger to
   *  the bare option value. For a label that distinguishes entries while you are
   *  CHOOSING (e.g. a template's source) but only repeats itself once chosen —
   *  the agent-template pane states the same fact on the line below its dropdown.
   *  Honoured on the Radix path only: on touch the trigger IS the selected
   *  `<option>`, so the label is unavoidably visible there. */
  labelsInListOnly?: boolean
  /** What the closed trigger shows for the selected option, in place of its list
   *  label (a short name where the list row spells out more). Pointer path only:
   *  a native select always shows its option text. */
  triggerContent?: React.ReactNode
  /** `title`: a borderless control that reads as a page title. `dense`: no vertical
   *  padding, for a caller whose `className` sets a small height. */
  variant?: 'title' | 'dense'
  /** Keep every plain-text row of the open list on one line: a label that does
   *  not fit is cut with an ellipsis and shows in full on hover (`title`). The
   *  full text stays in the DOM, so a screen reader still reads all of it. Radix
   *  copies the selected row's text into the collapsed trigger, where it is cut
   *  the same way; that copy takes no pointer events, so the trigger itself
   *  carries the chosen label as its `title` unless the caller passes one. For a
   *  list of free-form names (people, machines) whose length the caller cannot
   *  bound. Radix path only: a native `<option>` already shows its whole text. */
  truncateLabels?: boolean
  /** Per-option trailing badge in the open list (same order as `options`); leave
   *  an entry undefined for a row with nothing to say. `source` picks the colour,
   *  `label` is the already-translated text.
   *
   *  `note` is plain text rendered between the VALUE and the badge, for a caller
   *  that needs a word of its own on a badged row: this branch renders the bare
   *  value rather than `optionLabels`, so a label-borne word reached the native
   *  list and the typeahead only, never the open list where the choice is made.
   *  An entry with a `note` and no `label` renders the note alone, with no pill.
   *
   *  Radix path only. On touch the row IS a native `<option>`, which holds text
   *  and nothing else, so the same facts are appended as `name — label` there. The
   *  divergence is deliberate: each path gets the best form it can render. */
  optionBadges?: ({ label?: string; source?: string; hint?: string; note?: string } | undefined)[]
  disabled?: boolean
  /** Opt-in: the control is writing its own change right now. It stays focusable
   *  and in the tab order (not native `disabled`, which drops a keyboard user to
   *  the page), renders `aria-disabled` + `aria-busy` with the disabled look, and
   *  ignores picks while the write runs. Default (unset) keeps today's behaviour
   *  exactly, so no other caller changes. Distinct from `disabled`, which is
   *  "not this control's doing" (another control is busy, or it is not ready) and
   *  stays natively disabled; `busy` wins when both are set. */
  busy?: boolean
  style?: React.CSSProperties
  /** Forwarded to the trigger so a caption's `<label htmlFor>` can name it
   *  (SettingsField pairs this with its label association). Optional: the
   *  standalone dropdowns keep naming themselves via aria-label. */
  id?: string
  /** Extra classes for the TRIGGER. For a caller whose surrounding rows are
   *  denser than the default `px-3 py-2 text-sm` — the dev config table runs at
   *  `h-7 text-[13px]`, and a taller control there would change every row's
   *  height. Merged after the defaults, so it wins. */
  className?: string
  /** Extra classes for the open LIST (Radix SelectContent). The default panel is
   *  exactly the trigger's width; a caller whose trigger deliberately hugs the
   *  selected value (the template pane's header) passes a `min-w-*` here so the
   *  rows and their badges still render whole. */
  contentClassName?: string
  'aria-label'?: string
  /** Forwarded to the trigger so a helper/notice element's id can be announced
   *  with the control (the `aria-describedby` half of the label/description
   *  pair `aria-label`/`id` cover). A disabled or misconfigured control that
   *  does not say why is itself the defect, so the reason must reach a screen
   *  reader, not just sighted users. */
  'aria-describedby'?: string
  /** Runs as the open list closes, before the focus goes back to the trigger; for a
   *  pick that opens a dialog (`useMenuOpensDialog`). Radix path only: a native list
   *  never takes the focus from its select. */
  onCloseAutoFocus?: (event: Event) => void
  /** Full trigger text for controls whose visible label may be ellipsized. */
  title?: string
  /** A find_ui marker (`{...uiLocation(id)}` at the call site), forwarded to
   *  the control a person clicks: the Radix trigger, or the native `<select>`
   *  on touch. Nothing else is forwarded. */
  'data-ui-location'?: string
}

const SimpleSelect = forwardRef(function SimpleSelect({ options, optionLabels, optionIcons, optionNotes, optionSublines, optionDisabled, wrapSublines, value, onChange, action, clearLabel, triggerFallback, labelsInListOnly, triggerContent, variant, truncateLabels, optionBadges, disabled, busy, style, id, className, contentClassName, 'aria-label': ariaLabel, 'aria-describedby': ariaDescribedBy, title, onCloseAutoFocus, 'data-ui-location': uiLocationId }: SimpleSelectProps, forwardedRef: ForwardedRef<HTMLElement>) {
  const isTouch = useIsTouchDevice()
  // While busy the control refuses picks but stays focusable, so native
  // `disabled` is dropped; the refusal is carried by the `aria-*` attributes and
  // a guard on the change handler. The disabled LOOK and pointer-inertness are
  // owned by the primitive (its own `busy` prop), not restyled here, and the DOM
  // tree is identical whether or not busy is set so flipping busy never unmounts
  // the control and drops its focus. A non-busy `disabled` stays native.
  const nativeDisabled = disabled && !busy
  const busyAttrs = busy ? { 'aria-disabled': true, 'aria-busy': true } : {}
  // Spread, not a `data-ui-location={...}` attribute: the find_ui generator
  // reads every such attribute as a render site and needs a literal id there.
  const marker = forwardUiLocation(uiLocationId, forwardedRef)
  const toRadix = (v: string) => (v === '' ? EMPTY_VALUE_SENTINEL : v)
  const fromRadix = (v: string) => (v === EMPTY_VALUE_SENTINEL ? '' : v)
  // '' is selectable only when the options include it or a clearLabel row exists;
  // otherwise an empty value means "nothing selected" and the trigger shows the fallback.
  const emptySelectable = clearLabel !== undefined || options.includes('')
  const selectable = (v: string) => options.includes(v) || (v === '' && emptySelectable)
  const label = (opt: string, i: number) => {
    if (opt === '') return clearLabel ?? optionLabels?.[i] ?? '—'
    const note = optionNotes?.[i]
    const base = note ? `${optionLabels?.[i] ?? opt} ${note}` : optionLabels?.[i] ?? opt
    // A badge cannot render as text, so spell the same fact out for the paths
    // that only take a string: the native list and the collapsed trigger.
    const badge = optionBadges?.[i]
    return badge?.label ? `${base} — ${badge.label}` : base
  }
  const selectedIcon = optionIcons?.[options.indexOf(value)]

  if (isTouch) {
    // A value with no matching option (a legacy or provider-dropped setting) has
    // nowhere to live in a native list, so it gets a row of its own — otherwise
    // the browser would silently display the FIRST option and the row would read
    // as if that were the saved setting.
    const unmatched = !selectable(value)
    // Plain text is a field's value, so it is drawn the same with and without a pick: a value that
    // loads or is refused must not replace the select and drop its focus.
    const overlay = typeof triggerContent === 'string' || (triggerContent !== undefined && value !== '' && selectable(value))
    const control = (
      <NativeSelect
        id={id}
        variant={variant}
        aria-label={ariaLabel}
        aria-describedby={ariaDescribedBy}
        title={title}
        {...marker}
        {...busyAttrs}
        disabled={nativeDisabled}
        // `style` lands on the WRAPPER on both paths. It is layout intent (a flex
        // basis, a min-width), and on this path the `<select>` is `w-full` inside
        // the wrapper — a flex rule placed on it is simply inert.
        // Over a custom face the select fills the face's whole box, so every line
        // of a face that wraps opens the list; a one-line face keeps the caller's height.
        wrapperStyle={overlay ? { height: '100%' } : selectedIcon ? { flex: '1 1 0', minWidth: 0 } : style}
        className={overlay ? cn(className, 'h-full') : className}
        busy={busy}
        value={toRadix(value)}
        onChange={e => {
          if (busy) return
          const v = e.target.value
          if (v === ACTION_SENTINEL) { action?.onSelect(); return }
          onChange(fromRadix(v))
        }}
      >
        {unmatched && (
          // The row carries the CURRENT value rather than a sentinel, which is what
          // makes it need no guard: an engine that ignores `hidden` and lets the
          // user pick it reports the value that was already set, so the setting
          // cannot silently change. `hidden` rather than `disabled` because a
          // disabled option renders GREY while it is the displayed one, which reads
          // as the whole control being disabled — and hidden also keeps the slot out
          // of the picker, so the list offers only values that can be chosen.
          <NativeSelectOption value={toRadix(value)} hidden>
            {triggerFallback ?? clearLabel ?? (value || '—')}
          </NativeSelectOption>
        )}
        {action && <NativeSelectOption value={ACTION_SENTINEL}>{action.label}</NativeSelectOption>}
        {clearLabel !== undefined && !options.includes('') && (
          <NativeSelectOption value={EMPTY_VALUE_SENTINEL}>{clearLabel}</NativeSelectOption>
        )}
        {options.map((opt, i) => (
          <NativeSelectOption key={opt} value={toRadix(opt)} disabled={optionDisabled?.[i] || undefined}>{optionSublines?.[i] ? `${label(opt, i)} — ${optionSublines[i]}` : label(opt, i)}</NativeSelectOption>
        ))}
      </NativeSelect>
    )
    // A native select can only show its option text, so the caller's trigger content
    // is drawn under a transparent select that still takes the tap and opens the OS list.
    if (overlay) {
      // The select is see-through here, so the face shows its keyboard focus and that it
      // is disabled. Plain text wears the native field's box.
      const field = typeof triggerContent === 'string'
      return <div style={style} className={cn('relative min-w-0 rounded-md has-[select:focus-visible]:outline-solid has-[select:focus-visible]:outline-2 has-[select:focus-visible]:outline-accent/50', (nativeDisabled || busy) && 'opacity-40')}>
        <div aria-hidden="true" className={cn('pointer-events-none flex min-w-0 items-center', field ? 'justify-between gap-2 rounded-md border border-border bg-bg-elevated px-3 py-2 text-base text-text' : 'gap-1 px-1 text-[15px] font-semibold leading-5')}>
          {field ? <span className="min-w-0 truncate">{triggerContent}</span> : triggerContent}
          <ChevronDown className="lucide-inline shrink-0 text-muted" />
        </div>
        <div data-testid="simple-select-overlay" className="absolute inset-0 opacity-0">{control}</div>
      </div>
    }
    return selectedIcon ? <div style={style} className="flex min-w-0 items-center gap-2"><span aria-hidden="true" className="shrink-0">{selectedIcon}</span>{control}</div> : control
  }

  return (
    <div style={style}>
      <Select
        value={selectable(value) ? toRadix(value) : ''}
        onValueChange={v => {
          if (busy) return
          if (v === ACTION_SENTINEL) { action?.onSelect(); return }
          onChange(fromRadix(v))
        }}
        disabled={nativeDisabled}
      >
        <SelectTrigger id={id} aria-label={ariaLabel} aria-describedby={ariaDescribedBy} title={title ?? (truncateLabels && value !== '' && selectable(value) ? label(value, options.indexOf(value)) : undefined)} {...marker} {...busyAttrs} busy={busy} variant={variant} className={className}>
          <SelectValue placeholder={triggerFallback ?? clearLabel ?? (value || '—')}>
            {/* Children override the selected item's text. Passed only when there
                IS a selectable non-empty value, so an unset control still falls
                through to the placeholder. */}
            {value !== '' && selectable(value) ? triggerContent ?? (labelsInListOnly ? value : undefined) : undefined}
          </SelectValue>
        </SelectTrigger>
        {/* eslint-disable-next-line shadcn/require-static-classes -- forwards the caller's
            `contentClassName` prop unchanged; the lint reads the classes at each call site. */}
        <SelectContent className={contentClassName} onCloseAutoFocus={onCloseAutoFocus}>
          {action && (
            <SelectItem value={ACTION_SENTINEL} className="text-accent data-[state=checked]:bg-transparent">
              {action.label}
            </SelectItem>
          )}
          {clearLabel !== undefined && !options.includes('') && (
            <SelectItem value={EMPTY_VALUE_SENTINEL}>{clearLabel}</SelectItem>
          )}
          {options.map((opt, i) => {
            const badge = opt === '' ? undefined : optionBadges?.[i]
            const icon = optionIcons?.[i]
            return (
              // `[&>span]:min-w-0` lets the item's text slot (Radix ItemText, which
              // takes no className) shrink to the row, so the label can truncate.
              <SelectItem key={opt} value={toRadix(opt)} disabled={optionDisabled?.[i] || undefined} textValue={label(opt, i)} className={truncateLabels ? '[&>span]:min-w-0' : undefined}>
                {badge ? (
                  // `min-w-0 max-w-full` so the row can SHRINK inside a panel the
                  // viewport clamped below the caller's floor: the note truncates and
                  // the value and badge stay whole, rather than the row keeping its
                  // natural width and pushing the badge out of an overflow-hidden panel.
                  <span className="inline-flex min-w-0 max-w-full items-center gap-1.5">
                    <span className="shrink-0">{badge.note !== undefined ? opt : (optionLabels?.[i] ?? opt)}</span>
                    {/* aria-hidden for the same reason the badge is: the option's
                        accessible name stays the bare wire value, and the native
                        path carries this word through `optionLabels` instead. */}
                    {badge.note !== undefined && (
                      <span aria-hidden="true" className="min-w-0 truncate text-[12px] text-text/80">
                        {badge.note}
                      </span>
                    )}
                    {/* aria-hidden: the option's accessible name must stay the bare
                        template name — the badge text otherwise joins it and breaks
                        exact-name lookups (locators, SR "select kirocrew"). */}
                    {badge.label !== undefined && (
                      <span aria-hidden="true" className="contents">
                        <SourceBadge source={badge.source ?? ''} tone="neutral" title={badge.hint}>{badge.label}</SourceBadge>
                      </span>
                    )}
                  </span>
                ) : icon || optionSublines?.[i] ? (
                  <span className="flex min-w-0 items-center gap-2">
                    {icon && <span aria-hidden="true" className="shrink-0">{icon}</span>}
                    {optionSublines?.[i] ? (
                      <span className="min-w-0">
                        <span className="block truncate" title={label(opt, i)}>{optionNotes?.[i] ? <>{optionLabels?.[i] ?? opt} <span className="text-muted">{optionNotes[i]}</span></> : label(opt, i)}</span>
                        {/* The space keeps the label and the line two words in the row's accessible name. */}
                        {' '}<span data-option-subline className={cn('block text-[11px] leading-4 text-muted', wrapSublines ? 'whitespace-normal' : 'truncate')}>{optionSublines[i]}</span>
                      </span>
                    ) : (
                      <span className="min-w-0 truncate" title={label(opt, i)}>{optionNotes?.[i] ? <>{optionLabels?.[i] ?? opt} <span className="text-muted">{optionNotes[i]}</span></> : label(opt, i)}</span>
                    )}
                  </span>
                ) : truncateLabels ? (
                  <span className="block truncate" title={label(opt, i)}>{label(opt, i)}</span>
                ) : label(opt, i)}
              </SelectItem>
            )
          })}
        </SelectContent>
      </Select>
    </div>
  )
})
export default SimpleSelect
