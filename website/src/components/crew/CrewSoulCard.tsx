import { useEffect, useRef, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Check } from 'lucide-react'
import { Btn, Toggle } from '../ui'
import ErrorNotice from '../ErrorNotice'
import { api } from '../../api/client'
import { membersRosterQuery } from '../../api/membersQuery'
import { i18nT } from '../../i18n/t'
import { useHeldReadError } from '../../utils/queryReadFailed'

/** The Bot editor's Focus section (stored as its Soul): the values this Bot
 *  chooses by where its rules leave a choice. It never sets how the Bot talks.
 *  The switch says whether any Focus reaches the prompt: on, the text here, or
 *  the default Focus shown under it when the text is empty. A switch the owner
 *  never set reads `enabled: null` and shows the shipped default; only a flip
 *  stores a choice, so a later change of that default never overrides one. Its own Save, like the
 *  memory cards, because it is stored apart from the Bot's config
 *  (`PUT /api/members/{slug}/soul`, owner only).
 *
 *  The slug comes from the Bots roster, not the editor's `memberId`: the crew
 *  manager opens the editor with the Bot's name there, and a Bot's slug is its
 *  persisted id. The draft is local, so the host blocks navigation while
 *  `onDirtyChange(true)` stands (`useCrewEditor`'s `memoryDirty`). */
