/**
 * Settings -> Security -> Denied commands: the built-in rules grouped by
 * category, the user's own deny patterns (sortable, each editable in a dialog)
 * and their add input, and the policy-pinned and floor-locked tooltip keys the
 * governance rows reuse. One of the sections `SecurityPanel.tsx` composes.
 */
import { useEffect, useMemo, useRef, useState, type RefObject } from 'react'
import { useQuery, useMutation, useQueryClient, useIsMutating } from '@tanstack/react-query'
import { motion } from 'framer-motion'
import { Lock, AlertTriangle, ArrowDownAZ, ChevronRight, ChevronDown, MoreHorizontal, Pencil, Plus, Trash2 } from 'lucide-react'
import { useImeGuard } from '../../hooks/useImeGuard'
import { useMenuOpensDialog } from '../../hooks/useMenuOpensDialog'
import { useReducedMotion } from '../../hooks/useReducedMotion'
import { Badge, Btn, IconButton, Input, Toggle, Checkbox } from '../../components/ui'
import { DropdownMenu, DropdownMenuTrigger, DropdownMenuContent, DropdownMenuItem } from '../../components/ui/dropdown-menu'
import { SettingsSection, SettingsCard } from '../../components/settings'
import Modal from '../../components/Modal'
import InfoTip from '../../components/InfoTip'
import {
  api, type DeniedCommandsData, type DeniedCommandRule, type DeniedUserRule,
} from '../../api/client'
import { i18nT } from '../../i18n/t'
import { compareText, fmtNumber } from '../../i18n/format'
import ErrorNotice from '../../components/ErrorNotice'
import { OwnerOnlyNotice } from '../../components/OwnerOnly'
import { useOwnerOnlyAction } from '../../hooks/sharedCrew/useOwnerOnlyAction'
import { trustFailureMessage } from './SecurityPanelTrust'
import { ScopeChip, ScopeSlider, SetAllRules, hasMovableStop } from './SecurityPanelDenyScope'
import type { DenyScopeStop } from '../../api/client/security'

/** Tooltip on every control an enterprise policy pins. A catalog KEY, resolved at each
 *  of its three render sites for the reason given on `FEATURE_LABEL_KEY`
 *  (SecurityPanelLayers.tsx): at module scope `i18nT()` would resolve once at boot. */
export const PINNED_TOOLTIP_KEY = 'pages.settings.securityPanel.pinned_by_policy'
const FLOOR_TOOLTIP_KEY = 'pages.settings.securityPanel.enforced_by_floor'
const PROFILE_TOOLTIP_KEY = 'pages.settings.securityPanel.pinned_by_profile'

/** A rule is locked (forced-on, non-toggleable) when governance pins it for every
 *  session or an always-on floor enforces it. A rule a governance profile alone
 *  pins holds only for the sessions bound to that profile, so it shows the
 *  owner's own choice: off, it is a live switch the owner can turn on; on, it is
 *  locked, since the API refuses its disable. `lock_reason` picks the tooltip. */
function isRuleLocked(rule: DeniedCommandRule): boolean {
  if (rule.lock_reason === 'profile') return rule.enabled
  return rule.pinned || rule.lock_reason === 'floor'
}

/* ── Denied Commands ── */

/** Human-readable category header, e.g. "aws-destructive" → "Aws Destructive". */
function categoryLabel(category: string): string {
  return category
    .split('-')
    .map(w => (w ? w[0].toUpperCase() + w.slice(1) : w))
    .join(' ')
}

/** The mutation key of every write to a rule's stop or on/off state. */
const RULE_STATE_WRITE = ['denied-commands', 'rule-state-write']

