/**
 * Settings -> Security -> Denied commands: each rule's scope stop. A rule applies
 * in every mode from Normal up to its stop (its card shows there and that mode
 * does not answer it) and is skipped above it; Off turns it off. The row shows the
 * stop as a short chip and the slider when expanded; "Set all rules" moves every
 * rule that has a stop at once. YOLO asks for nothing but the rules held for a person
 * (`scope_held`) and those the policy holds there, so no other rule's slider reaches
 * it (`scope_max`). A held rule, and one with no override card (`scope_fixed`), keep
 * their switch. Server: `security.deny_scope`.
 */
import { useRef, useState } from 'react'
import { Lock, SlidersHorizontal } from 'lucide-react'
import { Btn, Checkbox, Slider } from '../../components/ui'
import Modal from '../../components/Modal'
import {
  DENY_SCOPE_STOPS, type DenyScopeStop, type DeniedCommandRule, type DeniedCommandsData, type DeniedUserRule,
} from '../../api/client/security'
import { i18nT } from '../../i18n/t'
import { fmtNumber } from '../../i18n/format'

/** The stop a rule turned on with no stop of its own has (`deny_scope.DEFAULT_STOP_*`). */
export const DEFAULT_DENY_STOP: DenyScopeStop = 'trust'

/** Literal call sites so the static key checker sees every key. */
export function stopLabel(stop: DenyScopeStop): string {
  switch (stop) {
    case 'off': return i18nT('pages.settings.securityPanel.denyScope.stop_off')
    case 'normal': return i18nT('pages.settings.securityPanel.denyScope.stop_normal')
    case 'approve_for_me': return i18nT('pages.settings.securityPanel.denyScope.stop_approve_for_me')
    case 'trust': return i18nT('pages.settings.securityPanel.denyScope.stop_trust')
    case 'yolo': return i18nT('pages.settings.securityPanel.denyScope.stop_yolo')
  }
}

/** What a rule at *stop* does, in plain words (shown under the slider). */
export function stopPhrase(stop: DenyScopeStop): string {
  switch (stop) {
    case 'off': return i18nT('pages.settings.securityPanel.denyScope.stop_phrase_off')
    case 'normal': return i18nT('pages.settings.securityPanel.denyScope.stop_phrase_normal')
    case 'approve_for_me': return i18nT('pages.settings.securityPanel.denyScope.stop_phrase_approve_for_me')
    case 'trust': return i18nT('pages.settings.securityPanel.denyScope.stop_phrase_trust')
    case 'yolo': return i18nT('pages.settings.securityPanel.denyScope.stop_phrase_yolo')
  }
}

/** Whether *rule* has a stop the owner can move (a gateway before scopes sends none). A
 *  rule held for a person asks on every call in every mode, so it is only on or off. */
export function hasMovableStop(rule: DeniedCommandRule | DeniedUserRule): boolean {
  return rule.scope !== undefined && !rule.scope_fixed && !rule.scope_held
}

/** The chip a row shows: what the rule's stop does in plain words, YOLO in the danger color. */
export function ScopeChip({ stop }: { stop: DenyScopeStop }) {
  const tone = stop === 'yolo' ? 'text-danger border-danger/40' : stop === 'off' ? 'text-muted border-border' : 'text-text border-border'
  return (
    <span className={`shrink-0 rounded border px-1.5 py-0.5 text-[11px] ${tone}`} data-testid="deny-scope-chip">
      {stopPhrase(stop)}
    </span>
  )
}

/** *stop* raised to *min* (the policy's lowest stop for a rule that is on); Off stays Off. */
export function atLeast(stop: DenyScopeStop, min: DenyScopeStop | undefined): DenyScopeStop {
  if (stop === 'off' || !min) return stop
  return DENY_SCOPE_STOPS.indexOf(stop) < DENY_SCOPE_STOPS.indexOf(min) ? min : stop
}

/** The keys that move or pick a stop on the slider. */
const stopKeys = /^(Arrow(Left|Right|Up|Down)|Home|End|Page(Up|Down))$/
/** The keys that step the slider down one stop. */
const stepDownKeys = /^(ArrowLeft|ArrowDown|PageDown)$/

/** The stop slider, from Off to *maxStop*, with its stop names under the track. A stop
 *  between Off and *minStop* (the policy's lowest stop) snaps up to *minStop*, and a
 *  lock line says why. */
