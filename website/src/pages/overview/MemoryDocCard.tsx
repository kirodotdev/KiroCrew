import { useState, useEffect, useRef } from 'react'
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query'
import { Check, Loader2 } from 'lucide-react'
import { Card, CardTitle, Btn } from '../../components/ui'
import InfoTip from '../../components/InfoTip'
import { MemoryScopeNotice, memoryQueryRetry } from './MemoryStoreCard'
import { i18nT } from '../../i18n/t'
import { queryReadFailed } from '../../utils/queryReadFailed'

/** One markdown memory document, as an editable card.
 *
 *  `store` is threaded to both the read and the write so the card cannot show one
 *  store's body and save it into another. The caller REMOUNTS this per store (a
 *  `key`), which is what discards `draft` on a store change: a draft typed
 *  against one store is not a draft of the next one, and carrying it across would
 *  make the Save button overwrite a document the user never looked at. */
export default function MemoryDocCard({ docKey, store, title, info, rows, mono, placeholder, read, write, onDirtyChange, saveLabel }: {
  /** Query-key segment naming the document — `preferences`, `projects`, `history`. */
  docKey: string
  store: string
  title: string
  info?: string
  rows: number
  mono?: boolean
  placeholder: string
  read: (store?: string) => Promise<{ content?: string; content_redacted?: boolean }>
  /** `base` is the loaded text the draft was started from. */
  write: (content: string, store?: string, base?: string) => Promise<unknown>
  onDirtyChange?: (dirty: boolean) => void
  /** Overrides the bare "Save" on the button. The crewmate editor passes a
   *  surface-specific label ("Save profile") so it does not collide with the
   *  editor's footer "Save changes" and the approvals card's own save control
   *  — the three-identical-"Save" hesitation the UX review flagged. The
   *  standalone Memory tab/panel leave it unset and keep the plain "Save". */
  saveLabel?: string
}) {
  const queryClient = useQueryClient()
  const doc = useQuery({
    queryKey: ['memory-doc', docKey, store],
    queryFn: () => read(store || undefined),
    retry: memoryQueryRetry,
    // A cached clean response must be confirmed again before Save is enabled.
    // The backend has the final CAS guard, but this keeps a remounted editor from
    // offering an action while its source may already require masking.
    refetchOnMount: 'always',
    // As the Save below: the gateway is usually on loopback, whatever the browser says.
    networkMode: 'always',
    // Only a read that failed is tried again on a reconnect: never under a draft or a Save.
    refetchOnReconnect: query => (query.state.status === 'error' ? 'always' : false),
  })
  /** The user's in-progress body, or null when they have not typed since the last
   *  load. Null rather than "equal to the server copy" so a background refetch
   *  can update an untouched card without racing the textarea. */
  const [draft, setDraft] = useState<string | null>(null)
  const dirtySignal = useRef(onDirtyChange)
  dirtySignal.current = onDirtyChange
  useEffect(() => { dirtySignal.current?.(draft !== null) }, [draft])
  useEffect(() => () => dirtySignal.current?.(false), [])
  const [saved, setSaved] = useState(false)
  const savedTimer = useRef<ReturnType<typeof setTimeout> | null>(null)
  useEffect(() => () => { if (savedTimer.current) clearTimeout(savedTimer.current) }, [])

  /** The text the next Save is checked against (its `base`): the loaded text the
   *  draft was started from. A background refetch never moves it, so a draft typed
   *  over an older copy is refused (409) and stays in the card instead of replacing
   *  what was written since. The box takes no typing while its Save is in flight,
   *  so no draft outlives a Save with a base the user never saw. */
  const draftBase = useRef<string | undefined>(undefined)
  const loaded = doc.data?.content
  /** True from a written Save until the read that follows it lands. The box is
   *  read-only for that read, not disabled, so focus and the caret stay in it. */
  const [settling, setSettling] = useState(false)
  useEffect(() => { if (!doc.isFetching) setSettling(false) }, [doc.isFetching])

  const save = useMutation({
    // The gateway is usually on loopback: a browser that reports itself offline must
    // not park the Save or its confirming read, or the card would sit on a stale base.
    networkMode: 'always',
    mutationFn: ({ content, base }: { content: string; base: string | undefined }) => write(content, store || undefined, base),
    onSuccess: (_result, { content: saved }) => {
      setSettling(true)
      // Clear the draft ONLY when it is still what was saved. A PUT of a whole
      // document is not instant, and the textarea stays editable while it is in
      // flight — so an unconditional reset discards every keystroke typed during
      // the request, reverts the textarea to the refetched server copy, and shows
      // a green Saved badge over the loss. `disabled={save.isPending}` blocks a
      // second click, not typing, so it does not close that window.
      setDraft(prev => (prev === saved ? null : prev))
      setSaved(true)
      savedTimer.current = setTimeout(() => setSaved(false), 2000)
      queryClient.invalidateQueries({ queryKey: ['memory-doc', docKey, store] })
    },
  })

  const contentRedacted = doc.data?.content_redacted === true
  // Cached clean content must not remain writable while its confirming refetch is
  // pending or failed. A concurrent sensitive write is also enforced server-side;
  // keeping `draft` intact here lets the owner recover unrelated edits after the
  // refusal instead of losing them to the newly masked response.
  const editable = doc.isSuccess && !doc.isFetching && !doc.error && !contentRedacted
  const saving = save.isPending || (settling && doc.isFetching && doc.isSuccess && !contentRedacted)
  const value = draft ?? loaded ?? ''
  return (
    <Card>
      <CardTitle>
        {title} {info && <InfoTip text={info} />}{' '}
        <Btn disabled={!saving && !editable} busy={saving} onClick={() => save.mutate({ content: value, base: draft === null ? loaded : draftBase.current })}>
          {saving ? <><Loader2 size={14} className="lucide-inline animate-spin" aria-hidden="true" /> {i18nT('pages.settings.remoteCrewPanel.saving')}</>
            : saved && draft === null ? <><Check className="lucide-inline" /> {i18nT('pages.overview.memoryTab.saved')}</> : saveLabel ?? i18nT('pages.overview.memoryTab.save')}
        </Btn>
      </CardTitle>
      <MemoryScopeNotice error={doc.error ?? save.error} />
      {queryReadFailed(doc) && onDirtyChange && <Btn className="mb-3 min-h-11 aria-disabled:opacity-30 aria-disabled:cursor-default" aria-disabled={doc.isFetching || undefined} onClick={() => { if (!doc.isFetching) void doc.refetch() }}>{i18nT('memoryV2.retry_read')}</Btn>}
      {contentRedacted && <p role="status" className="mb-3 text-[13px] text-warn">{i18nT('memoryV2.sensitive_document_read_only')}</p>}
      <textarea
        aria-label={title}
        disabled={!editable && !saving}
        readOnly={saving}
        aria-busy={saving || undefined}
        className={`w-full bg-bg-elevated border border-border rounded-md p-3 text-text text-sm ${mono ? 'font-mono' : 'font-body'} outline-hidden resize-y leading-relaxed transition-colors focus-ring ${saving ? 'cursor-progress' : ''}`}
        rows={rows}
        value={value}
        onChange={e => {
          if (draft === null) draftBase.current = loaded
          setDraft(e.target.value)
        }}
        placeholder={placeholder}
      />
    </Card>
  )
}
