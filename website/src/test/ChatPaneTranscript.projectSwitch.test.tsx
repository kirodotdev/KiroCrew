/**
 * A Split View pane draws its transcript through `useChatPaneRenderers`. A
 * project-changed row there offers the same switch as the single-chat page,
 * through the handlers the pane hands in, and stays text where it hands none.
 */
import { describe, it, expect, vi } from 'vitest'
import { fireEvent, screen } from '@testing-library/react'
import { renderWithProviders } from './helpers'
import { useChatPaneRenderers } from '../components/ChatPaneTranscript'
import { resolveRenderer, type MessageRenderContext } from '../app-sdk/messageRenderers'
import type { ChatMessage } from '../types'

// The app loads the error card on first use (lazyErrorCard.tsx); these specs read the loaded card.
vi.mock('../pages/chat/lazyErrorCard', async () => ({ ErrorCard: (await import('../pages/chat/ErrorCard')).ErrorCard }))

const changed = {
  role: 'error',
  cls: '',
  ts: 'p1',
  content: 'project_identity_changed: x',
  meta: { code: 'project_identity_changed', member: 'reviewer', project: '/work/p' },
} as unknown as ChatMessage
const asked = { role: 'user', cls: '', ts: 'p0', content: 'go' } as unknown as ChatMessage
const messages = [asked, changed]

const ctx = {
  index: 1,
  messages,
  running: false,
  key: 'k1',
  hideCardOwnedOAuth: false,
  autoDeniedIds: new Set<string>(),
  wrapper: (children) => children,
  row: (children) => children,
} as MessageRenderContext

function Pane({ onSwitchProject }: { onSwitchProject?: (path: string) => void }) {
  const { renderers } = useChatPaneRenderers({
    slotKey: 's1',
    busyMode: 'split',
    crewmateTranscript: undefined,
    messages,
    onSwitchProject,
    onOpenProjectPicker: onSwitchProject ? () => {} : undefined,
    resume: { continuable: false, interrupted: false, continuing: false, onContinue: () => {} },
  })
  return <>{resolveRenderer(changed, renderers)?.render(changed, ctx)}</>
}

describe('a chat pane offers the project switch on a project-changed row', () => {
  it('switches through the handler the pane hands in', () => {
    const onSwitchProject = vi.fn()
    renderWithProviders(<Pane onSwitchProject={onSwitchProject} />)
    fireEvent.click(screen.getByTestId('error-card-switch-project'))
    expect(onSwitchProject).toHaveBeenCalledWith('/work/p')
  })

  it('offers no switch where the pane hands no handler', () => {
    renderWithProviders(<Pane />)
    expect(screen.getByTestId('error-card')).toBeInTheDocument()
    expect(screen.queryByTestId('error-card-switch-project')).toBeNull()
  })
})
