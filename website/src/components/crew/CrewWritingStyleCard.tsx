import { useEffect, useRef, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Check, Plus, X } from 'lucide-react'
import { Btn, Toggle } from '../ui'
import ErrorNotice from '../ErrorNotice'
import InfoTip from '../InfoTip'
import { api } from '../../api/client'
import { CALLER_CHANGED_EVENT } from '../../api/callerChannel'
import type { MemberWritingStyle, WritingStyleDraft } from '../../api/client/agents'
import { errorCode } from '../../api/cards'
import { membersRosterQuery } from '../../api/membersQuery'
import { i18nT } from '../../i18n/t'
import { useHeldReadError } from '../../utils/queryReadFailed'
import { useDialogConfirm } from './useDialogConfirm'

const LIMITS = { profile_max_chars: 2000, examples_max: 3, example_min_chars: 40, example_max_chars: 280 }

const chars = (text: string) => Array.from(text).length

/** One write of the card: a Save of the draft or a Delete of the record, each with the
 *  revision of the record it was read from, which the gateway compares before it writes. */
type Write = { kind: 'save'; value: WritingStyleDraft; revision: string } | { kind: 'delete'; revision: string }

/** The stored revision a `stale_revision` refusal names, or `''`. */
const refusedRevision = (e: unknown): string => {
  const body = (e as { body?: unknown } | null)?.body
  if (typeof body !== 'string') return ''
  try {
    const revision = (JSON.parse(body) as { revision?: unknown }).revision
    return typeof revision === 'string' ? revision : ''
  } catch {
    return ''
  }
}

/** What a Delete leaves, as the form reads it. */
const EMPTY: WritingStyleDraft = { enabled: false, profile: '', examples: [] }

/** What Save sends: the examples trimmed, and the switch off on a Shared Crew. A
 *  save's success compares the draft through this too, so a draft that differs from
 *  the saved value only in what Save normalizes is no longer dirty. */
const submitted = (value: WritingStyleDraft, shared: boolean): WritingStyleDraft => ({
  ...value,
  enabled: value.enabled && !shared,
  examples: value.examples.map(example => example.trim()),
})

/** The Bot editor's Writing style section: the owner's own notes on how they write,
 *  with up to three example lines, and the switch that lets this Bot rewrite a
 *  draft the owner sends under their own name in that style (`restyle_as_owner`).
 *  Its own Save and Delete, like the Soul section, because it is stored apart from
 *  the Bot's config (`/api/members/{slug}/writing-style`, the machine owner only).
 *
 *  Nothing is read from the owner's messages: the owner writes the profile. On a
 *  Shared Crew the switch cannot be turned on. The draft is local, so the host
 *  blocks navigation while `onDirtyChange(true)` stands, and Discard changes drops
 *  it without a request. A Save or Delete in flight
 *  reports `onBusyChange(true)` until it settles, so the host keeps this pane, and
 *  the notice of its outcome, open. */
export default function CrewWritingStyleCard({ member, onDirtyChange, onBusyChange }: {
  member: string
  onDirtyChange?: (dirty: boolean) => void
  onBusyChange?: (busy: boolean) => void
}) {
  const roster = useQuery(membersRosterQuery)
  const slug = roster.data?.find(row => row.name === member)?.slug ?? ''
  const { error: rosterError } = useHeldReadError(roster)
  const noBot = roster.isSuccess && !slug
  // One form per Bot identity, the name and the slug the roster gives it. A Bot deleted
  // and made again under the same name gets another slug, so a new form mounts with no
  // draft, and each write goes to the Bot whose record its draft was read from.
  return (
    <WritingStyleForm
      key={`${member}\u0000${slug}`}
      member={member}
      slug={slug}
      rosterError={rosterError ?? (noBot ? new Error(i18nT('crewEditorNext.writing_style_no_bot')) : null)}
      onDirtyChange={onDirtyChange}
      onBusyChange={onBusyChange}
    />
  )
}