export function ScopeSlider({ value: committed, onChange, onPick, label, disabled, markerDefault, minStop, maxStop = 'yolo' }: { value: DenyScopeStop; onChange: (next: DenyScopeStop) => void; onPick?: () => void; label: string; disabled?: boolean; markerDefault?: boolean; minStop?: DenyScopeStop; maxStop?: DenyScopeStop }) {
  const stops = DENY_SCOPE_STOPS.slice(0, DENY_SCOPE_STOPS.indexOf(maxStop) + 1)
  const locked = minStop !== undefined && minStop !== 'off' && minStop !== 'normal'
  // Dragging moves the knob only; the stop is sent once, when the reader lets
  // go (pointer up, key up or blur), so a drag across stops writes once.
  const [draft, setDraft] = useState<DenyScopeStop | null>(null)
  const value = draft ?? committed
  // Set by a step-down key just before the slider reports its move.
  const keyStepDown = useRef(false)
  const commit = () => {
    if (draft !== null && draft !== committed) onChange(draft)
    setDraft(null)
  }
  return (
    // onPick: a press or a stop key on the slider, even on the stop it already shows.
    // eslint-disable-next-line jsx-a11y/no-noninteractive-element-interactions -- the slider inside is the control; these only commit its release
    <div
      role="group"
      // The default mark is drawn above the track.
      className={markerDefault ? 'max-w-[520px] pt-3' : 'max-w-[520px]'}
      onPointerUp={() => { commit(); onPick?.() }}
      onKeyDownCapture={e => { keyStepDown.current = stepDownKeys.test(e.key) }}
      // A key the slider did not act on (disabled, or already at Off) must not
      // leave the flag set for a later pointer press.
      onPointerDownCapture={() => { keyStepDown.current = false }}
      onKeyUp={e => { keyStepDown.current = false; commit(); if (stopKeys.test(e.key)) onPick?.() }}
      onBlur={commit}
    >
      <Slider
        value={DENY_SCOPE_STOPS.indexOf(value)}
        onChange={i => {
          const proposed = DENY_SCOPE_STOPS[i]
          // A step-down key into the locked stops goes past them to Off, so the
          // arrow keys still reach Off. A pointer on a locked stop snaps up.
          const skip = keyStepDown.current && atLeast(proposed, minStop) !== proposed
          keyStepDown.current = false
          setDraft(skip ? 'off' : atLeast(proposed, minStop))
        }}
        min={0}
        max={stops.length - 1}
        step={1}
        disabled={disabled}
        formatValue={i => stopLabel(DENY_SCOPE_STOPS[i])}
        aria-label={label}
        {...(markerDefault && { markerValue: DENY_SCOPE_STOPS.indexOf(DEFAULT_DENY_STOP), markerLabel: i18nT('pages.settings.securityPanel.denyScope.default_mark') })}
      />
      {/* Half a step at each end and a whole one between, so each name sits under its tick;
          on a phone a column keeps its longest word. */}
      <div
        className="mt-1 grid gap-x-1 text-center text-[11px] *:justify-self-center *:first:justify-self-start *:last:justify-self-end"
        style={{ gridTemplateColumns: stops.map((_, i) => i === 0 || i === stops.length - 1 ? '1fr' : '2fr').join(' ') }}
        aria-hidden="true"
      >
        {stops.map(stop => atLeast(stop, minStop) !== stop ? (
          // A stop the policy locks: struck out, with the same lock as the line below.
          <span key={stop} className="inline-flex items-center gap-0.5 text-muted line-through" data-testid="deny-scope-locked-stop">
            <Lock size={9} aria-hidden="true" />
            {stopLabel(stop)}
          </span>
        ) : (
          <span key={stop} className={stop === 'yolo' ? 'text-danger' : stop === value ? 'text-text font-semibold' : 'text-muted'}>
            {stopLabel(stop)}
          </span>
        ))}
      </div>
      {/* Moving right makes the rule ask in more modes. */}
      <div className="mt-1 flex justify-between gap-3 text-[11px]">
        <span className="text-text" data-testid="deny-scope-phrase">{stopPhrase(value)}</span>
        <span className="text-muted shrink-0" aria-hidden="true">{i18nT('pages.settings.securityPanel.denyScope.stricter')}</span>
      </div>
      {minStop && locked && (
        <p className="mt-1 flex items-center gap-1 text-[11px] text-muted" data-testid="deny-scope-min-lock">
          <Lock size={11} aria-hidden="true" />
          {/* Off stays allowed below the minimum; at the top stop there is no "and higher". */}
          {minStop === maxStop
            ? i18nT('pages.settings.securityPanel.denyScope.min_lock_top', { off: stopLabel('off'), stop: stopLabel(minStop) })
            : i18nT('pages.settings.securityPanel.denyScope.min_lock', { off: stopLabel('off'), stop: stopLabel(minStop) })}
        </p>
      )}
      {value === 'yolo' && (
        <p className="mt-1 text-[11px] text-danger">{i18nT('pages.settings.securityPanel.denyScope.yolo_true')}</p>
      )}
    </div>
  )
}

/** "Set all rules": a dialog with one slider that states how many rules change
 *  before Apply, which waits for a pick; rules that are off stay off unless the
 *  pick is Off, which also asks for the weakens-protection acknowledgment. */