/** A single built-in denied-command rule row (Card A). */
function BuiltinDenyRow({ rule, held, dimmed, onToggle, onScope, scopeBusy, error, errorHandoff }: { rule: DeniedCommandRule; held: boolean; dimmed: boolean; onToggle: (next: boolean) => void; onScope: (next: DenyScopeStop) => void; scopeBusy?: boolean; error?: string; errorHandoff?: boolean }) {
  const [open, setOpen] = useState(false)
  const Chevron = open ? ChevronDown : ChevronRight
  // A rule with a stop shows it as a chip, and the slider when the row is open.
  const scoped = hasMovableStop(rule) && !isRuleLocked(rule)
  return (
    <div className="py-2">
      <div className="flex items-center gap-2.5">
        <button
          type="button"
          className="shrink-0 text-muted hover:text-text transition-colors bg-transparent border-none cursor-pointer p-0"
          onClick={() => setOpen(o => !o)}
          aria-label={open ? i18nT('pages.settings.securityPanel.hide_pattern') : i18nT('pages.settings.securityPanel.show_pattern')}
          aria-expanded={open}
        >
          <Chevron size={14} />
        </button>
        <span className="flex-1 min-w-0 text-[13px] text-text">{rule.description}</span>
        {rule.source === 'edition' && (
          /* The seam's whole point is that a contributed rule is DISCOVERABLE
             rather than an invisible refusal, so the row has to say where it came
             from — otherwise an operator cannot tell it from a shipped rule and
             cannot tell whom to ask about it.
             The badge is a plain LABEL, not a control: the row already spends its
             two-action budget (`max-two-buttons-per-row`) on the expand chevron
             and the toggle, and an InfoTip trigger here would be a third button.
             The explanation lives in the expand panel below instead, which makes
             it readable rather than hover-only. */
          <span className="shrink-0 rounded bg-bg-elevated border border-border px-1.5 py-0.5 text-[11px] font-mono text-muted">
            {i18nT('pages.settings.securityPanel.edition_rule_badge')}
          </span>
        )}
        {isRuleLocked(rule) ? (
          <span className="flex items-center gap-1.5 shrink-0">
            <Lock size={13} className="text-muted" />
            {/* Literal i18nT call sites (not one with a computed key) so the
                static key checker keeps verifying every catalog key. */}
            <InfoTip text={rule.lock_reason === 'floor' ? i18nT(FLOOR_TOOLTIP_KEY) : rule.lock_reason === 'profile' ? i18nT(PROFILE_TOOLTIP_KEY) : i18nT(PINNED_TOOLTIP_KEY)} />
            <Toggle checked disabled onChange={() => { /* locked — forced on */ }} label={rule.description} />
          </span>
        ) : scoped && rule.scope ? (
          <span className={dimmed ? 'opacity-50' : ''}><ScopeChip stop={rule.scope} /></span>
        ) : (
          <span className={`flex items-center gap-1.5 shrink-0 ${dimmed ? 'opacity-50' : ''}`}>
            {rule.scope_held && rule.enabled && <ScopeChip stop="yolo" />}
            <Toggle checked={rule.enabled} disabled={held} onChange={onToggle} label={rule.description} />
          </span>
        )}
      </div>
      {/* The rejected write for THIS row, beside the switch that snapped back —
          a banner at the top of a long rule list is off-screen from the toggle
          that was pressed. `errorHandoff` is decided by the section, which knows
          whether Card B's add-pattern draft (panel-shell state the navigation
          would discard) is empty. No hand-off otherwise: the deny-pattern draft. */}
      <ErrorNotice variant="inline" className="mt-1 ml-6" message={error} askAgent={!!errorHandoff} testId={error ? `denied-rule-error-${rule.id}` : undefined} />
      {open && (
        <>
          {rule.source === 'edition' && (
            <p className="mt-1.5 ml-6 text-[12px] text-muted">
              {i18nT('pages.settings.securityPanel.edition_rule_tooltip')}
            </p>
          )}
          {/* A live profile-pinned row has no lock tooltip (an InfoTip would be a
              third control in the row), so the expand panel says why it is there. */}
          {rule.lock_reason === 'profile' && !rule.enabled && (
            <p className="mt-1.5 ml-6 text-[12px] text-muted">{i18nT(PROFILE_TOOLTIP_KEY)}</p>
          )}
          {scoped && rule.scope && (
            <div className="mt-2 ml-6">
              <ScopeSlider value={rule.scope} onChange={onScope} disabled={held || scopeBusy} minStop={rule.scope_min} maxStop={rule.scope_max} label={i18nT('pages.settings.securityPanel.denyScope.slider_label', { name: rule.description })} />
            </div>
          )}
          <pre className="mt-1.5 ml-6 overflow-x-auto rounded-md bg-bg-elevated border border-border px-2.5 py-1.5 text-[12px] font-mono text-muted whitespace-pre-wrap break-all">{rule.pattern}</pre>
        </>
      )}
    </div>
  )
}

/** A collapsible category group (Card A) — folds its rules under a header that
 *  shows the category name, an enabled/total count, and a pinned-lock hint.
 *  Collapsed by default to keep the 137-rule panel scannable.
 *
 *  `rules` is what renders; `allRules` is the category as SHIPPED and is what the
 *  count badge, the pinned-lock hint and the all-off warning are computed from.
 *  They differ only while a search filter is active, and the distinction is
 *  load-bearing: reporting "2/2" for two search hits inside a 21-rule category
 *  would tell the reader the gate is 19 rules smaller than it is. */
function CategoryGroup({
  category,
  rules,
  allRules,
  open,
  onToggleOpen,
  held,
  disableAll,
  onRuleToggle,
  onRuleScope,
  scopeBusy,
  collapsible = true,
  rowError,
  errorHandoff,
}: {
  category: string
  rules: DeniedCommandRule[]
  allRules?: DeniedCommandRule[]
  open: boolean
  onToggleOpen: () => void
  /** The viewer reads the rules but cannot change them: every write is off. */
  held: boolean
  disableAll: boolean
  onRuleToggle: (rule: DeniedCommandRule, next: boolean) => void
  onRuleScope: (rule: DeniedCommandRule, next: DenyScopeStop) => void
  /** A stop write is in flight: every slider waits for it, so writes land in pick order. */
  scopeBusy?: boolean
  /** False while a search filter is active: matches are force-open, so a
   *  chevron would be a control that visibly does nothing. Render a plain
   *  header instead of an inert button. */
  collapsible?: boolean
  /** The one rejected rule write, if any, keyed to the row it belongs to. */
  rowError?: { id: string; message: string } | null
  errorHandoff?: boolean
}) {
  const Chevron = open ? ChevronDown : ChevronRight
  const counted = allRules ?? rules
  const enabled = counted.filter(r => r.enabled).length
  const locked = counted.some(isRuleLocked)
  // "off" when every non-locked rule in the group is disabled.
  const allOff = enabled === 0
  return (
    <div className="border-t border-border first:border-t-0">
      {collapsible ? (
        <button
          type="button"
          className="w-full flex items-center gap-2 py-2.5 bg-transparent border-none cursor-pointer text-left group"
          onClick={onToggleOpen}
          aria-expanded={open}
          aria-label={open
            ? i18nT('pages.settings.securityPanel.collapse_category_rules', { category: categoryLabel(category) })
            : i18nT('pages.settings.securityPanel.expand_category_rules', { category: categoryLabel(category) })}
        >
          <Chevron size={14} className="shrink-0 text-muted group-hover:text-text transition-colors" />
          <span className="text-[11px] font-semibold uppercase tracking-[.04em] text-muted group-hover:text-text transition-colors">
            {categoryLabel(category)}
          </span>
          {locked && <Lock size={12} className="shrink-0 text-muted" />}
          <span className="flex-1" />
          {allOff && !locked && (
            <span className="text-[11px] text-warn">{i18nT('pages.settings.securityPanel.off')}</span>
          )}
          <Badge variant="muted" className="tabular-nums">{enabled}/{counted.length}</Badge>
        </button>
      ) : (
        <div className="w-full flex items-center gap-2 py-2.5 pl-[22px]">
          <span className="text-[11px] font-semibold uppercase tracking-[.04em] text-muted">
            {categoryLabel(category)}
          </span>
          {locked && <Lock size={12} className="shrink-0 text-muted" />}
          <span className="flex-1" />
          {allOff && !locked && (
            <span className="text-[11px] text-warn">{i18nT('pages.settings.securityPanel.off')}</span>
          )}
          <Badge variant="muted" className="tabular-nums">{enabled}/{counted.length}</Badge>
        </div>
      )}
      {open && (
        <div className="divide-y divide-border pb-1.5 pl-6">
          {rules.map(rule => (
            <BuiltinDenyRow
              key={rule.id}
              rule={rule}
              held={held}
              dimmed={disableAll && !isRuleLocked(rule)}
              onToggle={next => onRuleToggle(rule, next)}
              onScope={next => onRuleScope(rule, next)}
              scopeBusy={scopeBusy}
              error={rowError?.id === rule.id ? rowError.message : undefined}
              errorHandoff={errorHandoff}
            />
          ))}
        </div>
      )}
    </div>
  )
}