export default function CrewSoulCard({ member, onDirtyChange }: {
  member: string
  onDirtyChange?: (dirty: boolean) => void
}) {
  const queryClient = useQueryClient()
  const roster = useQuery(membersRosterQuery)
  const slug = roster.data?.find(row => row.name === member)?.slug ?? ''
  // Held through the 30s re-read of a failed roster, which clears `error`
  // while it runs: keyed on `roster.error`, the notice would blink out for each re-read.
  const { error: rosterError } = useHeldReadError(roster)
  const queryKey = ['member-soul', slug, member] as const
  const soul = useQuery({
    queryKey,
    queryFn: () => api.memberSoul(slug, member),
    enabled: !!slug,
    retry: false,
    refetchOnMount: 'always',
  })
  // The person's unsaved text and switch, or null while they match the server.
  // `touched`: the owner flipped the switch in this draft. Only then does the
  // save send it; a text-only save sends none, so the gateway keeps the stored
  // switch and refuses the save (409) if another tab changed it meanwhile.
  const [draft, setDraft] = useState<{ soul: string; enabled: boolean | null; touched: boolean } | null>(null)
  const dirtySignal = useRef(onDirtyChange)
  dirtySignal.current = onDirtyChange
  useEffect(() => { dirtySignal.current?.(draft !== null) }, [draft])
  useEffect(() => () => dirtySignal.current?.(false), [])
  const [saved, setSaved] = useState(false)
  const savedTimer = useRef<ReturnType<typeof setTimeout> | null>(null)
  useEffect(() => () => { if (savedTimer.current) clearTimeout(savedTimer.current) }, [])

  const save = useMutation({
    mutationFn: (value: { soul: string; enabled: boolean | null; touched: boolean }) =>
      api.saveMemberSoul(slug, member, value.soul, value.touched ? value.enabled : undefined),
    onSuccess: (_result, value) => {
      // Keep text typed while the save was in flight (same rule as MemoryDocCard).
      setDraft(prev => {
        if (!prev || prev.enabled !== value.enabled) return prev
        if (prev.soul === value.soul && prev.touched === value.touched) return null
        return value.touched ? { ...prev, touched: false } : prev
      })
      setSaved(true)
      savedTimer.current = setTimeout(() => setSaved(false), 2000)
      void queryClient.invalidateQueries({ queryKey })
    },
  })

  const maxChars = soul.data?.max_chars ?? 4000
  const value = draft ?? { soul: soul.data?.soul ?? '', enabled: soul.data?.enabled ?? null, touched: false }
  const switchOn = value.enabled ?? soul.data?.enabled_default ?? false
  const defaultSoul = soul.data?.default_soul ?? ''
  const editable = soul.isSuccess && !soul.isFetching
  const charCount = Array.from(value.soul).length
  const tooLong = charCount > maxChars
  const edit = (next: Partial<{ soul: string; enabled: boolean | null; touched: boolean }>) => setDraft({ ...value, ...next })
  const readError = soul.error ?? rosterError ?? (roster.isSuccess && !slug ? new Error(i18nT('crewEditorNext.soul_no_bot')) : null)

  return (
    <div className="flex flex-col gap-4" style={{ maxWidth: 620 }} data-testid="next-pane-soul">
      <p className="m-0 text-[12px] text-muted">{i18nT('crewEditorNext.soul_frame')}</p>
      {/* No hand-off: this card sits inside the open crew editor, and the
          hand-off navigates to /chat and would discard the editor's unsaved
          crew fields and any Soul draft typed here. */}
      <ErrorNotice
        title={i18nT('crewEditorNext.soul_load_error')}
        message={readError ? (readError instanceof Error ? readError.message : String(readError)) : null}
        askAgent={false}
        testId="next-soul-load-error"
      />
      <textarea
        aria-label={i18nT('crewEditorNext.section_soul')}
        data-testid="next-soul-text"
        disabled={!editable}
        rows={10}
        value={value.soul}
        onChange={e => edit({ soul: e.target.value })}
        placeholder={i18nT('crewEditorNext.soul_placeholder')}
        className="w-full resize-y rounded-md border border-border bg-bg-elevated p-3 font-body text-sm leading-relaxed text-text outline-hidden transition-colors focus-ring"
      />
      <span className={`text-[11px] ${tooLong ? 'text-danger' : 'text-muted'}`} data-testid="next-soul-count">
        {i18nT('crewEditorNext.soul_count', { used: charCount, max: maxChars })}
      </span>
      <div className="flex items-start justify-between gap-3">
        <label htmlFor="next-soul-enabled" className="flex min-w-0 flex-col gap-0.5">
          <span className="text-[13px] text-text">{i18nT('crewEditorNext.soul_enabled_label')}</span>
          <span id="next-soul-enabled-hint" className="text-[11px] text-muted">{i18nT(!switchOn && value.soul.trim() ? 'crewEditorNext.soul_enabled_off_hint' : 'crewEditorNext.soul_enabled_hint')}</span>
        </label>
        <Toggle
          id="next-soul-enabled"
          checked={switchOn}
          onChange={enabled => edit({ enabled, touched: true })}
          disabled={!editable}
          describedBy="next-soul-enabled-hint"
          label={i18nT('crewEditorNext.soul_enabled_label')}
        />
      </div>
      {/* Reference text, not a field: shown only while the switch is on and the
          box above is empty, the one case where it is what the Bot follows. */}
      {defaultSoul && switchOn && !value.soul.trim() && (
        <div className="flex flex-col gap-1" data-testid="next-soul-default">
          <span className="text-[11px] font-medium text-muted">{i18nT('crewEditorNext.soul_default_caption')}</span>
          <p
            className="m-0 whitespace-pre-wrap border-l-2 border-border pl-3 text-[12px] leading-relaxed text-muted"
            data-testid="next-soul-default-text"
          >
            {defaultSoul}
          </p>
        </div>
      )}
      {/* No hand-off: a failed save leaves the Soul draft only in this
          textarea, and the hand-off navigates to /chat and would discard it
          along with the open editor's other unsaved edits. */}
      <ErrorNotice
        title={i18nT('crewEditorNext.soul_save_error')}
        message={save.error ? (save.error instanceof Error ? save.error.message : String(save.error)) : null}
        askAgent={false}
        testId="next-soul-save-error"
      />
      <div>
        <Btn
          data-testid="next-soul-save"
          disabled={!editable || draft === null || tooLong || save.isPending}
          onClick={() => save.mutate(value)}
        >
          {saved && draft === null
            ? <><Check className="lucide-inline" /> {i18nT('pages.overview.memoryTab.saved')}</>
            : i18nT('crewEditorNext.soul_save')}
        </Btn>
      </div>
    </div>
  )
}
