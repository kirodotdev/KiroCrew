import { useOwnerOnlyAction } from '../../hooks/sharedCrew/useOwnerOnlyAction'
import { useCallback, useEffect, useRef, useState } from 'react'
import { flushSync } from 'react-dom'
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query'
import { ChevronLeft, Copy, Download, Archive, X, RefreshCw, Link2, ArrowUpRight, Tag } from 'lucide-react'
import { Card, Btn, Badge, ContentSkeleton } from '../../components/ui'
import Clickable from '../../components/Clickable'
import MarkdownRenderer from '../../components/MarkdownRenderer'
import ErrorNotice from '../../components/ErrorNotice'
import { errMessage } from '../../utils/thunkError'
import { knowledgeApi } from './api'
import { typeBadgeVariant, formatDate, useCopy, itemTypeLabel, itemStatusLabel, itemTags, tagsToField, tagsFromField } from './helpers'
import type { KnowledgeItem, Entity, SourceLocation } from './types'
import { pathBasename } from '../../utils/pathBasename'
import { fmtNumber } from '../../i18n/format'

import { i18nT } from '../../i18n/t'
import { useImeGuard } from '../../hooks/useImeGuard'
import { useLatestMutationError } from '../../utils/latestMutationError'
import { useConfirm } from '../../components/ConfirmDialog'
function highlightEntities(text: string, entities: Entity[], onEntityClick?: (name: string) => void) {
  if (!entities?.length) return text
  const names = [...entities].sort((a, b) => b.name.length - a.name.length).map(e => e.name.replace(/[.*+?^${}()|[\]\\]/g, '\\$&'))
  const regex = new RegExp(`(${names.join('|')})`, 'g')
  const parts = text.split(regex)
  const nameSet = new Set(entities.map(e => e.name))
  return parts.map((part, i) => nameSet.has(part)
    ? <Clickable key={i} className="inline bg-accent/20 text-accent rounded px-0.5 cursor-pointer hover:bg-accent/30" onClick={() => onEntityClick?.(part)}>{part}</Clickable>
    : part)
}

/** A citation's text: the artifact or file (else the source's name), its section, its line range. */
function citationText(loc: SourceLocation): string {
  const doc = loc.artifact_name || (loc.file_path && (pathBasename(loc.file_path) || loc.file_path)) || loc.source_name || loc.section_title || loc.source_id
  const parts = [loc.section_title && loc.section_title !== doc ? `${doc} · ${loc.section_title}` : doc]
  if (loc.chunk_range) parts.push(`(${loc.chunk_range})`)
  return parts.join(' ')
}

/** The server's reason for a failed request, or a plain line when it gave none. */
function failureText(error: unknown): string {
  return errMessage(error) || i18nT('pages.knowledge.detailView.error_no_reason')
}

function RelatedItems({ itemId, entities, audience = '', handOff }: { itemId: string; entities: Entity[]; audience?: string; handOff: boolean }) {
  const { data: related = [], isError, error } = useQuery({
    queryKey: ['knowledge-related', itemId, audience],
    // The page's audience picker narrows related items as it narrows the list.
    queryFn: () => knowledgeApi<(KnowledgeItem & { shared_entities?: number })[]>(
      `/items/${itemId}/related${audience ? `?audience=${encodeURIComponent(audience)}` : ''}`),
    enabled: (entities?.length ?? 0) > 0,
  })

  // A failed read is not "no related items": say so instead of hiding the card,
  // and over a list from an earlier read, say the list may be out of date.
  const notice = (
    // No hand-off while the tag field holds an unsaved draft.
    <ErrorNotice
      askAgent={handOff}
      className="mb-3"
      testId="knowledge-related-error"
      title={i18nT('pages.knowledge.detailView.related_load_failed')}
      message={isError ? failureText(error) : ''}
    />
  )

  if (!related.length) return notice

  return (
    <>
    {notice}
    <Card className="!mb-3">
      <div className="text-[13px] font-semibold text-text-strong mb-2">{i18nT('pages.knowledge.detailView.related_items_count', { count: related.length })}</div>
      <div className="space-y-1">
        {related.map(r => (
          <div key={r.id} className="text-[12px] text-text flex items-center gap-2">
            <Link2 size={10} className="text-accent shrink-0" />
            <span className="truncate flex-1">{r.title}</span>
            {r.shared_entities && <span className="text-[10px] text-muted">{i18nT('pages.knowledge.detailView.shared_count', { count: r.shared_entities, n: fmtNumber(r.shared_entities) })}</span>}
            <Badge variant={typeBadgeVariant(r.item_type)}>{itemTypeLabel(r.item_type)}</Badge>
          </div>
        ))}
      </div>
    </Card>
    </>
  )
}