/** A single user-authored denied-command row (Card B). Two controls, per
 *  `max-two-buttons-per-row`: the switch, and a menu holding Edit and Delete.
 *  `menu` is the section's one menu-to-dialog focus hand-off. */
function CustomDenyRow({ rule, held, onToggle, onScope, scopeBusy, onEdit, onDelete, menu, error, errorHandoff }: { rule: DeniedUserRule; held: boolean; onToggle: (next: boolean) => void; onScope: (next: DenyScopeStop) => void; scopeBusy?: boolean; onEdit: () => void; onDelete: () => void; menu: ReturnType<typeof useMenuOpensDialog>; error?: string; errorHandoff?: boolean }) {
  // `layout` so a row the A-Z sort moves is followed to its new place, not
  // teleported; `position` animates only the offset. Off under reduced motion.
  const reduceMotion = useReducedMotion()
  // A rule with a stop shows it as a chip that opens its slider.
  const [open, setOpen] = useState(false)
  const scoped = hasMovableStop(rule)
  return (
    <motion.div layout={reduceMotion ? false : 'position'} className="py-2">
      <div className="flex items-center gap-2.5">
        <div className="flex-1 min-w-0">
          <code className="block overflow-x-auto text-[12px] font-mono text-text whitespace-pre-wrap break-all">{rule.pattern}</code>
          {/* The note is what the agent is shown when this rule fires, so surface it
              next to the pattern it explains rather than only in the edit dialog. */}
          {rule.note ? <p className="mt-0.5 text-[11px] text-muted whitespace-pre-wrap break-words">{rule.note}</p> : null}
          {/* A consequence the owner must know before relying on the rule, so it
              stays visible in the warn tone rather than muted or in a tip. */}
          {rule.capped === true ? <p className="mt-0.5 text-[11px] text-warn">{i18nT('pages.settings.securityPanel.custom_rule_capped')}</p> : null}
        </div>
        {scoped && rule.scope ? (
          <Btn
            type="button"
            className="shrink-0 border-none p-0 hover:bg-transparent"
            onClick={() => setOpen(o => !o)}
            aria-expanded={open}
            aria-label={i18nT('pages.settings.securityPanel.denyScope.slider_label', { name: rule.pattern })}
          >
            <ScopeChip stop={rule.scope} />
          </Btn>
        ) : (
          <span className="flex items-center gap-1.5 shrink-0">
            {rule.scope_held && rule.enabled && <ScopeChip stop="yolo" />}
            <Toggle checked={rule.enabled} disabled={held} onChange={onToggle} label={rule.pattern} />
          </span>
        )}
        <DropdownMenu>
          <DropdownMenuTrigger asChild>
            <IconButton
              disabled={held}
              aria-label={i18nT('pages.settings.securityPanel.pattern_actions', { name: rule.pattern })}
              onPointerDown={menu.rememberOpener}
              onKeyDown={menu.rememberOpener}
              onClick={menu.rememberOpener}
            >
              <MoreHorizontal size={14} />
            </IconButton>
          </DropdownMenuTrigger>
          <DropdownMenuContent align="end" onCloseAutoFocus={menu.onCloseAutoFocus}>
            <DropdownMenuItem onSelect={() => menu.openLayer(onEdit)}>
              <Pencil className="lucide-inline" /> {i18nT('pages.settings.securityPanel.edit')}
            </DropdownMenuItem>
            {/* The red sits on a plain wrapper: the item owns its own color. */}
            <DropdownMenuItem
              onSelect={onDelete}
              aria-label={i18nT('pages.settings.securityPanel.delete_pattern', { name: rule.pattern })}
            >
              <span className="inline-flex items-center gap-2 text-danger">
                <Trash2 className="lucide-inline" /> {i18nT('pages.settings.securityPanel.delete')}
              </span>
            </DropdownMenuItem>
          </DropdownMenuContent>
        </DropdownMenu>
      </div>
      {/* The rejected toggle/delete for THIS row, beside the controls that
          caused it. `errorHandoff` is the section's call on whether the
          add-pattern draft below is empty (No hand-off otherwise: that draft). */}
      <ErrorNotice variant="inline" className="mt-1" message={error} askAgent={!!errorHandoff} testId={error ? `denied-rule-error-${rule.id}` : undefined} />
      {open && scoped && rule.scope && (
        <div className="mt-2">
          <ScopeSlider value={rule.scope} onChange={onScope} disabled={held || scopeBusy} minStop={rule.scope_min} maxStop={rule.scope_max} label={i18nT('pages.settings.securityPanel.denyScope.slider_label', { name: rule.pattern })} />
        </div>
      )}
    </motion.div>
  )
}

/** The rule an Edit dialog was opened on, and its two drafts. */
type EditTarget = { rule: DeniedUserRule; pattern: string; note: string }
type EditFields = { pattern?: string; note?: string }

/** Edit a custom deny (Card B): the add row's two fields, prefilled. Only the
 *  fields the reader changed are sent, and the server checks each exactly as it
 *  checks an add, so a rejection (a regex Python cannot compile, an unsafe one,
 *  a note carrying the refusal prefix) shows here and keeps the drafts. Closing
 *  (Cancel, Escape) changes nothing. On close, focus goes back to the row menu
 *  trigger that opened it (`returnFocusTo`). */
