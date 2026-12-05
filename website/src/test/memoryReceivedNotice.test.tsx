/**
 * The `memory_received` notice a bot gets when another chat's memories were copied
 * into its memory: who sent them, how many, and how many were already there.
 */
import { describe, it, expect } from 'vitest'
import { render, screen } from '@testing-library/react'
import i18next from 'i18next'
import '../i18n/all'
import { isSystemNoticeKind, isSystemNoticeRow } from '../lib/systemNotice'
import { SystemNoticeRow, memoryReceivedNoticeText } from '../pages/chat/CompactionCard'
import type { ChatMessage } from '../types'

const counts = { copied: 4, existing: 1, kept_own: 1, deleted: 0, failed: 0 }
const row = (received?: Record<string, unknown>): ChatMessage =>
  ({ role: 'assistant', content: 'gateway text', meta: { kind: 'memory_received', ...(received ? { memory_received: received } : {}) } }) as ChatMessage
const t = (key: string, opts: Record<string, unknown>) => i18next.t(`components.changeCards.${key}`, opts)

describe('memory received notice', () => {
  it('is a system notice, so last-real-message scans skip it', () => {
    expect(isSystemNoticeKind('memory_received')).toBe(true)
    expect(isSystemNoticeRow(row({ sender: 'bob', ...counts }))).toBe(true)
  })

  it('names the sender and counts every row that arrived, then the ones already there', () => {
    render(<SystemNoticeRow message={row({ sender: 'bob', ...counts })} />)
    const first = t('memory_received_from', { name: 'bob', count: 6, formatted: '6' })
    const there = t('memory_received_existing', { count: 2, formatted: '2' })
    expect(screen.getByText(`${first} ${there}`)).toBeTruthy()
  })

  it('says Global memory sent them when there is no sender, and leaves out an empty second sentence', () => {
    const text = memoryReceivedNoticeText(row({ sender: '', ...counts, existing: 0, kept_own: 0 }))
    expect(text).toBe(t('memory_received_global', { count: 4, formatted: '4' }))
  })

  it('falls back to the gateway text without a payload', () => {
    expect(memoryReceivedNoticeText(row())).toBe('gateway text')
  })

  it('joins sentences with no space after a full-width stop', async () => {
    await i18next.changeLanguage('zh-CN')
    try {
      const text = memoryReceivedNoticeText(row({ sender: 'bob', ...counts }))
      const first = t('memory_received_from', { name: 'bob', count: 6, formatted: '6' })
      expect(first.endsWith('。')).toBe(true)
      expect(text).toBe(first + t('memory_received_existing', { count: 2, formatted: '2' }))
    } finally {
      await i18next.changeLanguage('en')
    }
  })
})
