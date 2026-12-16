import { AppWindow } from 'lucide-react'
import { i18nT } from '../i18n/t'
import type { CrewChatApp } from '../types'

/** Which app opened this chat on the Crew API (`crew_api_chat_conversations`): "by"
 *  and its name, on the sidebar row and in the chat header, so it does not read as
 *  a tag. A keyboard stop, so a screen reader reads the whole sentence a cut name
 *  hides; the full name shows on pointer hover only. On the row
 *  it leads the title and is capped at 9rem; the header permits up to 16rem
 *  and shrinks the chip to leave room for its controls. */
export default function CrewChatAppChip({ app, full = false }: { app: CrewChatApp; full?: boolean }) {
  const label = i18nT('pages.chatSidebar.crew_chat_opened_by', { name: app.name })
  const shown = i18nT('pages.chatSidebar.crew_chat_by', { name: app.name })
  return (
    <span
      role="note"
      // eslint-disable-next-line jsx-a11y/no-noninteractive-tabindex -- a keyboard stop, so a cut name is read in full
      tabIndex={0}
      aria-label={label}
      title={label}
      data-testid="crew-chat-app-chip"
      className={`inline-flex min-w-0 items-center gap-0.5 rounded border border-border px-1 text-[10px] leading-4 text-muted focus-visible:outline focus-visible:outline-1 focus-visible:outline-accent ${full ? 'shrink max-w-[16rem]' : 'shrink-0 max-w-[9rem]'}`}
    >
      <AppWindow size={10} className="shrink-0" aria-hidden />
      <span className="truncate">{shown}</span>
    </span>
  )
}
