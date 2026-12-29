/** Read-only preview of a closed session, opened from the Older Sessions pane.
 *
 *  A resume clears the transcript's `closed` flag and publishes a live tab, so
 *  it cannot double as a way to look at an old conversation. This dialog reads
 *  `GET /api/sessions/{key}/preview`, which changes nothing, and leaves
 *  reopening to its own Resume session button. */
import { useQuery } from '@tanstack/react-query'
import { History } from 'lucide-react'

import { api } from '../../api/client'
import type { SessionPreview } from '../../api/client/sessions'
import { isStatusRow } from '../../app-sdk/protocol/statusRow'
import { readMessageQuote, stripQuoteBlock } from '../../chat-core/composer/messageQuote'
import { ChatTranscriptSkeleton } from '../../components/ChatTranscriptSkeleton'
import { CuedScrollBox } from '../../components/chat-input/CuedScrollBox'
import ErrorNotice from '../../components/ErrorNotice'
import MarkdownRenderer from '../../components/MarkdownRenderer'
import Modal from '../../components/Modal'
import { Btn } from '../../components/ui'
import { WidgetFrameProfileContext } from '../../components/widgetFrameProfile'
import { assistantSpokenSource } from '../../hooks/useTranscriptAnnouncement'
import { i18nT } from '../../i18n/t'
import { isRetryNotice } from '../../lib/retryNotice'
import type { ChatMessage } from '../../types'
import { parseErrorCode, reportForError } from '../../utils/errorReport'
import { parseFiles } from '../../utils/fileTokens'
import { isHiddenInvisibleAssistantRow, isRetractedSteerRow } from '../../utils/invisibleText'
import { renderUserContent } from '../chat/ChatPageMessageContent'
import { startNoticeKey } from '../chat/ErrorCard'
import { selectErrorRuns } from '../chat/errorRuns'
import { resolveGatewayNotice } from '../chat/gatewayNotice'
import { isHiddenSupersededSteer } from '../chat/groupDisplayItems'
import QuoteCard from '../chat/QuoteCard'
import { resolveWakeCard } from '../chat/RecoveryCard'
import { MessageByline, OtherSenderBubble } from '../chat/shared-crew/MessageByline'

/** Roles the preview draws. Error rows keep an interrupted turn from looking
 *  complete. Tool rows and system notices belong to the live tab; a reader
 *  looking back at an old conversation wants the exchange itself. */
const SHOWN_ROLES = new Set(['user', 'assistant', 'error'])

/** Plain-text rows take their direction from their own first strong character, as
 *  the composer and the session title do, so a Hebrew or Arabic turn reads in order. */
const PLAIN_TEXT_DIRECTION = { unicodeBidi: 'plaintext', textAlign: 'start' } as const

/** The structured code from a failed preview read, when it carries one. */
function previewFailureCode(error: unknown): string | undefined {
  // An `ApiError` carries the raw body; the journal's report is the fallback.
  const body = (error as { body?: unknown } | null)?.body
  return parseErrorCode(typeof body === 'string' ? body : undefined) ?? reportForError(error)?.code
}

/** Plain wording for the failures the preview read names by `code`. Anything
 *  else keeps the request's own message, which is also the key `ErrorNotice`
 *  looks the structured report up by. */
function previewFailureMessage(error: unknown, code: string | undefined): string {
  if (code === 'transcript_changed') return i18nT('pages.chatSidebar.history_preview_changed')
  if (code === 'session_not_found') return i18nT('pages.chatSidebar.history_preview_missing')
  if (code === 'history_corpus_unreadable' || code === 'no_conversation_log') return i18nT('pages.chatSidebar.history_preview_unreadable')
  return error instanceof Error ? error.message : String(error)
}

export interface HistoryPreviewTarget {
  key: string
  title: string
}

type PreviewRow = SessionPreview['messages'][number]

interface ShownPreviewRow {
  row: PreviewRow
  index: number
  content: string
}

