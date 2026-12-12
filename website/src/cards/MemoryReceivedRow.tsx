/**
 * One line in a bot's chat for memories a `memory.send` card copied into its
 * memory (`chat_cards.memory_received_row`): who sent them and how many arrived.
 *
 * It has nothing to press, so it is the same plain centred line as the
 * pinned-memory row (`QuietLine`). Each finished copy writes its own row, and the
 * row stays in the transcript like any other, so a reload draws it again where it was.
 */
import { Inbox } from 'lucide-react'
import { fmtNumber } from '../i18n/format'
import { i18nT } from '../i18n/t'
import { useLanguageGeneration } from '../i18n/useLanguageGeneration'
import { QuietLine } from './LessonSavedRow'

export interface MemoryReceivedRef {
  surface: 'received'
  id: string
  slot: string
  /** The sending bot's shown name as the gateway recorded it; empty for Global memory. */
  sender: string
  /** How many memories this send added to the bot's memory; rows it already had are not counted. */
  count: number
}

export function memoryReceivedText(entry: Pick<MemoryReceivedRef, 'sender' | 'count'>): string {
  const vars = { count: entry.count, formatted: fmtNumber(entry.count) }
  return entry.sender
    ? i18nT('components.changeCards.memory_received_from', { ...vars, name: entry.sender })
    : i18nT('components.changeCards.memory_received_global', vars)
}

export default function MemoryReceivedRow({ entry }: { entry: MemoryReceivedRef }) {
  // Subscribe so a language switch repaints the localized line.
  useLanguageGeneration()
  return <QuietLine icon={Inbox} text={memoryReceivedText(entry)} testId="memory-received" />
}
