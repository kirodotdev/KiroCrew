/**
 * The Notifications page's inbox where its card and its list do not fit side by side (a
 * phone, a folded screen): the open card is alone on screen, and Back shows the list.
 */
import { expect, it, vi } from 'vitest'
import { fireEvent, render, screen } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import NotificationInboxPane from '../components/notifications/NotificationInboxPane'

vi.mock('../hooks/useContainerWidth', () => ({ useContainerWidth: () => [() => {}, 358] }))
vi.mock('../components/notifications/useInboxLeaves', () => ({ useInboxLeaves: () => ({}) }))
vi.mock('../components/notifications/NotificationInbox', () => ({
  default: ({ onOpen }: { onOpen: (id: string) => void }) => <button type="button" onClick={() => onOpen('a')}>row</button>,
  NotificationInboxCard: ({ onBack }: { onBack?: () => void }) => <button type="button" onClick={onBack}>Back</button>,
}))

it('does not draw the list under an open card, and draws it again after Back', () => {
  const inbox = { items: [{ id: 'a' }], keys: new Map() } as never
  render(<MemoryRouter><NotificationInboxPane inbox={inbox} revealTs={null} /></MemoryRouter>)
  const list = screen.getByText('row').closest('[data-testid="notification-inbox-pane"] > div')
  expect(list).not.toHaveClass('opacity-0')
  fireEvent.click(screen.getByText('row'))
  expect(list).toHaveClass('opacity-0')
  fireEvent.click(screen.getByText('Back'))
  expect(list).not.toHaveClass('opacity-0')
})