export function SetAllRules({ dc, busy, onApply }: { dc: DeniedCommandsData | undefined; busy: boolean; onApply: (stop: DenyScopeStop) => void }) {
  const [open, setOpen] = useState(false)
  const [target, setTarget] = useState<DenyScopeStop>(DEFAULT_DENY_STOP)
  // Apply waits until the owner has picked a stop: opening the dialog moves nothing.
  const [picked, setPicked] = useState(false)
  const [ack, setAck] = useState(false)
  const rules: Array<DeniedCommandRule | DeniedUserRule> = [...(dc?.builtins ?? []), ...(dc?.user_added ?? [])]
  const movable = rules.filter(hasMovableStop)
  // Only a rule held for a person, or by the policy, asks in YOLO; an older gateway sends no bound.
  const maxStop: DenyScopeStop = movable.every(r => r.scope_max !== undefined) ? DEFAULT_DENY_STOP : 'yolo'
  // The server moves only the rules that are on; a rule left off stays off. Off turns them all off.
  const targeted = target === 'off' ? movable : movable.filter(r => r.scope !== 'off')
  // The stop each rule shows after Apply, as the server reads it back (a rule that
  // shares a pattern shows the strictest of them); an older gateway sends none, so
  // the pick raised to the rule's own minimum stands in.
  const after = (r: DeniedCommandRule | DeniedUserRule): DenyScopeStop | undefined =>
    r.scope_after?.[target] ?? (targeted.includes(r) ? atLeast(target, r.scope_min) : r.scope)
  const moves = rules.filter(r => after(r) !== r.scope)
  // Apply stays open at zero: a rule's own stop can move while a stricter rule with
  // its pattern keeps the row where it is, and the snapshot does not show own stops.
  const changed = moves.length
  // Rules the policy holds above the pick, grouped by the stop they show instead:
  // only a stop a policy minimum sets, so a line never names the policy for a stop
  // it did not set. The server reads it for every rule a pattern names (a custom
  // pattern can spell a built-in's id); an older gateway's rows fall back to the
  // rules with the same pattern.
  const held = new Map<DenyScopeStop, number>()
  for (const r of moves) {
    const to = after(r)
    const byPolicy = r.scope_after_held?.[target] ?? rules.some(o => o.pattern === r.pattern && o.scope_min === to)
    if (to && to !== target && byPolicy) held.set(to, (held.get(to) ?? 0) + 1)
  }
  const close = () => { setOpen(false); setAck(false); setPicked(false); setTarget(DEFAULT_DENY_STOP) }
  const apply = () => { onApply(target); close() }
  return (
    <>
      <Btn onClick={() => setOpen(true)} disabled={!dc || movable.length === 0}>
        <SlidersHorizontal size={14} />
        {i18nT('pages.settings.securityPanel.denyScope.set_all')}
      </Btn>
      <Modal
        open={open}
        onClose={close}
        guideTrustRoot
        title={i18nT('pages.settings.securityPanel.denyScope.set_all')}
        maxWidth={560}
        footer={
          <>
            <Btn onClick={close}>{i18nT('pages.settings.securityPanel.cancel')}</Btn>
            <Btn danger={target === 'off'} primary={target !== 'off'} disabled={busy || !picked || (target === 'off' && !ack)} onClick={apply}>
              {i18nT('pages.settings.securityPanel.denyScope.apply_all', { stop: stopLabel(target) })}
            </Btn>
          </>
        }
      >
        <ScopeSlider value={target} onChange={next => { setTarget(next); setAck(false) }} onPick={() => setPicked(true)} label={i18nT('pages.settings.securityPanel.denyScope.set_all')} maxStop={maxStop} markerDefault />
        <p className="mt-3 text-[13px] text-text" data-testid="deny-scope-set-all-count">
          {i18nT('pages.settings.securityPanel.denyScope.set_all_count', {
            phrase: stopPhrase(target),
            // Every rule that changes, the held ones included; the held lines break it down.
            changed: fmtNumber(changed),
            total: fmtNumber(rules.length),
            kept: fmtNumber(rules.length - changed),
          })}
        </p>
        {DENY_SCOPE_STOPS.filter(stop => held.has(stop)).map(stop => (
          <p key={stop} className="mt-1 flex items-center gap-1 text-[13px] text-muted" data-testid="deny-scope-set-all-held">
            <Lock size={12} aria-hidden="true" />
            {i18nT('pages.settings.securityPanel.denyScope.set_all_held', {
              phrase: stopPhrase(stop),
              count: fmtNumber(held.get(stop) ?? 0),
            })}
          </p>
        ))}
        {target === 'off' && (
          <label className="flex items-center gap-2.5 mt-3 cursor-pointer">
            <Checkbox checked={ack} onChange={e => setAck(e.target.checked)} />
            <span className="text-[13px] text-text">{i18nT('pages.settings.securityPanel.i_understand_this_weakens_kirocrew_s_protection')}</span>
          </label>
        )}
      </Modal>
    </>
  )
}
