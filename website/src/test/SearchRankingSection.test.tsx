import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import React from 'react'

const { patchConfigMock, knowledgeApiMock } = vi.hoisted(() => ({
  patchConfigMock: vi.fn(() => Promise.resolve({})),
  knowledgeApiMock: vi.fn(),
}))

vi.mock('../api/client', () => ({
  api: {
    patchConfig: patchConfigMock,
  },
}))

vi.mock('../pages/knowledge/api', () => ({
  knowledgeApi: knowledgeApiMock,
}))

import { SearchRankingSection } from '../pages/knowledge/SearchRankingSection'

function renderSection(props: Partial<React.ComponentProps<typeof SearchRankingSection>> = {}) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return {
    qc,
    ...render(
      <QueryClientProvider client={qc}>
        <SearchRankingSection
          savedKeyword={1}
          savedSemantic={2}
          savedGraph={1}
          configReady={true}
          {...props}
        />
      </QueryClientProvider>,
    ),
  }
}

describe('SearchRankingSection', () => {
  beforeEach(() => {
    vi.resetAllMocks()
    patchConfigMock.mockResolvedValue({})
  })

  it('blocks save and preview when all weights are zero', () => {
    renderSection()
    fireEvent.change(screen.getByTestId('knowledge-weight-keyword'), { target: { value: '0' } })
    fireEvent.change(screen.getByTestId('knowledge-weight-semantic'), { target: { value: '0' } })
    fireEvent.change(screen.getByTestId('knowledge-weight-graph'), { target: { value: '0' } })
    expect(screen.getByTestId('knowledge-weight-zero-error')).toBeInTheDocument()
    expect(screen.getByTestId('knowledge-weights-save')).toBeDisabled()
    fireEvent.change(screen.getByTestId('knowledge-preview-query'), { target: { value: 'ORA-01555' } })
    expect(screen.getByTestId('knowledge-preview-run')).toBeDisabled()
  })

  it('saves higher weights first so all-zero guard never trips mid-update', async () => {
    renderSection({ savedKeyword: 3, savedSemantic: 0, savedGraph: 0 })
    fireEvent.change(screen.getByTestId('knowledge-weight-keyword'), { target: { value: '0' } })
    fireEvent.change(screen.getByTestId('knowledge-weight-semantic'), { target: { value: '2' } })
    fireEvent.click(screen.getByTestId('knowledge-weights-save'))

    await waitFor(() => expect(patchConfigMock).toHaveBeenCalledTimes(2))
    expect(patchConfigMock.mock.calls[0]).toEqual(['knowledge.semantic_weight', 2])
    expect(patchConfigMock.mock.calls[1]).toEqual(['knowledge.keyword_weight', 0])
  })

  it('restores default weights', async () => {
    renderSection({ savedKeyword: 4, savedSemantic: 1, savedGraph: 0.5 })
    fireEvent.click(screen.getByTestId('knowledge-weights-restore'))

    await waitFor(() => expect(patchConfigMock).toHaveBeenCalledTimes(3))
    expect(patchConfigMock).toHaveBeenCalledWith('knowledge.semantic_weight', 2)
    expect(patchConfigMock).toHaveBeenCalledWith('knowledge.keyword_weight', 1)
    expect(patchConfigMock).toHaveBeenCalledWith('knowledge.graph_weight', 1)
  })

  it('runs preview and renders rank delta and per-leg contribution', async () => {
    knowledgeApiMock.mockResolvedValueOnce({
      query: 'ORA-01555',
      vector_available: true,
      baseline: [
        {
          id: 'v0',
          title: 'Semantic Neighbour 0',
          score: 0.032787,
          match_type: 'vector',
          rank: 1,
          next_rank: 2,
          leg_scores: {
            keyword: null,
            graph: null,
            vector: { rank: 1, raw: 1 / 61, weighted: 2 / 61, share: 1.0 },
          },
        },
      ],
      proposed: [
        {
          id: 'kw',
          title: 'Exact Error String',
          score: 0.043716,
          match_type: 'keyword',
          rank: 1,
          baseline_rank: 6,
          rank_delta: 5,
          leg_scores: {
            keyword: { rank: 1, raw: 1 / 61, weighted: 2.67 / 61, share: 1.0 },
            graph: null,
            vector: null,
          },
        },
      ],
    })

    renderSection()
    fireEvent.change(screen.getByTestId('knowledge-weight-keyword'), { target: { value: '4' } })
    fireEvent.change(screen.getByTestId('knowledge-preview-query'), { target: { value: 'ORA-01555' } })
    fireEvent.click(screen.getByTestId('knowledge-preview-run'))

    await waitFor(() => expect(screen.getByText('Exact Error String')).toBeInTheDocument())
    expect(screen.getByText('+5')).toBeInTheDocument()
    expect(screen.getByText('Keyword 100% (#1)')).toBeInTheDocument()
    expect(knowledgeApiMock).toHaveBeenCalledWith(
      '/search/preview',
      expect.objectContaining({ method: 'POST' }),
    )
  })

  it('hides preview results once the query or draft weights change', async () => {
    knowledgeApiMock.mockResolvedValueOnce({
      query: 'ORA-01555',
      vector_available: true,
      baseline: [],
      proposed: [
        {
          id: 'kw',
          title: 'Exact Error String',
          score: 0.043716,
          match_type: 'keyword',
          rank: 1,
          baseline_rank: null,
          rank_delta: null,
        },
      ],
    })
    renderSection()
    fireEvent.change(screen.getByTestId('knowledge-preview-query'), { target: { value: 'ORA-01555' } })
    fireEvent.click(screen.getByTestId('knowledge-preview-run'))
    await waitFor(() => expect(screen.getByText('Exact Error String')).toBeInTheDocument())

    fireEvent.change(screen.getByTestId('knowledge-weight-keyword'), { target: { value: '3' } })
    expect(screen.queryByText('Exact Error String')).not.toBeInTheDocument()
  })

  it('preserves small positive weights without rounding or hiding changes', async () => {
    renderSection({ savedKeyword: 1, savedSemantic: 0.0000005, savedGraph: 1 })
    fireEvent.change(screen.getByTestId('knowledge-weight-semantic'), { target: { value: '0.04' } })
    expect(screen.getByTestId('knowledge-weight-semantic')).toHaveValue(0.04)

    fireEvent.change(screen.getByTestId('knowledge-weight-semantic'), { target: { value: '0' } })
    expect(screen.getByTestId('knowledge-weights-save')).not.toBeDisabled()
    fireEvent.click(screen.getByTestId('knowledge-weights-save'))
    await waitFor(() => expect(patchConfigMock).toHaveBeenCalledWith('knowledge.semantic_weight', 0))
  })

  it('invalidates config and library queries when a multi-field save fails partway', async () => {
    patchConfigMock
      .mockResolvedValueOnce({})
      .mockRejectedValueOnce(new Error('second patch failed'))
    const { qc } = renderSection()
    const spy = vi.spyOn(qc, 'invalidateQueries')

    fireEvent.change(screen.getByTestId('knowledge-weight-keyword'), { target: { value: '3' } })
    fireEvent.change(screen.getByTestId('knowledge-weight-graph'), { target: { value: '2' } })
    fireEvent.click(screen.getByTestId('knowledge-weights-save'))

    await waitFor(() => expect(screen.getByText('second patch failed')).toBeInTheDocument())
    expect(screen.getByTestId('knowledge-weight-keyword')).toHaveValue(3)
    expect(screen.getByTestId('knowledge-weight-graph')).toHaveValue(2)
    expect(spy).toHaveBeenCalledWith({ queryKey: ['kirocrewConfig'] })
    expect(spy).toHaveBeenCalledWith({ queryKey: ['knowledge-items'] })
  })
})