/** Rows the dialog draws after the shared status, invisible, error-run and superseded-steer rules. */
function shownRows(preview: SessionPreview | undefined): ShownPreviewRow[] {
  if (!preview) return []
  const shown: ShownPreviewRow[] = []
  const messages = preview.messages as ChatMessage[]
  const foldedErrors = selectErrorRuns(messages).folded
  messages.forEach((row, index) => {
    if (isStatusRow(row) || isHiddenSupersededSteer(messages, index)) return
    // A steer taken back keeps its attachments in `meta.files`; the live chat
    // draws a retraction notice, so the preview must not show them as said.
    if (isRetractedSteerRow(row)) return
    // A scheduled wake-up is stored as a `user` row carrying `meta.wake`: the
    // gateway's prompt, never something a person typed.
    if (resolveWakeCard(row)) return
    if (!SHOWN_ROLES.has(row.role) || typeof row.content !== 'string') return
    if (row.role === 'assistant' && isHiddenInvisibleAssistantRow(row, { fileChips: false, steerChip: false })) return
    let content = row.role === 'assistant' ? assistantSpokenSource(row.content) : row.content
    if (row.role === 'error') {
      // A later row of a run of identical failures draws nothing, as in the
      // live transcript. A retry notice means the gateway queued this turn
      // again, so the row reports no failure.
      if (foldedErrors.has(row) || isRetryNotice(row)) return
      const notice = resolveGatewayNotice(row, messages, index)
      if (notice?.card === 'notice') return
      // The copy the chat's ErrorCard shows: a stamped session-start notice
      // reads from the catalog, then a gateway notice, then the stored text.
      const startNotice = startNoticeKey(row.meta)
      if (startNotice) content = i18nT(startNotice)
      else if (notice?.card === 'error') content = notice.text
    }
    const text = content.trim()
    const hasAttachments = row.role === 'user' && parseFiles(
      content,
      row.meta as Record<string, unknown> | undefined,
    ).length > 0
    if (text === '' && !hasAttachments) return
    shown.push({ row, index, content })
  })
  return shown
}

/** A user row as the chat draws it: a carried quote as its own card above the
 *  typed body, and a teammate's row on the other side under their name. */
function PreviewUserRow({ content, meta }: { content: string; meta: Record<string, unknown> | undefined }) {
  const quote = readMessageQuote(meta)
  const body = quote ? stripQuoteBlock(content, quote) : content
  return (
    <OtherSenderBubble meta={meta}>
      {other => (
        // A carried quote's card takes no width of its own (`w-0 min-w-full`), so the
        // row keeps a floor, as the chat's `UserMessage` does, capped by the dialog.
        <div className={`${other ? 'self-start' : 'self-end'} max-w-[85%]${quote ? ' min-w-[min(16rem,100%)]' : ''}`}>
          {/* Not gated on `other`: the byline names an app's row in a personal Crew
              too, and draws nothing for the reader's own row. */}
          <MessageByline meta={meta} />
          <div dir="auto" className="rounded-lg bg-bg-elevated border border-border px-3 py-2 break-words" style={PLAIN_TEXT_DIRECTION}>
            {quote && <QuoteCard quote={quote} variant="sent" />}
            {renderUserContent({ content: body, meta })}
          </div>
        </div>
      )}
    </OtherSenderBubble>
  )
}

