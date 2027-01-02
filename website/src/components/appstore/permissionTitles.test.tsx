/**
 * One title per permission family: the app card, the trust prompt and an update's new
 * permissions show `permissionTitle`'s words, which say what the app can do and not the
 * manifest's own terms. The app's page is held to the same words in
 * `test/AppDetailPageCoverage.test.tsx`.
 */
import { describe, it, expect, afterEach } from 'vitest'
import { act, render, screen, within } from '@testing-library/react'
import { i18next } from '../../i18n/all'
import type { Card } from '../../api/cards'
import { APP_INSTALL_GRANT_FIELD, AppToolsBody } from '../../cards/AppToolsBody'
import AddedPermissions from './AddedPermissions'
import TrustAppModal, { type TrustAppTarget } from './TrustAppModal'
import { permissionTitle } from './permissionTitles'

const grantCard = (label: string, after: string) => ({
  kind: 'app.install', params: { name: 'notes' }, changes: [{ field: APP_INSTALL_GRANT_FIELD, label, after }],
}) as unknown as Card

describe('permissionTitle', () => {
  afterEach(async () => { await act(async () => { await i18next.changeLanguage('en') }) })

  it.each([
    ['api', ['/api/status'], 'Use parts of Kiro Crew'],
    ['events', ['notification'], 'Get and send live updates'],
    ['mcpTools', ['recall'], 'Let its agents use Kiro Crew tools'],
    ['memory', 'app-scoped', 'Keep memories of its own'],
    ['memory', 'shared', 'Use the memory your chats share'],
    ['memory', 'True', 'Use memory'],
    // A card's row for a manifest's plain `true`.
    ['memory', 'yes', 'Use memory'],
    ['memory', 'read', 'Use memory: read'],
  ])('titles %s by what the app can do, and the app card shows it', (family, value, title) => {
    expect(permissionTitle(family, value)).toBe(title)
    render(<AppToolsBody card={grantCard(family, [value].flat().join(', '))} disabled={false} />)
    expect(within(screen.getByTestId('app-card-install-grant-list')).getByText(title)).toBeTruthy()
  })

  it('names a yes to memory in the reader’s language on an install card', async () => {
    await act(async () => { await i18next.changeLanguage('de') })
    render(<AppToolsBody card={grantCard('memory', 'yes')} disabled={false} />)
    const row = within(screen.getByTestId('app-card-install-grant-list')).getByRole('listitem')
    expect(row.textContent).toBe('Den Speicher nutzenDie App kann den Speicher von Kiro Crew nutzen.')
  })

  it.each([
    ['chatSlots', { chatSlots: true }],
    ['sandboxedChildren', { sandboxedChildren: true }],
    ['webhookSource', { webhookSource: true }],
    ['mcpInventory', { mcpInventory: true }],
  ] as [string, Partial<TrustAppTarget>][])('gives %s the same title on the card, in the trust prompt and for an update', (family, declared) => {
    const title = permissionTitle(family, true)!
    const card = render(<AppToolsBody card={grantCard(family, 'yes')} disabled={false} />)
    expect(screen.getByText(title)).toBeTruthy()
    card.unmount()
    const update = render(<AddedPermissions app="notes" added={{ permissions: { [family]: true } }} />)
    expect(screen.getByText(title)).toBeTruthy()
    update.unmount()
    const app = { name: 'notes', displayName: 'Notes', origin: 'registry', ...declared } as TrustAppTarget
    render(<TrustAppModal app={app} pending={false} failed={false} granted={false} onCancel={() => {}} onConfirm={() => {}} />)
    expect(within(screen.getByRole('dialog')).getByText(title)).toBeTruthy()
  })
})
