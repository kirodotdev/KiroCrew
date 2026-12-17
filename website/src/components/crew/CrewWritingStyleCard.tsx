import { useEffect, useRef, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Check, Plus, X } from 'lucide-react'
import { Btn, Toggle } from '../ui'
import ErrorNotice from '../ErrorNotice'
import InfoTip from '../InfoTip'
import { api } from '../../api/client'
import type { MemberWritingStyle, WritingStyleDraft } from '../../api/client/agents'
import { errorCode } from '../../api/cards'
import { membersRosterQuery } from '../../api/membersQuery'
import { i18nT } from '../../i18n/t'
import { useHeldReadError } from '../../utils/queryReadFailed'
import { useDialogConfirm } from './useDialogConfirm'

const LIMITS = { profile_max_chars: 2000, examples_max: 3, example_min_chars: 40, example_max_chars: 280 }

const chars = (text: string) => Array.from(text).length

/** One write of the card: a Save of the draft or a Delete of the record. */
type Write = { kind: 'save'; value: WritingStyleDraft } | { kind: 'delete' }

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
 *  blocks navigation while `onDirtyChange(true)` stands. A Save or Delete in flight
 *  reports `onBusyChange(true)` until it settles, so the host keeps this pane, and
 *  the notice of its outcome, open. */
export default function CrewWritingStyleCard({ member, onDirtyChange, onBusyChange }: {
  member: string
  onDirtyChange?: (dirty: boolean) => void
  onBusyChange?: (busy: boolean) => void
}) {
  const queryClient = useQueryClient()
  const roster = useQuery(membersRosterQuery)
  const slug = roster.data?.find(row => row.name === member)?.slug ?? ''
  const { error: rosterError } = useHeldReadError(roster)
  const queryKey = ['member-writing-style', slug, member] as const
  const style = useQuery({
    queryKey,
    queryFn: () => api.memberWritingStyle(slug, member),
    enabled: !!slug,
    retry: false,
    refetchOnMount: 'always',
  })
  const [draft, setDraft] = useState<WritingStyleDraft | null>(null)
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
    mutationFn: (w: Write) =>
      w.kind === 'save'
        ? api.saveMemberWritingStyle(slug, member, w.value)
        : api.deleteMemberWritingStyle(slug, member),
    onSuccess: (_result, w) => {
      const committed = w.kind === 'save' ? w.value : EMPTY
      // Into the cache before the draft clears, so the form shows what was committed
      // while the follow-up read runs, or when it fails.
      queryClient.setQueryData<MemberWritingStyle>(queryKey, old => (old ? { ...old, ...committed } : old))
      setDraft(prev =>
        w.kind === 'delete' || (prev && JSON.stringify(submitted(prev, shared)) === JSON.stringify(committed))
          ? null
          : prev,
      )
      if (w.kind === 'save') {
        setSaved(true)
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
  const value: WritingStyleDraft = draft ?? {
    enabled: style.data?.enabled ?? false,
    profile: style.data?.profile ?? '',
    examples: style.data?.examples ?? [],
  }
  const editable = style.isSuccess && !style.isFetching && !write.isPending
  const profileCount = chars(value.profile)
  const profileTooLong = profileCount > limits.profile_max_chars
  const badExample = value.examples.some(example => {
    const n = chars(example.trim())
    return n < limits.example_min_chars || n > limits.example_max_chars
  })
  const edit = (next: Partial<WritingStyleDraft>) => setDraft({ ...value, ...next })
  const setExample = (index: number, text: string) =>
    edit({ examples: value.examples.map((example, i) => (i === index ? text : example)) })
  const ownerOnly = errorCode(style.error) === 'machine_owner_only'
  const readError = ownerOnly
    ? null
    : style.error ?? rosterError ?? (roster.isSuccess && !slug ? new Error(i18nT('crewEditorNext.writing_style_no_bot')) : null)
  const saveError = write.error
  const saveErrorTitle = write.variables?.kind === 'delete'
    ? i18nT('crewEditorNext.writing_style_delete_error')
    : i18nT('crewEditorNext.writing_style_save_error')
  const hasRecord = !!(style.data && (style.data.enabled || style.data.profile || style.data.examples.length))

  const onDelete = async () => {
    const ok = await confirm({
      title: i18nT('crewEditorNext.writing_style_delete_title'),
      body: i18nT('crewEditorNext.writing_style_delete_body'),
      confirmLabel: i18nT('crewEditorNext.writing_style_delete'),
    })
    if (ok) write.mutate({ kind: 'delete' })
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
            <InfoTip text={i18nT('crewEditorNext.writing_style_frame')} />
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
          data-testid="next-writing-style-profile"
          disabled={!editable}
          rows={6}
          value={value.profile}
          onChange={e => edit({ profile: e.target.value })}
          placeholder={i18nT('crewEditorNext.writing_style_profile_placeholder')}
          className="w-full resize-y rounded-md border border-border bg-bg-elevated p-3 font-body text-sm leading-relaxed text-text outline-hidden transition-colors focus-ring"
        />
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
          return (
            <div key={index} className="flex items-start gap-2">
              <textarea
                aria-label={i18nT('crewEditorNext.writing_style_example_label', { n: index + 1 })}
                data-testid={`next-writing-style-example-${index}`}
                disabled={!editable}
                rows={2}
                value={example}
                onChange={e => setExample(index, e.target.value)}
                placeholder={i18nT('crewEditorNext.writing_style_example_placeholder')}
                className={`w-full resize-y rounded-md border bg-bg-elevated p-2 font-body text-sm text-text outline-hidden transition-colors focus-ring ${outOfRange ? 'border-danger' : 'border-border'}`}
              />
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
        message={saveError ? (saveError instanceof Error ? saveError.message : String(saveError)) : null}
        askAgent={false}
        testId="next-writing-style-save-error"
      />
      <div className="flex flex-wrap gap-2">
        <Btn
          data-testid="next-writing-style-save"
          disabled={!editable || draft === null || profileTooLong || badExample}
          onClick={() => write.mutate({ kind: 'save', value: submitted(value, shared) })}
        >
          {saved && draft === null && write.variables?.kind === 'save'
            ? <><Check className="lucide-inline" /> {i18nT('pages.overview.memoryTab.saved')}</>
            : i18nT('crewEditorNext.writing_style_save')}
        </Btn>
        {hasRecord && (
          <Btn danger data-testid="next-writing-style-delete" disabled={!editable} onClick={() => { void onDelete() }}>
            {i18nT('crewEditorNext.writing_style_delete')}
          </Btn>
        )}
      </div>
      {confirmDialog}
    </div>
  )
}