function WritingStyleForm({ member, slug, rosterError, onDirtyChange, onBusyChange }: {
  member: string
  slug: string
  rosterError: unknown
  onDirtyChange?: (dirty: boolean) => void
  onBusyChange?: (busy: boolean) => void
}) {
  const queryClient = useQueryClient()
  const queryKey = ['member-writing-style', slug, member] as const
  // No copy outlives the card, because the caller listener below runs only while it
  // is open: a record kept after it closes, or a read still out then, could show for
  // the next caller. `gcTime: 0` drops the record, and reading the signal lets the
  // query library cancel that read, so a reopened card sends its own.
  const style = useQuery({
    queryKey,
    queryFn: ({ signal }) => api.memberWritingStyle(slug, member, signal),
    enabled: !!slug,
    retry: false,
    refetchOnMount: 'always',
    gcTime: 0,
    // As the write below: a browser that reports itself offline must not hold the read
    // after a write commits, or the form would edit and delete on the revision that
    // write replaced.
    networkMode: 'always',
  })
  const [draft, setDraft] = useState<WritingStyleDraft | null>(null)
  // The revision of the record the draft was copied from. A Save sends it, so a record
  // another tab saved after that read is refused instead of replaced.
  const [base, setBase] = useState('')
  const dirtySignal = useRef(onDirtyChange)
  dirtySignal.current = onDirtyChange
  useEffect(() => { dirtySignal.current?.(draft !== null) }, [draft])
  useEffect(() => () => dirtySignal.current?.(false), [])
  const [saved, setSaved] = useState(false)
  const savedTimer = useRef<ReturnType<typeof setTimeout> | null>(null)
  useEffect(() => () => { if (savedTimer.current) clearTimeout(savedTimer.current) }, [])
  const { confirm, confirmDialog } = useDialogConfirm()
  const shared = style.data?.shared === true

  // One mutation for Save and Delete, so the notice, the form, the busy report and the
  // Saved label all follow the latest write.
  const write = useMutation({
    // 'always', not the default 'online': a browser that reports itself offline would
    // pause the write before mutationFn and hold the editor busy with no outcome.
    // Running it lets an unreachable gateway answer with the write's error notice.
    networkMode: 'always',
    // A settled write holds the text it sent; like the read, it leaves with the card.
    gcTime: 0,
    mutationFn: (w: Write) =>
      w.kind === 'save'
        ? api.saveMemberWritingStyle(slug, member, w.value, w.revision)
        : api.deleteMemberWritingStyle(slug, member, w.revision),
    // The record changed after this form read it, and the read starts over to show what
    // is stored. A refused Save keeps the draft, now based on the revision the refusal
    // names, so the next Save replaces that record only once the owner has seen this
    // refusal. A Delete runs only with no draft, so after its refusal the form shows the
    // stored record that read returns.
    onError: (error, w) => {
      if (errorCode(error) !== 'stale_revision') return
      if (w.kind === 'save') setBase(refusedRevision(error))
      void queryClient.invalidateQueries({ queryKey })
    },
    onSuccess: (_result, w) => {
      const committed = w.kind === 'save' ? w.value : EMPTY
      // Into the cache before the draft clears, so the form shows what was committed
      // while the follow-up read runs.
      queryClient.setQueryData<MemberWritingStyle>(queryKey, old => (old ? { ...old, ...committed } : old))
      setDraft(prev =>
        w.kind === 'delete' || (prev && JSON.stringify(submitted(prev, shared)) === JSON.stringify(committed))
          ? null
          : prev,
      )
      if (w.kind === 'save') {
        setSaved(true)
        // A later Save's label must not end on an earlier Save's timer.
        if (savedTimer.current) clearTimeout(savedTimer.current)
        savedTimer.current = setTimeout(() => setSaved(false), 2000)
      }
      void queryClient.invalidateQueries({ queryKey })
    },
  })
  const busy = write.isPending
  const busySignal = useRef(onBusyChange)
  busySignal.current = onBusyChange
  // Reported only while busy, so mounting never clears the busy flag of another pane.
  useEffect(() => {
    if (!busy) return
    busySignal.current?.(true)
    return () => busySignal.current?.(false)
  }, [busy])

  const limits = style.data?.limits ?? LIMITS
  // Saved or draft text shows only once a read has answered for the current caller.
  const value: WritingStyleDraft = !style.isSuccess
    ? EMPTY
    : draft ?? { enabled: style.data.enabled, profile: style.data.profile, examples: style.data.examples }
  const editable = style.isSuccess && !style.isFetching && !write.isPending
  const profileCount = chars(value.profile)
  const profileTooLong = profileCount > limits.profile_max_chars
  // A rewrite needs a profile, so the switch saves on only with one; off, it saves as is.
  const profileMissing = value.enabled && !shared && !value.profile.trim()
  const badExample = value.examples.some(example => {
    const n = chars(example.trim())
    return n < limits.example_min_chars || n > limits.example_max_chars
  })
  const edit = (next: Partial<WritingStyleDraft>) => {
    if (draft === null) setBase(style.data?.revision ?? '')
    setDraft({ ...value, ...next })
  }
  const setExample = (index: number, text: string) =>
    edit({ examples: value.examples.map((example, i) => (i === index ? text : example)) })
  const readCode = errorCode(style.error)
  // The owner gate's refusal, which the members.writing_style row gives a teammate.
  const ownerOnly = readCode === 'owner_only'
  // A sign-in can change the caller: one in this tab, or one in another tab of this
  // origin, which shares the session cookie. The API client fires CALLER_CHANGED_EVENT
  // for each, on a pane with no cross-tab channel too. The event names no caller, so
  // each one starts the read over, and the form shows nothing saved, typed or written
  // until it answers. Only the machine owner's read answers, so the draft and a
  // write's outcome then come back.
  useEffect(() => {
    const reset = () => {
      void queryClient.resetQueries({ queryKey: ['member-writing-style', slug, member] })
    }
    window.addEventListener(CALLER_CHANGED_EVENT, reset)
    return () => window.removeEventListener(CALLER_CHANGED_EVENT, reset)
  }, [queryClient, slug, member])
  // A refusal names a caller who is not the machine owner, so the card drops the draft
  // and the last write's outcome. A failure that names no caller (the network, a lapsed
  // session) only hides them.
  const refused = ownerOnly
  const resetWrite = write.reset
  useEffect(() => {
    if (!refused) return
    setDraft(null)
    resetWrite()
  }, [refused, resetWrite])
  const readError = ownerOnly ? null : style.error ?? rosterError
  const saveError = style.isSuccess ? write.error : null
  const saveErrorTitle = write.variables?.kind === 'delete'
    ? i18nT('crewEditorNext.writing_style_delete_error')
    : i18nT('crewEditorNext.writing_style_save_error')
  const saveErrorText = !saveError
    ? null
    : errorCode(saveError) !== 'stale_revision'
      ? saveError instanceof Error ? saveError.message : String(saveError)
      : write.variables?.kind === 'delete'
        ? i18nT('crewEditorNext.writing_style_delete_stale', { action: i18nT('crewEditorNext.writing_style_delete') })
        : i18nT('crewEditorNext.writing_style_save_stale', { action: i18nT('crewEditorNext.writing_style_save') })
  const hasRecord = !!(style.data && (style.data.enabled || style.data.profile || style.data.examples.length))

  // Drops only this section's draft and the last write's outcome, with no request: the
  // record the last read returned shows again, or nothing after a read that failed, and
  // the editor's other sections keep their edits. It sends nothing, so it is off only
  // while a read or a write is out. A failed read turns every other control off, and
  // Discard is then the one way to drop this draft and keep the other sections' edits.
  const onDiscard = () => {
    setDraft(null)
    write.reset()
  }

  const onDelete = async () => {
    // The revision of the record on screen when Delete was pressed, before the confirm
    // opens. Delete shows only while no draft stands, so that is the record read.
    const revision = style.data?.revision ?? ''
    const ok = await confirm({
      title: i18nT('crewEditorNext.writing_style_delete_title'),
      body: i18nT('crewEditorNext.writing_style_delete_body'),
      confirmLabel: i18nT('crewEditorNext.writing_style_delete'),
    })
    if (ok) write.mutate({ kind: 'delete', revision })
  }

  if (ownerOnly) {
    // The server's message stays the `message`: it is the journal key that recovers
    // the refusal's structured report. The owner gate leads with its own sentence.
    return (
      <div className="flex flex-col gap-4" style={{ maxWidth: 620 }} data-testid="next-pane-writing-style">
        {/* No hand-off: the hand-off navigates to /chat and would discard the open
            editor's unsaved fields in its other sections. */}
        <ErrorNotice
          title={i18nT('crewEditorNext.writing_style_owner_only')}
          message={style.error instanceof Error ? style.error.message : String(style.error)}
          askAgent={false}
          testId="next-writing-style-owner-only"
        />
      </div>
    )
  }

  return (
    <div className="flex flex-col gap-4" style={{ maxWidth: 620 }} data-testid="next-pane-writing-style">
      {/* No hand-off: the hand-off navigates to /chat and would discard the open
          editor's unsaved fields and the draft typed here. */}
      <ErrorNotice
        title={i18nT('crewEditorNext.writing_style_load_error')}
        message={readError ? (readError instanceof Error ? readError.message : String(readError)) : null}
        askAgent={false}
        testId="next-writing-style-load-error"
      />
      <div className="flex items-start justify-between gap-3">
        <div className="flex min-w-0 flex-col gap-0.5">
          <div className="flex items-center gap-1">
            <label htmlFor="next-writing-style-enabled" className="text-[13px] text-text">
              {i18nT('crewEditorNext.writing_style_switch_label')}
            </label>
            <InfoTip
              text={`${i18nT('crewEditorNext.writing_style_frame')} ${i18nT('crewEditorNext.writing_style_backend_note')}`}
            />
          </div>
          <span id="next-writing-style-enabled-hint" className="text-[11px] text-muted">
            {shared ? i18nT('crewEditorNext.writing_style_shared') : i18nT('crewEditorNext.writing_style_switch_hint')}
          </span>
        </div>
        <Toggle
          id="next-writing-style-enabled"
          checked={value.enabled && !shared}
          onChange={enabled => edit({ enabled })}
          disabled={!editable || shared}
          describedBy="next-writing-style-enabled-hint"
          label={i18nT('crewEditorNext.writing_style_switch_label')}
        />
      </div>
      <div className="flex flex-col gap-1">
        <label
          id="next-writing-style-profile-label"
          htmlFor="next-writing-style-profile"
          className="text-[13px] text-text"
        >
          {i18nT('crewEditorNext.writing_style_profile_label')}
        </label>
        <textarea
          id="next-writing-style-profile"
          aria-labelledby="next-writing-style-profile-label"
          aria-describedby={profileMissing ? 'next-writing-style-profile-required' : undefined}
          aria-invalid={profileMissing || undefined}
          data-testid="next-writing-style-profile"
          disabled={!editable}
          rows={6}
          value={value.profile}
          onChange={e => edit({ profile: e.target.value })}
          placeholder={i18nT('crewEditorNext.writing_style_profile_placeholder')}
          className={`w-full resize-y rounded-md border bg-bg-elevated p-3 font-body text-sm leading-relaxed text-text outline-hidden transition-colors focus-ring ${profileMissing ? 'border-danger' : 'border-border'}`}
        />
        {profileMissing && (
          <span id="next-writing-style-profile-required" className="text-[11px] text-danger" data-testid="next-writing-style-profile-required">
            {i18nT('crewEditorNext.writing_style_profile_required')}
          </span>
        )}
        <span className={`text-[11px] ${profileTooLong ? 'text-danger' : 'text-muted'}`} data-testid="next-writing-style-count">
          {i18nT('crewEditorNext.writing_style_count', { used: profileCount, max: limits.profile_max_chars })}
        </span>
      </div>
      <div className="flex flex-col gap-2">
        <span className="text-[13px] text-text">{i18nT('crewEditorNext.writing_style_examples_label')}</span>
        <span className="text-[11px] text-muted">
          {i18nT('crewEditorNext.writing_style_examples_hint', {
            max: limits.examples_max,
            min: limits.example_min_chars,
            longest: limits.example_max_chars,
          })}
        </span>
        {value.examples.map((example, index) => {
          const n = chars(example.trim())
          const outOfRange = n < limits.example_min_chars || n > limits.example_max_chars
          const rangeId = `next-writing-style-example-${index}-range`
          return (
            <div key={index} className="flex items-start gap-2">
              <div className="flex min-w-0 flex-1 flex-col gap-1">
                <textarea
                  aria-label={i18nT('crewEditorNext.writing_style_example_label', { n: index + 1 })}
                  aria-describedby={outOfRange ? rangeId : undefined}
                  aria-invalid={outOfRange || undefined}
                  data-testid={`next-writing-style-example-${index}`}
                  disabled={!editable}
                  rows={2}
                  value={example}
                  onChange={e => setExample(index, e.target.value)}
                  placeholder={i18nT('crewEditorNext.writing_style_example_placeholder')}
                  className={`w-full resize-y rounded-md border bg-bg-elevated p-2 font-body text-sm text-text outline-hidden transition-colors focus-ring ${outOfRange ? 'border-danger' : 'border-border'}`}
                />
                {outOfRange && (
                  <span id={rangeId} className="text-[11px] text-danger" data-testid={`next-writing-style-example-range-${index}`}>
                    {i18nT('crewEditorNext.writing_style_example_out_of_range', {
                      used: n,
                      min: limits.example_min_chars,
                      longest: limits.example_max_chars,
                    })}
                  </span>
                )}
              </div>
              <Btn
                aria-label={i18nT('crewEditorNext.writing_style_example_remove', { n: index + 1 })}
                data-testid={`next-writing-style-example-remove-${index}`}
                disabled={!editable}
                onClick={() => edit({ examples: value.examples.filter((_e, i) => i !== index) })}
              >
                <X className="lucide-inline" />
              </Btn>
            </div>
          )
        })}
        {value.examples.length < limits.examples_max && (
          <div>
            <Btn
              data-testid="next-writing-style-example-add"
              disabled={!editable}
              onClick={() => edit({ examples: [...value.examples, ''] })}
            >
              <Plus className="lucide-inline" /> {i18nT('crewEditorNext.writing_style_example_add')}
            </Btn>
          </div>
        )}
      </div>
      {/* No hand-off, for the same reason as the read error above. */}
      <ErrorNotice
        title={saveErrorTitle}
        message={saveErrorText}
        askAgent={false}
        testId="next-writing-style-save-error"
      />
      <div className="flex flex-wrap gap-2">
        <Btn
          data-testid="next-writing-style-save"
          disabled={!editable || draft === null || profileTooLong || profileMissing || badExample}
          onClick={() => write.mutate({ kind: 'save', value: submitted(value, shared), revision: base })}
        >
          {saved && draft === null && style.isSuccess && write.variables?.kind === 'save'
            ? <><Check className="lucide-inline" /> {i18nT('pages.overview.memoryTab.saved')}</>
            : i18nT('crewEditorNext.writing_style_save')}
        </Btn>
        {draft !== null && (
          <Btn
            data-testid="next-writing-style-discard"
            disabled={style.isFetching || write.isPending}
            onClick={onDiscard}
          >
            {i18nT('components.markdownPanel.discard_changes_button')}
          </Btn>
        )}
        {/* Only with no draft, so Delete removes the saved record on screen, and the
            row holds two buttons at most: Save beside Discard changes or Delete. */}
        {hasRecord && draft === null && (
          <Btn
            danger
            data-testid="next-writing-style-delete"
            disabled={!editable}
            onClick={() => { void onDelete() }}
          >
            {i18nT('crewEditorNext.writing_style_delete')}
          </Btn>
        )}
      </div>
      {confirmDialog}
    </div>
  )
}
