import { afterEach, describe, expect, it, vi } from 'vitest'
import { render, screen } from '@testing-library/react'

const flags = new Set<string>()
vi.mock('../../hooks/usePreviewFlag', () => ({ usePreviewFlag: (flag: string) => flags.has(flag) }))
const tray = { fails: false }
vi.mock('./DecisionTray', () => ({
  default: () => {
    if (tray.fails) throw new Error('tray render failed')
    return <div data-testid="decision-tray-stub" />
  },
}))

import DecisionTrayMount from './DecisionTrayMount'
import { PREVIEW_DECISION_CARDS } from '../../utils/previewFlags'

describe('DecisionTrayMount', () => {
  afterEach(() => {
    flags.clear()
    tray.fails = false
    vi.restoreAllMocks()
  })

  it('renders nothing while the preview is off', () => {
    const { container } = render(<DecisionTrayMount />)
    expect(container).toBeEmptyDOMElement()
  })

  it('loads the tray once the preview is on', async () => {
    flags.add(PREVIEW_DECISION_CARDS)
    render(<DecisionTrayMount />)
    expect(await screen.findByTestId('decision-tray-stub')).toBeInTheDocument()
  })

  it('says the cards could not be shown when the tray fails to render, and nothing else breaks', async () => {
    flags.add(PREVIEW_DECISION_CARDS)
    tray.fails = true
    vi.spyOn(console, 'error').mockImplementation(() => {})
    render(<><DecisionTrayMount /><p>the page</p></>)
    expect(await screen.findByText('The decision cards could not be shown. Reload the page to try again.')).toBeInTheDocument()
    expect(screen.getByText('the page')).toBeInTheDocument()
  })
})
