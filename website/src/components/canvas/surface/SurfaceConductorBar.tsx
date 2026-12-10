/**
 * The surface conductor, talked to from just above the canvas dock.
 *
 * One input and a status: working while the conductor's turn runs, and a
 * button to open the conversation beside the canvas when a tool is waiting for
 * the person's permission. Replies are read on the board itself and in that
 * conversation, not here. The first message creates the surface and its
 * conductor conversation; after that every message goes to the same one.
 *
 * This is not the artifact page's companion chat (its own button in the page
 * header): the conductor belongs to the surface and works on the canvas through
 * the surface's tools, sending larger work to its own workers.
 */

import { useEffect, useRef, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { useQuery } from '@tanstack/react-query'
import { ArrowUp, Maximize2, ShieldAlert, X } from 'lucide-react'
import { api } from '../../../api/client'
import type { ChatMessage } from '../../../types'
import { KiroGhostMark } from '../../KiroGhostMark'
import { FLOAT_SHADOW } from '../canvasPaint'

/** How often the conductor's conversation is read while the bar is open. */
const REPLY_POLL_MS = 2000

/** A tool permission the conductor's turn is still waiting on. */
export function waitingPermission(messages: readonly ChatMessage[]): boolean {
  return messages.some(m => {
    if (m.role !== 'permission' || m.meta?.resolved) return false
    try { return !(JSON.parse(m.cls || '{}') as { resolved?: unknown }).resolved } catch { return true }
  })
}

interface Props {
  conversation: string | null
  /** The conductor's conversation, creating the surface and conductor when needed. */
  ensure: () => Promise<string | null>
  /** Opens the board's chat beside the board; *conversation* is '' before the first message. */
  onOpenFull: (conversation: string) => void
  onClose: () => void
  /** Told whenever the conductor's turn starts or stops running. */
  onRunning?: (running: boolean) => void
  /** A message to send for the person (a starter prompt); each new `id` sends once. */
  queued?: { id: number; text: string } | null
  /** Run before a message goes out, typed or queued: the page saves the board first. */
  onSend?: () => Promise<unknown> | void
}

export default function SurfaceConductorBar({ conversation, ensure, onOpenFull, onClose, onRunning, queued, onSend }: Props) {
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
  const running = !!detail.data?.running
  const needsYou = running && waitingPermission(detail.data?.messages ?? [])
  const busy = running || sending
  useEffect(() => { onRunning?.(busy) }, [busy, onRunning])
  useEffect(() => () => onRunning?.(false), [onRunning])
  const sentQueued = useRef<number | null>(null)
  const sendRef = useRef<(given?: string) => Promise<void>>(async () => {})

  const send = async (given?: string) => {
    const message = (given ?? text).trim()
    if (!message || sending) return
    setSending(true)
    setFailed(null)
    if (given !== undefined) setText(message)
    try {
      await onSend?.()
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

  sendRef.current = send
  useEffect(() => {
    if (!queued || sentQueued.current === queued.id) return
    sentQueued.current = queued.id
    void sendRef.current(queued.text)
  }, [queued])

  return (
    <div data-testid="surface-conductor-bar" className="flex flex-col gap-2 rounded-2xl bg-bg-elevated p-2 text-text" style={{ boxShadow: FLOAT_SHADOW }}>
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
        {failed ? (
          <span className="max-w-[40%] shrink-0 truncate text-[12px] text-danger" data-testid="surface-conductor-status" title={failed}>{failed}</span>
        ) : needsYou && conversation ? (
          <button type="button" onClick={() => onOpenFull(conversation)} data-testid="surface-conductor-status"
            className="flex shrink-0 items-center gap-1.5 rounded-full bg-warn/15 px-2.5 py-1 text-[12px] font-medium text-warn-text hover:bg-warn/25">
            <ShieldAlert size={13} aria-hidden />{t('components.canvasSurface.conductor_needs_you')}
          </button>
        ) : busy ? (
          <span className="flex shrink-0 items-center gap-1.5 text-[12px] text-muted" data-testid="surface-conductor-status" aria-live="polite">
            <span className="h-1.5 w-1.5 animate-pulse rounded-full bg-accent" aria-hidden />{t('components.canvasSurface.conductor_working')}
          </span>
        ) : null}
        <button type="button" onClick={() => onOpenFull(conversation ?? '')} data-testid="surface-conductor-expand" title={t('components.canvasSurface.conductor_open_full')} aria-label={t('components.canvasSurface.conductor_open_full')}
          className="flex h-8 w-8 shrink-0 items-center justify-center rounded-lg text-muted hover:bg-bg-hover hover:text-text">
          <Maximize2 size={14} />
        </button>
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