/** Drop the open item from one cached list under the 'knowledge-items' prefix.
 *  That prefix also holds the source-first view's counts, whose payload has no
 *  `items` array, so only item-shaped entries are rewritten (as the list page's
 *  bulk actions do); the counts are corrected by the refetch on success. */
function dropItemFrom(itemId: string) {
  return (old: { items: KnowledgeItem[]; total: number } | undefined) => {
    if (!old || !Array.isArray(old.items)) return old
    const kept = old.items.filter(i => i.id !== itemId)
    return { ...old, items: kept, total: old.total - (old.items.length - kept.length) }
  }
}

function TagEditor({ itemId, currentTags, onDirtyChange, locked = false }: {
  itemId: string; currentTags: string; onDirtyChange: (dirty: boolean) => void
  /** Another write on this item is in flight (archive, unarchive, delete): its
   *  answer can close the view, so no tag text may be typed meanwhile. */
  locked?: boolean
}) {
  const ime = useImeGuard()
  const queryClient = useQueryClient()
  const [editing, setEditing] = useState(false)
  // Stored as a JSON array string ("[]" when empty) or, from an older edit, a comma list.
  const tags = itemTags(currentTags)
  // The field quotes a tag that holds a comma, and a save sends the list, which
  // the store keeps as a JSON array, so every tag keeps its own boundary.
  const prefill = tagsToField(tags)
  const [value, setValue] = useState(currentTags)
  // An open field whose text differs from the saved tags holds a draft the page
  // must not discard: its hand-offs stay off and its exits ask first.
  const dirty = editing && value !== prefill
  useEffect(() => { onDirtyChange(dirty) }, [dirty, onDirtyChange])
  useEffect(() => () => onDirtyChange(false), [onDirtyChange])
  // Saving the field as it opened writes nothing.
  const save = () => {
    if (readOnly) return
    if (value === prefill) close()
    else saveMutation.mutate(tagsFromField(value))
  }
  // The Edit button that opens the field. Closing the field unmounts whatever
  // had focus in it (the input, or its Save or Cancel button), and a browser
  // then drops focus to document.body, so every close hands focus back here
  // once the button has remounted. The field has no blur handler, so there is no
  // pointer-blur path to exclude.
  const triggerRef = useRef<HTMLButtonElement | null>(null)
  const close = () => {
    // Commit the close now: a save closes from its PATCH callback, outside any
    // event, and a frame that ran before React's own commit would still find
    // the field focused and skip the hand-off below.
    flushSync(() => setEditing(false))
    // A closed editor has no save to explain, so its failure goes with it.
    saveMutation.reset()
    // Only take back focus the unmount dropped: a save can resolve after the
    // user has already moved on to another control, and that control keeps it.
    requestAnimationFrame(() => {
      const at = document.activeElement
      if (at === null || at === document.body) triggerRef.current?.focus({ preventScroll: true })
    })
  }

  const saveMutation = useMutation({
    mutationFn: (tags: string[]) =>
      knowledgeApi(`/items/${itemId}`, { method: 'PATCH', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ tags }) }),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['knowledge-item', itemId] })
      queryClient.invalidateQueries({ queryKey: ['knowledge-items'] })
      close()
    },
  })
  // While a write on this item is in flight its answer may close the field or
  // the whole view, so the field takes no new text until the answer is in: a
  // draft can only exist when no write can drop it.
  const readOnly = locked || saveMutation.isPending
  // Cancel and Escape wait for a save in flight: closing would reset the save's
  // observer and lift the lock while its PATCH still runs, and its answer would
  // then close a field reopened with a new draft.
  const cancel = () => { if (!saveMutation.isPending) close() }

  if (!editing) {
    return (
      <div className="flex items-center gap-2 text-[12px]">
        <Tag size={11} className="text-muted" />
        {tags.length > 0 ? (
          <div className="flex flex-wrap gap-1">
            {tags.map((t, i) => (
              <span key={i} className="px-1.5 py-0.5 bg-bg-elevated border border-border rounded text-[11px] text-text">{t}</span>
            ))}
          </div>
        ) : <span className="text-muted">{i18nT('pages.knowledge.detailView.no_tags')}</span>}
        <button ref={triggerRef} onClick={() => { if (readOnly) return; setValue(prefill); setEditing(true) }}
          aria-disabled={readOnly || undefined}
          className="text-accent text-[11px] bg-transparent border-none cursor-pointer hover:underline aria-disabled:opacity-50 aria-disabled:cursor-default aria-disabled:no-underline">{i18nT('pages.knowledge.detailView.edit')}</button>
      </div>
    )
  }

  return (
    <>
    <div className="flex items-center gap-2">
      <Tag size={11} className="text-muted shrink-0" />
      <input aria-label={i18nT('pages.knowledge.detailView.comma_separated_tags')} value={value} onChange={e => { if (!readOnly) setValue(e.target.value) }} placeholder={i18nT('pages.knowledge.detailView.tag1_tag2_tag3')}
        readOnly={readOnly}
        className="flex-1 px-2 py-1 text-[12px] bg-bg-elevated border border-border rounded outline-hidden focus-ring read-only:opacity-60"
        {...ime.bindEnter({ onEnter: save, onEscape: cancel })}
        autoFocus />
      {/* `aria-disabled` plus the guard, NOT `disabled`, which leaves the tab
          order and drops a keyboard user's focus while the save is in flight. */}
      <button type="button" onClick={() => { if (!saveMutation.isPending) save() }}
        aria-disabled={saveMutation.isPending || undefined} aria-busy={saveMutation.isPending || undefined}
        className="text-[11px] text-accent bg-transparent border-none cursor-pointer aria-disabled:opacity-50 aria-disabled:cursor-default">{i18nT('pages.knowledge.detailView.save')}</button>
      <button onClick={cancel} aria-disabled={saveMutation.isPending || undefined}
        className="text-[11px] text-muted bg-transparent border-none cursor-pointer aria-disabled:opacity-50 aria-disabled:cursor-default">{i18nT('pages.knowledge.detailView.cancel')}</button>
    </div>
    {/* No hand-off: the tag field holds the unsaved tag draft. */}
    <ErrorNotice
      variant="inline"
      className="mt-1"
      testId="knowledge-tags-save-error"
      title={i18nT('pages.knowledge.detailView.tags_save_failed')}
      message={saveMutation.isError ? failureText(saveMutation.error) : ''}
      onDismiss={() => saveMutation.reset()}
    />
    </>
  )
}