function EditDenyModal({ target, onChange, onSave, onClose, returnFocusTo, busy, error }: { target: EditTarget | null; onChange: (next: EditTarget) => void; onSave: (fields: EditFields) => void; onClose: () => void; returnFocusTo: RefObject<HTMLElement | null>; busy: boolean; error: string }) {
  const ime = useImeGuard()
  // The pattern is a regex, where a space is part of what it matches, so it is
  // compared and sent exactly as typed; trimming only decides "is it blank".
  // The note is prose read back to the agent, so it is trimmed like the add's.
  const pattern = target?.pattern ?? ''
  const blank = !pattern.trim()
  const note = target?.note.trim() ?? ''
  const fields: EditFields = {
    ...(target && pattern !== target.rule.pattern && { pattern }),
    ...(target && note !== (target.rule.note ?? '').trim() && { note }),
  }
  const changed = Object.keys(fields).length > 0
  const save = () => { if (!blank && changed && !busy) onSave(fields) }
  return (
    <Modal
      open={target !== null}
      onClose={onClose}
      returnFocusTo={returnFocusTo}
      guideTrustRoot
      guardAccidentalDismiss={changed}
      dismissDisabled={busy}
      title={i18nT('pages.settings.securityPanel.edit_custom_deny')}
      maxWidth={480}
      footer={
        <>
          <Btn onClick={onClose} disabled={busy}>{i18nT('pages.settings.securityPanel.cancel')}</Btn>
          <Btn primary onClick={save} disabled={busy || blank || !changed}>{i18nT('pages.settings.securityPanel.save')}</Btn>
        </>
      }
    >
      {target && (
        <div className="flex flex-col gap-1.5">
          <Input
            value={target.pattern}
            onChange={e => onChange({ ...target, pattern: e.target.value })}
            {...ime.bindEnter({ onEnter: save })}
            disabled={busy}
            aria-label={i18nT('pages.settings.securityPanel.custom_deny_pattern')}
          />
          <Input
            value={target.note}
            onChange={e => onChange({ ...target, note: e.target.value })}
            {...ime.bindEnter({ onEnter: save })}
            disabled={busy}
            placeholder={i18nT('pages.settings.securityPanel.optional_why_shown_to_the_agent_when_this_rule_fir')}
            aria-label={i18nT('pages.settings.securityPanel.custom_deny_note')}
            maxLength={200}
          />
          {/* No hand-off: the edit drafts in this dialog. */}
          <ErrorNotice message={error} />
        </div>
      )}
    </Modal>
  )
}

/** Add-a-custom-pattern input (Card B).
 *
 *  `value` and `note` are CONTROLLED from the panel shell rather than held here,
 *  because the rules section unmounts when the reader picks another rail section
 *  — local state would silently discard a half-typed deny pattern or note.
 *
 *  There is no client-side regex check. The gate matches with Python `re`, whose
 *  syntax is not JavaScript's: `(?P<name>...)`, `\A` and `\Z` compile there and
 *  throw in `new RegExp()`, while some JS-only forms are a Python error. A
 *  browser parse would refuse valid rules and wave through invalid ones, so the
 *  server's `re.compile` is the one judge; its 400 (`invalid regex: ...`) reaches
 *  the reader through `submitError`. */
function AddDenyInput({ value, onChange, note, onNoteChange, onAdd, busy, submitError }: { value: string; onChange: (next: string) => void; note: string; onNoteChange: (next: string) => void; onAdd: (pattern: string, note: string) => Promise<unknown>; busy: boolean; submitError: string }) {
  const ime = useImeGuard()

  // Enter reaches `submit` from both inputs, which stay editable while an add
  // is in flight: a second Enter would post the same rule again, and the
  // server mints a fresh id for each, so it would list twice. `busy` only
  // arrives on the next render, so a synchronous latch covers two Enters
  // landing before it; it is released when the add settles.
  const submitting = useRef(false)
  const submit = () => {
    const pattern = value.trim()
    if (!pattern || busy || submitting.current) return
    submitting.current = true
    // Deliberately does NOT clear the drafts. The server can still reject this
    // (a note carrying the refusal prefix is a 400), and clearing here would
    // discard text the operator has to retype. The parent clears on SUCCESS.
    void onAdd(pattern, note.trim()).finally(() => { submitting.current = false })
  }

  return (
    <div className="pt-1.5">
      <div className="flex items-center gap-2">
        <Input
          value={value}
          onChange={e => onChange(e.target.value)}
          {...ime.bindEnter({ onEnter: submit })}
          placeholder={i18nT('pages.settings.securityPanel.add_a_custom_deny_pattern_regex_e_g_rm_rf_tmp_mi')}
          aria-label={i18nT('pages.settings.securityPanel.custom_deny_pattern')}
        />
        <Btn primary onClick={submit} disabled={busy || !value.trim()}>
          <Plus size={14} />
          {i18nT('pages.settings.securityPanel.add')}
        </Btn>
      </div>
      {/* Optional. Whatever is typed here is what the agent reads instead of the
          raw regex when the rule fires, so it is remediation ("use --maxdepth"),
          not a label. Capped server-side at 200 chars; mirrored here so the
          field stops accepting input rather than 400-ing on submit. */}
      <div className="mt-1.5">
        <Input
          value={note}
          onChange={e => onNoteChange(e.target.value)}
          {...ime.bindEnter({ onEnter: submit })}
          placeholder={i18nT('pages.settings.securityPanel.optional_why_shown_to_the_agent_when_this_rule_fir')}
          aria-label={i18nT('pages.settings.securityPanel.custom_deny_note')}
          maxLength={200}
        />
      </div>
      {/* `submitError` carries the SERVER rejection (a pattern `re` cannot
          compile, an unsafe regex, a note carrying the refusal prefix): without
          it the 400 is silent, the list does not change, and Add looks like it
          did nothing. No hand-off: the pattern (`value`) and note (`note`) the
          user typed are kept on a rejected add so they can be corrected — the
          navigation would discard both. */}
      <ErrorNotice message={submitError} className="mt-1.5" />
    </div>
  )
}

