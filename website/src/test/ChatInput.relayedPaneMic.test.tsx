import { describe, it, expect, vi } from 'vitest'
import { screen } from '@testing-library/react'

/**
 * A relayed pane is an opaque frame that cannot capture audio, so its composer
 * shows no mic (the recording could only fail).
 */
vi.mock('../lib/basePath', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../lib/basePath')>()),
  isRelayedPane: () => true,
}))

import { renderWithProviders } from './helpers'
import ChatInput from '../components/ChatInput'
import { ComposerVoiceSliceOverride } from '../chat-core/composer/Composer'

describe('ChatInput in a relayed pane', () => {
  it('shows no mic', () => {
    renderWithProviders(
      <ComposerVoiceSliceOverride inputProps={{ onVoiceToggle: vi.fn() }}>
        <ChatInput value="" onChange={vi.fn()} onSend={vi.fn()} />
      </ComposerVoiceSliceOverride>,
    )
    expect(screen.getByRole('textbox')).toBeInTheDocument()
    expect(document.querySelector('button[aria-keyshortcuts], button svg.lucide-mic')).toBeNull()
  })
})
