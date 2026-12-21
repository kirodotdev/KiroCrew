/**
 * Settings → Chat → Background → Small model: Auto names what it resolves to now, a pick
 * the harness cannot run says what is used instead, a pick saves to the active harness's
 * key, and the folded list names each feature with its model now.
 */
import { describe, it, expect, beforeEach, vi } from 'vitest'
import { render, screen, fireEvent, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider, useQueryClient } from '@tanstack/react-query'
import React from 'react'

vi.mock('../../api/client', () => ({
  api: {
    smallModel: vi.fn(),
    patchConfig: vi.fn(),
  },
}))

vi.mock('../../components/SimpleSelect', () => ({
  default: ({ options, optionLabels, value, onChange, disabled, 'aria-label': ariaLabel }: {
    options: string[]; optionLabels?: string[]; value: string; onChange: (v: string) => void
    disabled?: boolean; 'aria-label'?: string
  }) => (
    <select aria-label={ariaLabel} value={value} disabled={disabled} onChange={e => onChange(e.target.value)}>
      {options.map((o, i) => <option key={o} value={o}>{optionLabels?.[i] ?? o}</option>)}
    </select>
  ),
}))

import { api } from '../../api/client'
import type { SmallModelInfo } from '../../api/client/agents'
import { i18nT } from '../../i18n/t'
import { SmallModelSetting } from './SmallModelSetting'
import { chatPanelConfigOpts } from './useChatPanelModels'
import { useOptimisticConfigPaths } from './useOptimisticConfigPaths'

function Harness() {
  const qc = useQueryClient()
  const overlay = useOptimisticConfigPaths(qc)
  const opts = chatPanelConfigOpts(overlay, () => {}, () => {})
  return <SmallModelSetting modelNames={['auto', 'cheap', 'big']} overlay={overlay} optimisticConfigOpts={opts} disabled={false} />
}

const info = (over: Partial<SmallModelInfo> = {}): SmallModelInfo => ({
  harness: 'kas',
  config_key: 'agent.role_models.small_kas',
  pick: '',
  model: 'auto',
  source: 'default',
  fell_back_from: '',
  features: [
    { purpose: 'wake_judge', harness: 'kas', model: 'auto', source: 'default' },
    { purpose: 'dashboard_card', harness: 'kas', model: 'bg-pin', source: 'agent.role_models.background' },
  ],
  ...over,
})

let qc: QueryClient
const wrap = () => render(<QueryClientProvider client={qc}><Harness /></QueryClientProvider>)

beforeEach(() => {
  vi.clearAllMocks()
  qc = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } })
  vi.mocked(api.patchConfig).mockResolvedValue({ ok: true } as never)
})

describe('SmallModelSetting', () => {
  it('names the model Auto resolves to', async () => {
    vi.mocked(api.smallModel).mockResolvedValue(info({ model: 'cheap' }))
    wrap()
    const select = await screen.findByRole('combobox', { name: i18nT('pages.settings.chatPanel.small_model') })
    await waitFor(() => expect(select).not.toBeDisabled())
    expect(screen.getByRole('option', { name: i18nT('pages.settings.chatPanel.small_model_auto', { model: 'cheap' }) })).toBeTruthy()
  })

  it('explains a failed read and restores the picker after Retry', async () => {
    vi.mocked(api.smallModel).mockRejectedValueOnce(new Error('offline')).mockResolvedValue(info())
    wrap()
    expect(await screen.findByText('offline')).toBeVisible()
    fireEvent.click(screen.getByRole('button', { name: i18nT('pages.settings.chatPanel.retry') }))
    await waitFor(() => expect(screen.getByRole('combobox')).toBeEnabled())
    expect(screen.queryByText('offline')).not.toBeInTheDocument()
    expect(api.smallModel).toHaveBeenCalledTimes(2)
  })

  it('saves a pick to the active harness key', async () => {
    vi.mocked(api.smallModel).mockResolvedValue(info())
    wrap()
    const select = await screen.findByRole('combobox', { name: i18nT('pages.settings.chatPanel.small_model') })
    await waitFor(() => expect(select).not.toBeDisabled())
    fireEvent.change(select, { target: { value: 'cheap' } })
    await waitFor(() => expect(api.patchConfig).toHaveBeenCalledWith('agent.role_models.small_kas', 'cheap'))
  })

  it('says which model runs when the pick is not available', async () => {
    vi.mocked(api.smallModel).mockResolvedValue(info({ pick: 'gone', fell_back_from: 'gone' }))
    wrap()
    expect(await screen.findByTestId('small-model-fallback')).toHaveTextContent(
      i18nT('pages.settings.chatPanel.small_model_fallback', { pick: 'gone', model: 'auto' }),
    )
  })

  it('lists each feature, folded, with the model it runs on now', async () => {
    vi.mocked(api.smallModel).mockResolvedValue(info())
    wrap()
    const list = await screen.findByTestId('small-model-features')
    expect(list.tagName).toBe('DETAILS')
    expect(list).not.toHaveAttribute('open')
    expect(screen.getByTestId('small-model-feature-wake_judge')).toHaveTextContent(
      i18nT('pages.settings.chatPanel.small_model_feature_wake_judge'),
    )
    expect(screen.getByTestId('small-model-feature-dashboard_card')).toHaveTextContent(
      i18nT('pages.settings.chatPanel.small_model_own_setting', { model: 'bg-pin' }),
    )
  })
})
