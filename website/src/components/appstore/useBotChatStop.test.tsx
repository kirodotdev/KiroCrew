/**
 * The notice for Bot chats a disable or uninstall did not stop names each Bot
 * as the roster does: the first Bot, which has no display name of its own,
 * reads as its localized name rather than its config key.
 */
import { describe, it, expect } from 'vitest'
import { render, screen } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import { Provider } from 'react-redux'
import type { MemberRosterRow } from '../../api/client'
import { MEMBERS_ROSTER_QUERY_KEY } from '../../api/membersQuery'
import { i18nT } from '../../i18n/t'
import { createTestStore } from '../../test/helpers'
import { useBotChatStop } from './useBotChatStop'

function Notice({ slug }: { slug: string }) {
  return <>{useBotChatStop(() => {}, { action: 'disable', app: 'secretary', display: 'Secretary', slugs: [slug] }).notice}</>
}

function renderNotice(slug: string, row: Pick<MemberRosterRow, 'name' | 'display_name'>) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  const roster: MemberRosterRow[] = [{ ...row, slug, slot_key: `member-${slug}`, running: false }]
  qc.setQueryData(MEMBERS_ROSTER_QUERY_KEY, roster)
  render(
    <Provider store={createTestStore()}>
      <QueryClientProvider client={qc}>
        <MemoryRouter>
          <Notice slug={slug} />
        </MemoryRouter>
      </QueryClientProvider>
    </Provider>,
  )
}

const expectNamed = (shown: string) => {
  expect(screen.getByText(i18nT('pages.appsPage.disable_bot_chat_stop_failed', { count: 1, name: 'Secretary', slugs: shown }))).toBeInTheDocument()
  expect(screen.getByRole('button', { name: i18nT('pages.appsPage.bot_chat_stop_retry', { count: 1, bots: shown, name: 'Secretary' }) })).toBeInTheDocument()
}

describe('useBotChatStop names the Bots it could not stop', () => {
  it('names the first Bot as the roster shows it, not by its config key', () => {
    renderNotice('mate', { name: 'mate' })
    expectNamed(i18nT('components.assistantWelcome.default_name'))
  })

  it('shows a display name the first Bot has', () => {
    renderNotice('mate', { name: 'mate', display_name: 'Scout' })
    expectNamed('Scout')
  })

  it('names any other Bot without a display name by its name', () => {
    renderNotice('writer', { name: 'writer' })
    expectNamed('writer')
  })
})
