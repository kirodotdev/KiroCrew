/**
 * The surface conductor, talked to from just above the canvas dock.
 *
 * One input and the conductor's newest reply. The first message creates the
 * surface and its conductor conversation; after that every message goes to the
 * same conversation, which also opens in full beside the canvas or in Chat.
 *
 * This is not the artifact page's companion chat (its own button in the page
 * header): the conductor belongs to the surface, and its threads and agents work
 * on the canvas through the surface's tools.
 */

import { useState } from 'react'
import { useTranslation } from 'react-i18next'
import { useQuery } from '@tanstack/react-query'
import { ArrowUp, Maximize2, X } from 'lucide-react'
import { api } from '../../../api/client'
import { KiroGhostMark } from '../../KiroGhostMark'
import { FLOAT_SHADOW } from '../canvasPaint'

/** How often the conductor's conversation is read while the bar is open. */
const REPLY_POLL_MS = 2000

interface Props {
  conversation: string | null
  /** The conductor's conversation, creating the surface and conductor when needed. */
  ensure: () => Promise<string | null>
  onOpenFull: (conversation: string) => void
  onClose: () => void
}

export default function SurfaceConductorBar({ conversation, ensure, onOpenFull, onClose }: Props) {
  const { t } = useTranslation()
  const [text, setText] = useState('')
  const [sending, setSending] = useState(false)
  const [failed, setFailed] = useState<string | null>(null)
  const detail = useQuery({
    queryKey: ['surface-conductor', conversation],
    queryFn: () => api.chatSlotDetail(conversation!, 8),
    enabled: !!conversation,
    refetchInterval: REPLY_POLL_MS,
    refetchIntervalInBackground: false,
  })
  const messages = detail.data?.messages ?? []
  const reply = [...messages].reverse().find(m => (m.role === 'assistant' || m.role === 'streaming') && m.content?.trim())
  const running = !!detail.data?.running

  const send = async () => {
    const message = text.trim()
    if (!message || sending) return
    setSending(true)
    setFailed(null)
    try {
      const key = conversation ?? await ensure()
      if (!key) return
      const r = await api.sendChat(message, key, undefined, undefined, undefined, 'auto')
      if (!r.ok) throw new Error(t('components.canvasSurface.conductor_send_failed'))
      setText('')
      void detail.refetch()
    } catch (err) {
      setFailed(err instanceof Error ? err.message : String(err))
    } finally {
      setSending(false)
    }
  }

  return (
    <div data-testid="surface-conductor-bar" className="flex flex-col gap-2 rounded-2xl bg-bg-elevated p-2 text-text" style={{ boxShadow: FLOAT_SHADOW }}>
      {(reply || running || failed) && (
        <div className="max-h-48 overflow-auto rounded-xl bg-card px-3 py-2 text-[13px] text-card-fg" data-testid="surface-conductor-reply">
          {failed ? <span className="text-danger">{failed}</span>
            : running && !reply ? <span className="animate-pulse text-muted">{t('components.canvasSurface.conductor_working')}</span>
              : <span className="whitespace-pre-wrap">{reply?.content}</span>}
          {running && reply && <div className="mt-1 animate-pulse text-[11px] text-muted">{t('components.canvasSurface.conductor_working')}</div>}
        </div>
      )}
      <form className="flex items-center gap-2" onSubmit={e => { e.preventDefault(); void send() }}>
        <span className="ml-1 flex shrink-0 text-accent"><KiroGhostMark size={20} /></span>
        <input
          autoFocus
          data-testid="surface-conductor-input"
          value={text}
          onChange={e => setText(e.target.value)}
          onKeyDown={e => { e.stopPropagation(); if (e.key === 'Escape') onClose() }}
          placeholder={t('components.canvasSurface.conductor_placeholder')}
          aria-label={t('components.canvasSurface.conductor_placeholder')}
          className="min-w-0 flex-1 bg-transparent px-1 py-1.5 text-[14px] text-text outline-none placeholder:text-muted"
        />
        {conversation && (
          <button type="button" onClick={() => onOpenFull(conversation)} title={t('components.canvasSurface.conductor_open_full')} aria-label={t('components.canvasSurface.conductor_open_full')}
            className="flex h-8 w-8 shrink-0 items-center justify-center rounded-lg text-muted hover:bg-bg-hover hover:text-text">
            <Maximize2 size={14} />
          </button>
        )}
        <button type="submit" disabled={!text.trim() || sending} aria-label={t('components.canvasSurface.conductor_send')} title={t('components.canvasSurface.conductor_send')}
          data-testid="surface-conductor-send"
          className="flex h-8 w-8 shrink-0 items-center justify-center rounded-lg bg-accent text-accent-fg disabled:opacity-40">
          <ArrowUp size={16} />
        </button>
        <button type="button" onClick={onClose} aria-label={t('components.canvasSurface.conductor_close')} title={t('components.canvasSurface.conductor_close')}
          className="flex h-8 w-8 shrink-0 items-center justify-center rounded-lg text-muted hover:bg-bg-hover hover:text-text">
          <X size={14} />
        </button>
      </form>
    </div>
  )
}