export default function HistoryPreviewModal({ target, onClose, onResume, resumeDisabled = false }: {
  /** The row being previewed; `null` keeps the dialog closed. */
  target: HistoryPreviewTarget | null
  onClose: () => void
  /** The explicit reopen. The caller resumes; this dialog only asks. */
  onResume: (target: HistoryPreviewTarget) => void
  /** Offline: the transcript may still be on screen, but a resume cannot run. */
  resumeDisabled?: boolean
}) {
  const key = target?.key ?? null
  // Keyed per session, so a late answer for a row the user has moved past is
  // cached under its own key and never painted over the current one. `gcTime: 0`
  // drops the entry once the dialog unmounts, so each open is a fresh read: the
  // client default `staleTime: Infinity` would otherwise serve the first page of
  // a transcript that has grown since.
  const { data: preview, error, isPending, refetch, isFetching } = useQuery({
    queryKey: ['session-preview', key],
    queryFn: ({ signal }) => api.sessionPreview(key as string, signal),
    enabled: key !== null,
    gcTime: 0,
    retry: false,
  })
  const failureCode = error ? previewFailureCode(error) : undefined
  const rows = shownRows(preview)
  // The list row's title comes from `GET /api/sessions`, which does not
  // display-redact it; the preview read does. So only the loaded preview's title
  // names the dialog, and the generic label stands in while it loads or fails.
  const heading = preview?.title || i18nT('pages.chatSidebar.history_preview_transcript')

  return (
    <Modal
      open={target !== null}
      onClose={onClose}
      title={<span className="flex items-center gap-2 min-w-0"><History size={16} className="shrink-0" aria-hidden="true" /><bdi dir="auto" className="truncate">{heading}</bdi></span>}
      ariaLabel={i18nT('pages.chatSidebar.history_preview_dialog', { title: heading })}
      maxWidth={760}
      height="75vh"
      footer={
        <div className="flex items-center justify-end gap-2">
          <Btn type="button" onClick={onClose}>{i18nT('pages.chatSidebar.close')}</Btn>
          {/* After a failed read the dialog has shown nothing, so reopening must
              not be the emphasized way out: Resume drops to a plain button and
              Try again inside the notice is the next step. */}
          <Btn
            type="button"
            primary={!error}
            disabled={resumeDisabled || target === null || failureCode === 'session_not_found'}
            onClick={() => { if (target) onResume(target) }}
          >{i18nT('pages.chatSidebar.resume_session')}</Btn>
        </div>
      }
    >
      <div className="flex h-full min-h-0 flex-col gap-3 text-sm" data-testid="history-preview">
        <p className="text-[12px] text-muted m-0">{i18nT('pages.chatSidebar.history_preview_notice')}</p>
        {isPending && !error && (
          // The transcript's own silhouette while it loads; the status line
          // carries the wait for screen readers.
          <div className="relative min-h-[260px]" aria-busy="true">
            <div role="status" className="sr-only">{i18nT('pages.chatSidebar.history_preview_loading')}</div>
            <ChatTranscriptSkeleton />
          </div>
        )}
        {error && (
          <ErrorNotice
            title={i18nT('pages.chatSidebar.history_preview_failed')}
            message={previewFailureMessage(error, failureCode)}
            report={reportForError(error)}
            askAgent
            onHandoff={onClose}
            testId="history-preview-error"
            actions={
              <Btn type="button" disabled={isFetching} onClick={() => { void refetch() }}>
                {i18nT('pages.chatSidebar.history_preview_retry')}
              </Btn>
            }
          />
        )}
        {preview?.has_more && (
          <p className="text-[12px] text-muted m-0" data-testid="history-preview-partial">
            {i18nT('pages.chatSidebar.history_preview_truncated')}
          </p>
        )}
        {preview && rows.length === 0 && (
          <div className="text-[12px] text-muted" data-testid="history-preview-empty">{i18nT('pages.chatSidebar.history_preview_empty')}</div>
        )}
        {rows.length > 0 && (
          <CuedScrollBox className="flex-1 min-h-0" label={i18nT('pages.chatSidebar.history_preview_transcript')}>
            {/* The welcome profile gives a widget no way into a composer and no
                save, so a click inside a preview widget cannot write to the active
                chat's draft. User rows render as the chat draws them, with no file
                or folder opener, so an attached image shows and nothing writes. */}
            <WidgetFrameProfileContext.Provider value="welcome">
              <ol className="list-none m-0 p-0 flex flex-col gap-3" aria-label={i18nT('pages.chatSidebar.history_preview_transcript')}>
                {rows.map(({ row, index, content }) => (
                  <li key={index} className={row.role === 'user' ? 'flex flex-col max-w-full' : row.role === 'error' ? 'self-center max-w-full' : 'max-w-full'}>
                    {row.role === 'assistant' && (
                      <div className="text-[11px] font-semibold text-muted mb-1">
                        {i18nT('pages.chatSidebar.history_preview_agent')}
                      </div>
                    )}
                    {row.role === 'user'
                      ? <PreviewUserRow content={content} meta={row.meta as Record<string, unknown> | undefined} />
                      : row.role === 'error'
                        ? (
                            // ErrorNotice, not the chat's ErrorCard: some ErrorCard
                            // branches draw a control from the row's metadata alone,
                            // such as the agent-spec pin, and this dialog writes nothing.
                            // The dialog holds no draft, so the hand-off closes it and
                            // loses nothing.
                            <div dir="auto" style={PLAIN_TEXT_DIRECTION}>
                              <ErrorNotice message={content} askAgent onHandoff={onClose} />
                            </div>
                          )
                        : <MarkdownRenderer content={content} softBreaks readOnlyCode blockedLinks={row.meta?.link_blocks} redactions={row.meta?.redactions} />}
                  </li>
                ))}
              </ol>
            </WidgetFrameProfileContext.Provider>
          </CuedScrollBox>
        )}
      </div>
    </Modal>
  )
}