// The same reader as the tag chips: the store keeps a JSON array string, an
// older edit a comma list.
function isMarkdownContent(item: KnowledgeItem): boolean {
  return itemTags(item.tags).some(t => t === 'content_type:markdown')
}

export default function DetailView({ itemId, onBack, onEntityClick, audience = '', onTagDraftChange, leave = go => go() }: {
  itemId: string; onBack: () => void; onEntityClick?: (name: string) => void; audience?: string
  /** Whether the tag field holds an unsaved draft. */
  onTagDraftChange?: (dirty: boolean) => void
  /** Runs an exit that would discard that draft, after the page has asked. */
  leave?: (go: () => void) => void
}) {
  const queryClient = useQueryClient()
  const [tagDraft, setTagDraft] = useState(false)
  const reportTagDraft = useCallback((dirty: boolean) => { setTagDraft(dirty); onTagDraftChange?.(dirty) }, [onTagDraftChange])
  const openEntity = (name: string) => leave(() => onEntityClick?.(name))
  const { confirm, confirmDialog, confirmOpen } = useConfirm()
  // The archive or delete can finish after this view moved to another item or
  // unmounted; only the view still showing that item navigates back.
  const currentItemIdRef = useRef<string | null>(itemId)
  useEffect(() => {
    currentItemIdRef.current = itemId
    return () => { currentItemIdRef.current = null }
  }, [itemId])
  const { data: item, isLoading: loading, isError: loadFailed, error: loadError } = useQuery({
    queryKey: ['knowledge-item', itemId],
    queryFn: () => knowledgeApi<KnowledgeItem>(`/items/${itemId}`),
  })

  const dropFromList = dropItemFrom(itemId)

  const archiveMutation = useMutation({
    mutationFn: ({ id, status }: { id: string; status: string }) =>
      knowledgeApi(`/items/${id}`, { method: 'PATCH', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ status }) }),
    onMutate: async () => {
      await queryClient.cancelQueries({ queryKey: ['knowledge-items'] })
      const prev = queryClient.getQueriesData({ queryKey: ['knowledge-items'] })
      queryClient.setQueriesData<{ items: KnowledgeItem[]; total: number }>({ queryKey: ['knowledge-items'] }, dropFromList)
      return { prev }
    },
    onError: (_err, _vars, ctx) => {
      ctx?.prev.forEach(([key, data]) => queryClient.setQueryData(key, data))
    },
    onSuccess: (_data, { id }) => {
      queryClient.invalidateQueries({ queryKey: ['knowledge-items'] })
      queryClient.invalidateQueries({ queryKey: ['knowledge-item', id] })
      if (currentItemIdRef.current === id) onBack()
    },
  })

  const deleteHeld = useOwnerOnlyAction('library.delete')
  const deleteMutation = useMutation({
    mutationFn: (id: string) => knowledgeApi(`/items/${id}`, { method: 'DELETE' }),
    onMutate: async (id) => {
      await queryClient.cancelQueries({ queryKey: ['knowledge-items'] })
      const prev = queryClient.getQueriesData({ queryKey: ['knowledge-items'] })
      queryClient.setQueriesData<{ items: KnowledgeItem[]; total: number }>({ queryKey: ['knowledge-items'] }, dropItemFrom(id))
      return { prev }
    },
    onError: (_err, _vars, ctx) => {
      ctx?.prev.forEach(([key, data]) => queryClient.setQueryData(key, data))
    },
    onSuccess: (_data, id) => {
      queryClient.invalidateQueries({ queryKey: ['knowledge-items'] })
      queryClient.invalidateQueries({ queryKey: ['knowledge-stats'] })
      // The Sources rows' item counts come from the sources list.
      queryClient.invalidateQueries({ queryKey: ['knowledge-sources'] })
      if (currentItemIdRef.current === id) onBack()
    },
  })

  const actionError = useLatestMutationError(archiveMutation, deleteMutation)
  const handleDelete = async () => {
    if (deleteMutation.isPending || !item || confirmOpen) return
    const id = item.id
    const ok = await confirm({
      title: i18nT('pages.knowledge.detailView.delete'),
      body: i18nT('pages.knowledge.detailView.permanently_delete_this_item'),
      confirmLabel: i18nT('pages.knowledge.detailView.delete'),
    })
    if (ok) deleteMutation.mutate(id)
  }

  const { copied, copy } = useCopy()
  const copyContent = () => {
    if (!item) return
    copy(item.content || item.summary || item.title)
  }

  if (loading) return <>{confirmDialog}<ContentSkeleton /></>
  // A failed read is not a missing item: "not found" in front of an outage
  // sends the user looking for an item that is still there.
  if (loadFailed && !item) {
    return (
      <div className="animate-rise">
        {confirmDialog}
        <button onClick={onBack} className="flex items-center gap-1 text-muted hover:text-text text-[13px] mb-3 bg-transparent border-none cursor-pointer"><ChevronLeft size={14} /> {i18nT('pages.knowledge.detailView.back_to_list')}</button>
        <ErrorNotice
          askAgent
          testId="knowledge-item-load-error"
          title={i18nT('pages.knowledge.detailView.load_failed')}
          message={failureText(loadError)}
        />
      </div>
    )
  }
  if (!item) return <>{confirmDialog}<div className="text-muted text-sm">{i18nT('pages.knowledge.detailView.item_not_found')}</div></>

  return (
    <div className="animate-rise">
      {confirmDialog}
      <button onClick={() => leave(onBack)} className="flex items-center gap-1 text-muted hover:text-text text-[13px] mb-3 bg-transparent border-none cursor-pointer"><ChevronLeft size={14} /> {i18nT('pages.knowledge.detailView.back_to_list')}</button>
      {/* A failed refresh over the cached item: what is below may be out of date.
          No hand-off while the tag field holds an unsaved draft. */}
      <ErrorNotice
        askAgent={!tagDraft}
        className="mb-3"
        testId="knowledge-item-load-error"
        title={i18nT('pages.knowledge.detailView.load_failed')}
        message={loadFailed ? failureText(loadError) : ''}
      />
      <h2 className="text-lg font-bold text-text-strong mb-1">{item.title}</h2>
      <div className="flex items-center gap-2 mb-2">
        <Badge variant={typeBadgeVariant(item.item_type)}>{itemTypeLabel(item.item_type)}</Badge>
        <span className="text-[11px] text-muted">{formatDate(item.updated_at)}</span>
        <span className={`text-[11px] ${item.status === 'active' ? 'text-ok' : 'text-muted'}`}>{itemStatusLabel(item.status)}</span>
        {item.namespace && item.namespace !== 'default' && <span className="bg-accent/10 text-accent px-1.5 py-0.5 rounded text-[10px]">{item.namespace}</span>}
      </div>

      <div className="mb-4">
        <TagEditor itemId={item.id} currentTags={item.tags || ''} onDirtyChange={reportTagDraft}
          locked={archiveMutation.isPending || deleteMutation.isPending} />
      </div>

      {item.summary && (
        <Card className="!mb-3">
          <div className="text-[13px] font-semibold text-text-strong mb-1">{i18nT('pages.knowledge.detailView.summary')}</div>
          <div className="text-sm text-text whitespace-pre-wrap">{item.summary}</div>
          {item.source_locations?.map((loc, i) => (
            <div key={i} className="text-[11px] text-accent mt-1 flex items-center gap-0.5" title={loc.file_path || undefined} data-testid="knowledge-citation">
              <ArrowUpRight size={10} className="inline text-accent" /> {citationText(loc)}
            </div>
          ))}
        </Card>
      )}

      {!!item.entities?.length && (
        <Card className="!mb-3">
          <div className="text-[13px] font-semibold text-text-strong mb-2">{i18nT('pages.knowledge.detailView.entities_count', { count: item.entities.length })}</div>
          <div className="flex flex-wrap gap-1.5">
            {item.entities.map(e => (
              <Clickable key={e.id} onClick={() => openEntity(e.name)}
                className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full bg-bg-elevated border border-border text-[12px] text-text cursor-pointer hover:border-accent">
                <span className="text-accent">{e.entity_type}</span> {e.name}
              </Clickable>
            ))}
          </div>
        </Card>
      )}

      {!!item.relations?.length && (
        <Card className="!mb-3">
          <div className="text-[13px] font-semibold text-text-strong mb-2">{i18nT('pages.knowledge.detailView.relations_count', { count: item.relations.length })}</div>
          <div className="space-y-1">
            {item.relations.map(r => (
              <div key={r.id} className="text-[12px] text-muted flex items-center gap-1">
                <Link2 size={10} className="text-accent" />
                <Clickable className="text-accent hover:underline cursor-pointer" onClick={() => openEntity(r.source_name || r.source_id)}>{r.source_name || r.source_id}</Clickable>
                <span className="text-text">{r.relation_type}</span>
                <Clickable className="text-accent hover:underline cursor-pointer" onClick={() => openEntity(r.target_name || r.target_id)}>{r.target_name || r.target_id}</Clickable>
              </div>
            ))}
          </div>
        </Card>
      )}

      <RelatedItems itemId={item.id} entities={item.entities || []} audience={audience} handOff={!tagDraft} />

      <Card className="!mb-3">
        <div className="text-[13px] font-semibold text-text-strong mb-1">{i18nT('pages.knowledge.detailView.content')}</div>
        {isMarkdownContent(item) ? (
          <div className="text-[12px] text-text max-h-96 overflow-y-auto bg-bg-elevated rounded p-3">
            {/* MarkdownRenderer sanitizes rendered HTML output via rehypeSanitize plugin
               (components/markdown/sanitize.ts) — strips javascript:/data:/vbscript: URLs,
               event handler attributes, and dangerous tags (script/iframe/object/embed) */}
            <MarkdownRenderer content={item.content || ''} />
          </div>
        ) : (
          <pre className="text-[12px] text-text whitespace-pre-wrap max-h-96 overflow-y-auto font-mono bg-bg-elevated rounded p-3">{highlightEntities(item.content || '', item.entities || [], openEntity)}</pre>
        )}
        {isMarkdownContent(item) && !!item.entities?.length && (
          <div className="mt-2 flex flex-wrap gap-1 border-t border-border pt-2">
            <span className="text-[11px] text-muted mr-1">{i18nT('pages.knowledge.detailView.entities_in_this_chunk')}</span>
            {item.entities.map(e => (
              <Clickable key={e.id} onClick={() => openEntity(e.name)}
                className="inline-flex items-center gap-0.5 px-1.5 py-0.5 rounded bg-accent/10 text-accent text-[11px] cursor-pointer hover:bg-accent/20">
                {e.name}
              </Clickable>
            ))}
          </div>
        )}
      </Card>

      {item._score !== undefined && (
        <div className="text-[11px] text-muted mb-3">
          {i18nT('pages.knowledge.detailView.match_score', { type: item._match_type, score: item._score.toFixed(3) })}
        </div>
      )}

      <div className="flex gap-2 flex-wrap">
        <Btn onClick={copyContent}><Copy size={12} /> {copied ? i18nT('pages.knowledge.detailView.copied') : i18nT('pages.knowledge.detailView.copy_content')}</Btn>
        <Btn onClick={() => { const a = document.createElement('a'); a.href = `/api/knowledge/items/${item.id}/export`; a.download = `${item.title}.knowledge`; a.click() }}><Download size={12} /> {i18nT('pages.knowledge.detailView.export')}</Btn>
        {/* `aria-disabled` plus the guard, NOT `disabled`, which leaves the tab
            order and drops a keyboard user's focus while the request runs. */}
        {item.status === 'archived'
          ? <Btn aria-disabled={archiveMutation.isPending || undefined} aria-busy={archiveMutation.isPending || undefined} className="aria-disabled:opacity-30 aria-disabled:cursor-not-allowed" onClick={() => { if (!archiveMutation.isPending) leave(() => archiveMutation.mutate({ id: item.id, status: 'active' })) }}><RefreshCw size={12} /> {i18nT('pages.knowledge.detailView.unarchive')}</Btn>
          : <Btn aria-disabled={archiveMutation.isPending || undefined} aria-busy={archiveMutation.isPending || undefined} className="aria-disabled:opacity-30 aria-disabled:cursor-not-allowed" onClick={() => { if (!archiveMutation.isPending) leave(() => archiveMutation.mutate({ id: item.id, status: 'archived' })) }}><Archive size={12} /> {i18nT('pages.knowledge.detailView.archive')}</Btn>}
        <Btn disabled={deleteHeld} title={deleteHeld ? i18nT('sharedCrew.owner_only') : undefined} aria-disabled={deleteMutation.isPending || undefined} aria-busy={deleteMutation.isPending || undefined} className="aria-disabled:opacity-30 aria-disabled:cursor-not-allowed" onClick={() => { void handleDelete() }}><X size={12} /> {i18nT('pages.knowledge.detailView.delete')}</Btn>
      </div>
      {/* No hand-off while the tag field holds an unsaved draft. */}
      {actionError != null && (
        <ErrorNotice
          askAgent={!tagDraft}
          className="mt-2"
          variant="inline"
          message={(actionError instanceof Error ? actionError.message : '') || i18nT('pages.knowledge.detailView.action_failed')}
        />
      )}
    </div>
  )
}
