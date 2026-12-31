import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { render, screen } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { KnowledgeToggleIconButton } from './MarkdownPanelHeader'
import { useFileKnowledgeState } from './useMarkdownPanelFileState'

function Badge() {
  return <KnowledgeToggleIconButton state={useFileKnowledgeState('/tmp/notes.md', () => {})} />
}

function mount(viewer: Record<string, unknown>) {
  const answers: Record<string, unknown> = {
    '/api/auth/me': viewer,
    '/api/knowledge/config': { enabled: true, supported_formats: ['.md'] },
  }
  vi.stubGlobal('fetch', vi.fn(async (url: string) => (
    { ok: true, status: 200, json: async () => answers[url] ?? [{ id: 1, source_type: 'local_file' }] }
  )))
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  render(<QueryClientProvider client={client}><Badge /></QueryClientProvider>)
}

describe('the badge of a file that is in the Knowledge Library', () => {
  afterEach(() => { vi.unstubAllGlobals() })

  it('removes the file for the owner', async () => {
    mount({ owner_ok: true })
    expect(await screen.findByRole('button', { name: /Remove from Knowledge Library/ })).toBeEnabled()
  })

  it('only names the state for a teammate: the gateway keeps that delete for the owner', async () => {
    mount({ owner_ok: false, owner_only_actions: ['library.delete'] })
    expect(await screen.findByLabelText('In Knowledge Library')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /Remove from Knowledge Library/ })).toBeNull()
  })
})