/* ── Confirm modal target ── */
type ConfirmTarget = { kind: 'builtin'; id: string; description: string }

/* ── Denied Commands section ────────────────────────────────────────────────
 *
 * Owns its own query, mutations and confirm modal so the rail can mount it on
 * demand: the built-in rule table is by far the panel's largest surface (137
 * rules across 10 categories) and there is no reason to build it while the
 * reader is looking at something else.
 */
export function DeniedCommandsSection({ draft, onDraftChange, noteDraft, onNoteDraftChange }: { draft: string; onDraftChange: (next: string) => void; noteDraft: string; onNoteDraftChange: (next: string) => void }) {
  const qc = useQueryClient()
  const held = useOwnerOnlyAction('security_policy.write')
  const { data: dc, isError: dcError } = useQuery<DeniedCommandsData>({ queryKey: ['denied-commands'], queryFn: api.deniedCommands })
  // One surface for the rule writes below, keyed to the row whose write was rejected so it renders BESIDE that
  // control — a long rule list puts a top-of-card banner off-screen from the
  // toggle that snapped back. Each used to fail silently (the 409 reason on a
  // pinned rule was invalidated away; the others had no onError at all).
  const [ruleError, setRuleError] = useState<{ id: string; message: string } | null>(null)
  // The disable-all clear and Set all rules are not rows, so their rejection
  // has its own slot rather than a sentinel id in `ruleError`.
  const [disableAllError, setDisableAllError] = useState('')

  const [confirm, setConfirm] = useState<ConfirmTarget | null>(null)
  const [ack, setAck] = useState(false)
  // Category accordion state. Categories are collapsed by default — an id in
  // this set is EXPANDED. Keeps the 137-rule list scannable.
  const [expandedCats, setExpandedCats] = useState<Set<string>>(() => new Set())
  const [filter, setFilter] = useState('')
  // Card B's order: insertion order (the default) or A-Z by pattern. Display
  // only: every enabled pattern is evaluated, so order never changes a match.
  const [sortAZ, setSortAZ] = useState(false)
  const [editing, setEditing] = useState<EditTarget | null>(null)
  const menu = useMenuOpensDialog()

  // The acknowledgment checkbox resets whenever the modal opens or closes.
  useEffect(() => { setAck(false) }, [confirm])

  // Any write that moves a rule's stop or on/off state, this pane's or one still out
  // from before a remount (the mutation cache outlives the pane): every slider and
  // Set all wait for it, so the writes land in pick order.
  const stopWriteBusy = useIsMutating({ mutationKey: RULE_STATE_WRITE }) > 0

  const applySnapshot = (snap: DeniedCommandsData) => {
    qc.setQueryData(['denied-commands'], snap)
    qc.invalidateQueries({ queryKey: ['denied-commands'] })
  }

  const toggleBuiltin = useMutation({
    mutationKey: RULE_STATE_WRITE,
    mutationFn: (v: { id: string; enabled: boolean }) => api.toggleBuiltinDeniedCommand(v.id, v.enabled),
    onMutate: () => setRuleError(null),
    onSuccess: applySnapshot,
    // A rejected toggle (409 on a pinned or floor-enforced rule — reachable
    // from a stale cached bundle) must repaint the true locked state instead
    // of leaving the optimistic-looking switch position on screen — AND say
    // why, or the snap-back reads as a switch that never moved.
    onError: (err: unknown, v) => {
      setRuleError({ id: v.id, message: trustFailureMessage(err) })
      qc.invalidateQueries({ queryKey: ['denied-commands'] })
    },
  })
  // One write for a row's slider and for Set all rules (no ids: every rule with a stop).
  const setScope = useMutation({
    mutationKey: RULE_STATE_WRITE,
    mutationFn: (v: { stop: DenyScopeStop; id?: string }) => api.setDeniedCommandScope(v.stop, v.id ? [v.id] : undefined),
    onMutate: () => { setRuleError(null); setDisableAllError('') },
    onSuccess: applySnapshot,
    onError: (err: unknown, v) => {
      if (v.id) setRuleError({ id: v.id, message: trustFailureMessage(err) })
      else setDisableAllError(trustFailureMessage(err))
      qc.invalidateQueries({ queryKey: ['denied-commands'] })
    },
  })
  const setDisableAll = useMutation({
    mutationKey: RULE_STATE_WRITE,
    mutationFn: (value: boolean) => api.setDeniedCommandsDisableAll(value),
    onMutate: () => { setRuleError(null); setDisableAllError('') },
    onSuccess: applySnapshot,
    onError: (err: unknown) => setDisableAllError(trustFailureMessage(err)),
  })
  const addUser = useMutation({
    mutationFn: ({ pattern, note }: { pattern: string; note: string }) =>
      api.addUserDeniedCommand(pattern, note),
    // Clear the drafts only once the write landed AND only if the form is still
    // provably untouched since submit -- BOTH fields matching what was sent. This
    // is deliberately all-or-nothing rather than per-field:
    //   - a rejected add (a note carrying the refusal prefix is a 400) must leave
    //     the operator's text in place to correct, not make them retype it;
    //   - the inputs stay editable while the add is in flight, so an operator who
    //     starts the next rule would otherwise have it erased on resolution;
    //   - clearing per-field loses a note the operator DELIBERATELY reused for the
    //     next rule while retyping only the pattern.
    // The condition is closed, not a heuristic: the single state we clear in is
    // "nothing new was typed", so no newer input can be discarded in any other.
    // Compared trimmed, because submit() sends the trimmed values.
    onSuccess: (snap: DeniedCommandsData, vars: { pattern: string; note: string }) => {
      applySnapshot(snap)
      const untouched = draft.trim() === vars.pattern && noteDraft.trim() === vars.note
      if (untouched) {
        onDraftChange('')
        onNoteDraftChange('')
      }
    },
  })
  const toggleUser = useMutation({
    mutationKey: RULE_STATE_WRITE,
    mutationFn: (v: { id: string; enabled: boolean }) => api.toggleUserDeniedCommand(v.id, v.enabled),
    onMutate: () => setRuleError(null),
    onSuccess: applySnapshot,
    onError: (err: unknown, v) => setRuleError({ id: v.id, message: trustFailureMessage(err) }),
  })
  const editUser = useMutation({
    mutationFn: (v: { id: string; fields: EditFields }) => api.editUserDeniedCommand(v.id, v.fields),
    onSuccess: (snap: DeniedCommandsData) => {
      applySnapshot(snap)
      setEditing(null)
    },
  })
  const openEdit = (rule: DeniedUserRule) => {
    editUser.reset()
    setEditing({ rule, pattern: rule.pattern, note: rule.note ?? '' })
  }
  const closeEdit = () => setEditing(null)
  const deleteUser = useMutation({
    mutationFn: (id: string) => api.deleteUserDeniedCommand(id),
    onMutate: () => setRuleError(null),
    onSuccess: applySnapshot,
    onError: (err: unknown, id) => setRuleError({ id, message: trustFailureMessage(err) }),
  })

  const grouped = useMemo(() => {
    const groups: Record<string, DeniedCommandRule[]> = {}
    for (const rule of dc?.builtins ?? []) {
      (groups[rule.category] ??= []).push(rule)
    }
    return groups
  }, [dc])

  const query = filter.trim().toLowerCase()
  const filtering = query.length > 0
  // Rule ids are hyphen-joined slugs (`aws-destructive-ec2-run-instances`), but
  // the same id is naturally read -- and typed -- as `<category>.<slug>`. Accept
  // that dotted spelling too so a copied id always finds its rule.
  const idQuery = query.replace(/\./g, '-')

  /** Categories reduced to their matching rules. A category whose NAME matches
   *  keeps all of its rules, so searching "credential" reads as a category jump
   *  rather than a partial list. Matching is additive across the category key,
   *  its display label, and each rule's id, description and pattern. */
  const visibleGroups = useMemo(() => {
    if (!query) return grouped
    const out: Record<string, DeniedCommandRule[]> = {}
    for (const [category, rules] of Object.entries(grouped)) {
      const hits = category.toLowerCase().includes(idQuery) || categoryLabel(category).toLowerCase().includes(query)
        ? rules
        : rules.filter(r =>
          r.id.toLowerCase().includes(idQuery)
          || r.description.toLowerCase().includes(query)
          || r.pattern.toLowerCase().includes(query))
      if (hits.length > 0) out[category] = hits
    }
    return out
  }, [grouped, query, idQuery])

  const visibleUserRules = useMemo(() => {
    const rules = (dc?.user_added ?? []).filter(r =>
      !query
      || r.id.toLowerCase().includes(idQuery)
      || r.pattern.toLowerCase().includes(query))
    return sortAZ ? [...rules].sort((a, b) => compareText(a.pattern, b.pattern)) : rules
  }, [dc, query, idQuery, sortAZ])

  const matchedRules = Object.values(visibleGroups).reduce((n, rules) => n + rules.length, 0)
  const nothingMatches = filtering && matchedRules === 0 && visibleUserRules.length === 0

  const disableAll = dc?.disable_all ?? false

  // Enabling a rule is immediate; disabling
  // opens a confirm modal. `next` is the toggle's new value.
  const onBuiltinToggle = (rule: DeniedCommandRule, next: boolean) => {
    if (next) toggleBuiltin.mutate({ id: rule.id, enabled: true })
    else setConfirm({ kind: 'builtin', id: rule.id, description: rule.description })
  }
  // Off from a slider asks first, like the switch it replaces.
  const onBuiltinScope = (rule: DeniedCommandRule, next: DenyScopeStop) => {
    if (next === 'off') setConfirm({ kind: 'builtin', id: rule.id, description: rule.description })
    else setScope.mutate({ stop: next, id: rule.id })
  }
  const runConfirm = () => {
    if (!confirm) return
    toggleBuiltin.mutate({ id: confirm.id, enabled: false })
    setConfirm(null)
  }

  const confirmBody = !confirm ? '' : i18nT('pages.settings.securityPanel.disabling_weakens_protection', { name: confirm.description })

  // The one askAgent decision for every notice in this section: the add-pattern
  // form's `draft` / `noteDraft` live in the panel shell and the hand-off
  // navigation would discard them, so the button is offered only while both
  // are empty.
  const errorHandoff = !draft.trim() && !noteDraft.trim()

  // The server's rejection of the LAST add, shown only while the form still
  // holds exactly what was sent (compared trimmed, as submit() sends it). Once
  // the reader edits either field the rejection describes text that is gone,
  // and an "invalid regex" line under a corrected pattern reads as a refusal
  // of the new one.
  const addRejectionForDraft = addUser.isError
    && addUser.variables
    && draft.trim() === addUser.variables.pattern
    && noteDraft.trim() === addUser.variables.note
    ? trustFailureMessage(addUser.error)
    : ''

  // Whether the row that owns `ruleError` is on screen right now. A write can be
  // rejected after the user has typed a filter that drops the row, or folded its
  // category — the row-level notice then has nowhere to render, so the section
  // falls back to a top-level notice for exactly that case (and only that case,
  // so a visible row never shows its failure twice).
  const ruleErrorRowVisible = (() => {
    if (!ruleError) return true
    for (const [category, rules] of Object.entries(visibleGroups)) {
      if (rules.some(r => r.id === ruleError.id)) return filtering || expandedCats.has(category)
    }
    return visibleUserRules.some(r => r.id === ruleError.id)
  })()

  return (
    <SettingsSection title={i18nT('pages.settings.securityPanel.denied_commands')}>
      {/* askAgent is gated on the add form: `draft` / `noteDraft` (the custom
          pattern and note, held by the panel shell) are unsaved input, so the
          hand-off is offered only while both are empty. No hand-off otherwise:
          the deny-pattern draft. A failed list read must not render as empty
          groups. Rejected rule writes render beside their own row (see
          `rowError` below), not here. */}
      {dcError && (
        <ErrorNotice
          className="mb-3"
          message={i18nT('pages.settings.securityPanel.denied_commands_load_failed')}
          askAgent={errorHandoff}
        />
      )}
      {held && <OwnerOnlyNotice />}
      {/* Fallback for a rejected rule write whose row is filtered out or folded
          away (see `ruleErrorRowVisible`): the failure still needs a surface. */}
      {ruleError && !ruleErrorRowVisible && (
        <ErrorNotice
          className="mb-3"
          message={ruleError.message}
          onDismiss={() => setRuleError(null)}
          askAgent={errorHandoff}
          testId="denied-rule-error-hidden-row"
        />
      )}
      {/* The tier's REACH, above BOTH cards: these rules read the command line
        * a tool call carries and not the body of a program that line runs, so an
        * operator reading either the built-in list or their own patterns as a
        * fence over-trusts it. Card B is where a pattern is authored, so the note
        * cannot live inside Card A. Same disclosure as the "What this tier cannot
        * see" section of `src/kiro_crew/docs/blocked-commands.md`, which is where
        * the closure mechanism (the OS-level sandbox) is explained. */}
      <div className="text-[12px] text-muted mb-2 leading-relaxed" data-testid="denied-indirection-limit">
        {i18nT('pages.settings.securityPanel.rules_read_the_command_line_not_the_program_body')}
      </div>
      {/* What a live YOLO does to these rules, in the same danger color as the
        * YOLO mode text: it approves every rule not set to the YOLO stop, sub-agent
        * calls and background turns of the chat included; floors, the credential
        * and self-protection families and governance pins still refuse. */}
      <div className="text-[12px] text-danger mb-2 leading-relaxed" data-testid="denied-yolo-unlocked">
        {i18nT('pages.settings.securityPanel.denyScope.yolo_true')}
      </div>
      {/* Where each rule applies: from Normal up to its stop. Set all rules moves
        * every rule that has a stop. */}
      <div className="flex items-start justify-between gap-3 mb-2">
        <div className="text-[12px] text-muted leading-relaxed" data-testid="deny-scope-caption">
          {i18nT('pages.settings.securityPanel.denyScope.caption')}
        </div>
        <div className="shrink-0">
          <fieldset role="presentation" disabled={held} className="contents">
            <SetAllRules dc={dc} busy={stopWriteBusy} onApply={stop => setScope.mutate({ stop })} />
          </fieldset>
        </div>
      </div>

      {/* Card A — Built-in denies */}
      <SettingsCard>
        {/* An older setup can still carry "Disable all built-in denies": it keeps
            every built-in rule off, so say so once and let the owner clear it.
            There is no switch to set it any more; Set all rules is the one bulk
            control. */}
        {disableAll && (
          <div className="flex items-center justify-between gap-3 py-1.5" data-testid="denied-disable-all-on">
            <span className="text-[12px] text-warn leading-relaxed">
              {i18nT('pages.settings.securityPanel.denyScope.disable_all_on')}
            </span>
            <Btn onClick={() => setDisableAll.mutate(false)} disabled={held || setDisableAll.isPending}>
              {i18nT('pages.settings.securityPanel.denyScope.disable_all_clear')}
            </Btn>
          </div>
        )}
        {/* The rejected disable-all clear or Set all rules write. */}
        <ErrorNotice
          variant="inline"
          className="mb-1"
          message={disableAllError}
          onDismiss={() => setDisableAllError('')}
          askAgent={errorHandoff}
          testId={disableAllError ? 'denied-disable-all-error' : undefined}
        />

        {/* Every built-in rule ships off (docs/decisions/2026-12-09-built-in-
            denied-command-rules-ship-off-and-owners-turn-them-on.md), so the card
            says so before the reader takes an off switch for a broken one. */}
        {/* data-setting-label: deep-link anchor for the manual registry entry
            (settingsManual.ts) — the highlight hook queries the rendered label. */}
        <div className="text-[12px] text-muted mt-1 leading-relaxed" data-testid="denied-builtins-ship-off" data-setting-label={i18nT('pages.settings.securityPanel.denied_commands')}>
          {i18nT('pages.settings.securityPanel.built_in_rules_ship_off')}
        </div>
        <div className="text-[12px] text-muted mt-1 mb-2 leading-relaxed">
          {i18nT('pages.settings.securityPanel.disabling_a_rule_that_overlaps_an_always_on_cont')}
        </div>

        {!dc ? (
          <div className="text-[12px] text-muted py-2">{i18nT('pages.settings.securityPanel.loading_built_in_rules')}</div>
        ) : (
          <>
            <div className="mb-1.5">
              <Input
                value={filter}
                onChange={e => setFilter(e.target.value)}
                placeholder={i18nT('pages.settings.securityPanel.search_rules_placeholder')}
                aria-label={i18nT('pages.settings.securityPanel.search_rules_placeholder')}
              />
            </div>
            <div className="flex items-center justify-between mt-1 mb-0.5">
              {/* While filtering, report matched-of-total as a RATIO — but keep
                  every category badge on its full enabled/total, so a filter can
                  never make the gate read as smaller than it is. The noun agrees
                  with the total, so the total is the plural count. */}
              <span className="text-[11px] text-muted tabular-nums">
                {filtering
                  ? i18nT('pages.settings.securityPanel.rules_matched', { matched: fmtNumber(matchedRules), count: dc.builtins.length, n: fmtNumber(dc.builtins.length) })
                  : i18nT('pages.settings.securityPanel.categories_rules_summary', {
                    categories: i18nT('pages.settings.securityPanel.categories_count', { count: Object.keys(grouped).length, n: fmtNumber(Object.keys(grouped).length) }),
                    rules: i18nT('pages.settings.securityPanel.rules_count', { count: dc.builtins.length, n: fmtNumber(dc.builtins.length) }),
                  })}
              </span>
              {/* Hidden while filtering: matches render open regardless, so both
                  controls would record state the user cannot see take effect. */}
              {!filtering && (
                <div className="flex items-center gap-3">
                  <button
                    type="button"
                    className="text-[11px] text-muted hover:text-text bg-transparent border-none cursor-pointer p-0 transition-colors"
                    onClick={() => setExpandedCats(new Set(Object.keys(grouped)))}
                  >
                    {i18nT('pages.settings.securityPanel.expand_all')}
                  </button>
                  <button
                    type="button"
                    className="text-[11px] text-muted hover:text-text bg-transparent border-none cursor-pointer p-0 transition-colors"
                    onClick={() => setExpandedCats(new Set())}
                  >
                    {i18nT('pages.settings.securityPanel.collapse_all')}
                  </button>
                </div>
              )}
            </div>
            <div>
              {Object.entries(visibleGroups).map(([category, rules]) => (
                <CategoryGroup
                  key={category}
                  category={category}
                  rules={rules}
                  // The badge's denominator is the SHIPPED category, never the
                  // filtered slice: "2/2" on a search hit inside a 21-rule
                  // category would misreport how much of that category is
                  // enforced.
                  allRules={grouped[category]}
                  // A filter that leaves its hits folded away is a filter that
                  // did nothing, so matches render open regardless of the
                  // accordion state the user left behind.
                  open={filtering || expandedCats.has(category)}
                  onToggleOpen={() => setExpandedCats(prev => {
                    const next = new Set(prev)
                    if (next.has(category)) next.delete(category)
                    else next.add(category)
                    return next
                  })}
                  held={held}
                  disableAll={disableAll}
                  onRuleToggle={onBuiltinToggle}
                  onRuleScope={onBuiltinScope}
                  scopeBusy={stopWriteBusy}
                  collapsible={!filtering}
                  rowError={ruleError}
                  errorHandoff={errorHandoff}
                />
              ))}
            </div>
            {nothingMatches && (
              <div className="text-[12px] text-muted py-2">
                {i18nT('pages.settings.securityPanel.no_rules_match', { query: filter.trim() })}
              </div>
            )}
          </>
        )}
      </SettingsCard>

      {/* Card B — Your custom denies */}
      <SettingsCard index={1}>
        <div className="flex items-center justify-between gap-2">
          <div className="flex items-center gap-1.5">
            <div className="text-[13px] font-semibold text-text" data-setting-label={i18nT('pages.settings.securityPanel.your_custom_denies')}>{i18nT('pages.settings.securityPanel.your_custom_denies')}</div>
            <InfoTip text={i18nT('pages.settings.securityPanel.add_your_own_deny_patterns_python_compatible_reg')} placement="top" />
          </div>
          {(dc?.user_added.length ?? 0) > 1 && (
            <IconButton
              variant={sortAZ ? 'active' : 'default'}
              aria-pressed={sortAZ}
              aria-label={i18nT('pages.settings.securityPanel.sort_patterns_a_z')}
              onClick={() => setSortAZ(v => !v)}
            >
              <ArrowDownAZ size={14} />
            </IconButton>
          )}
        </div>
        {visibleUserRules.length > 0 && (
          <div className="divide-y divide-border">
            {visibleUserRules.map(rule => (
              <CustomDenyRow
                key={rule.id}
                rule={rule}
                held={held}
                onToggle={next => toggleUser.mutate({ id: rule.id, enabled: next })}
                onScope={next => setScope.mutate({ stop: next, id: rule.id })}
                scopeBusy={stopWriteBusy}
                onEdit={() => openEdit(rule)}
                onDelete={() => deleteUser.mutate(rule.id)}
                menu={menu}
                error={ruleError?.id === rule.id ? ruleError.message : undefined}
                errorHandoff={errorHandoff}
              />
            ))}
          </div>
        )}
        {/* Say so when the filter is what emptied this card, rather than letting
            it read as "you have no custom patterns". */}
        {filtering && visibleUserRules.length === 0 && (dc?.user_added.length ?? 0) > 0 && (
          <div className="text-[12px] text-muted py-1.5">
            {i18nT('pages.settings.securityPanel.custom_patterns_hidden_by_filter')}
          </div>
        )}
        <fieldset role="presentation" disabled={held} className="contents">
          <AddDenyInput value={draft} onChange={onDraftChange} note={noteDraft} onNoteChange={onNoteDraftChange} onAdd={(pattern, note) => addUser.mutateAsync({ pattern, note }).catch(() => undefined)} busy={addUser.isPending} submitError={addRejectionForDraft} />
        </fieldset>
      </SettingsCard>

      {/* A rejection describes the text that was sent, so an edit to either
          field clears it (the fields are disabled while a save is in flight). */}
      <EditDenyModal
        target={editing}
        onChange={next => { editUser.reset(); setEditing(next) }}
        onSave={fields => editing && editUser.mutate({ id: editing.rule.id, fields })}
        onClose={closeEdit}
        returnFocusTo={menu.openerRef}
        busy={editUser.isPending}
        error={editUser.isError ? trustFailureMessage(editUser.error) : ''}
      />

      {/* ── Confirm modal (disable a built-in rule / disable all) ── */}
      <Modal
        open={confirm !== null}
        onClose={() => setConfirm(null)}
        guideTrustRoot
        title={i18nT('pages.settings.securityPanel.disable_this_denied_command')}
        maxWidth={480}
        footer={
          <>
            <Btn onClick={() => setConfirm(null)}>{i18nT('pages.settings.securityPanel.cancel')}</Btn>
            <Btn danger disabled={!ack} onClick={runConfirm}>
              {i18nT('pages.settings.securityPanel.disable')}
            </Btn>
          </>
        }
      >
        <div className="flex items-start gap-3">
          <AlertTriangle size={18} className="text-warn shrink-0 mt-0.5" />
          <div className="text-[13px] text-text leading-relaxed">{confirmBody}</div>
        </div>
        <label className="flex items-center gap-2.5 mt-4 cursor-pointer">
          <Checkbox checked={ack} onChange={e => setAck(e.target.checked)} />
          <span className="text-[13px] text-text">{i18nT('pages.settings.securityPanel.i_understand_this_weakens_kirocrew_s_protection')}</span>
        </label>
      </Modal>
    </SettingsSection>
  )
}
