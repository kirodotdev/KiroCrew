/**
 * The soft-confirm card's buttons: Allow once approves this call; Always allow is
 * one trigger with three tiers (this exact command, this root command with any
 * arguments, the whole rule), each of which writes Settings first and approves
 * only once that write lands; a failed write approves nothing. Always allow is
 * offered only when the server says this is the owner's own chat, and the two
 * narrower tiers only when the server named them.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { screen, fireEvent, waitFor, cleanup } from '@testing-library/react'

import { renderWithProviders } from '../../test/helpers'

vi.mock('../../api/client', () => ({ api: { setSoftConfirmRow: vi.fn(), addSoftConfirmAllow: vi.fn(), viewerOwnerOk: vi.fn() } }))

import { api } from '../../api/client'
import { SoftConfirmActions, SoftConfirmWarning, SOFT_CONFIRM_SETTINGS_URL } from './SoftConfirmCard'
import { ApprovalActions } from './ApprovalActions'

const setRow = api.setSoftConfirmRow as unknown as ReturnType<typeof vi.fn>
const addAllow = api.addSoftConfirmAllow as unknown as ReturnType<typeof vi.fn>
const ownerOkRead = api.viewerOwnerOk as unknown as ReturnType<typeof vi.fn>
const EXACT = 'aws s3 rb s3://old --force'

function renderActions(always: boolean, tiers = true) {
  const onAllowOnce = vi.fn()
  const onError = vi.fn()
  renderWithProviders(<SoftConfirmActions rule="aws-s3-rm-rb" always={always} exact={tiers ? EXACT : ''} root={tiers ? 'aws s3 rb' : ''} ruleLabel="aws s3 rb, rm" disabled={false} className="" onAllowOnce={onAllowOnce} onError={onError} />)
  return { onAllowOnce, onError }
}

async function pick(tier: 'exact' | 'root' | 'rule') {
  fireEvent.keyDown(screen.getByTestId('soft-confirm-always'), { key: 'Enter' })
  fireEvent.click(await screen.findByTestId(`soft-confirm-always-${tier}`))
}

beforeEach(() => { cleanup(); vi.resetAllMocks() })

describe('SoftConfirmActions', () => {

  it('Allow once approves without touching Settings', () => {
    const { onAllowOnce } = renderActions(true)
    fireEvent.click(screen.getByTestId('soft-confirm-allow-once'))
    expect(onAllowOnce).toHaveBeenCalledOnce()
    expect(setRow).not.toHaveBeenCalled()
  })

  it('the rule tier turns the row off, then approves once', async () => {
    setRow.mockResolvedValue({ rows: [], all_off: false })
    const { onAllowOnce, onError } = renderActions(true)
    await pick('rule')
    await waitFor(() => expect(onAllowOnce).toHaveBeenCalledOnce())
    expect(setRow).toHaveBeenCalledWith('aws-s3-rm-rb', false)
    expect(addAllow).not.toHaveBeenCalled()
    expect(onError).not.toHaveBeenCalled()
  })

  it.each(['exact', 'root'] as const)('the %s tier stores that allow, then approves once', async scope => {
    addAllow.mockResolvedValue({ rows: [], all_off: false, allows: [] })
    const { onAllowOnce } = renderActions(true)
    await pick(scope)
    await waitFor(() => expect(onAllowOnce).toHaveBeenCalledOnce())
    expect(addAllow).toHaveBeenCalledWith({ scope, rule: 'aws-s3-rm-rb', command: scope === 'root' ? 'aws s3 rb' : EXACT })
    expect(setRow).not.toHaveBeenCalled()
  })

  it('names the command each narrower tier allows', async () => {
    renderActions(true)
    fireEvent.keyDown(screen.getByTestId('soft-confirm-always'), { key: 'Enter' })
    expect(await screen.findByTestId('soft-confirm-always-exact')).toHaveTextContent(EXACT)
    expect(screen.getByTestId('soft-confirm-always-root')).toHaveTextContent('aws s3 rb')
    // The menu says how to take a choice back.
    expect(screen.getByTestId('soft-confirm-always-undo')).toHaveTextContent('You can remove an allow at any time in Settings.')
    // Each choice says it runs this call now as well as what it allows from then on.
    for (const tier of ['exact', 'root', 'rule']) {
      expect(screen.getByTestId(`soft-confirm-always-${tier}`)).toHaveTextContent(/^Run now, then always allow /)
    }
    // The whole-rule tier names the commands it would stop asking about.
    expect(screen.getByTestId('soft-confirm-always-rule')).toHaveTextContent('aws s3 rb, rm')
  })

  // jsdom does no layout, so the two metrics the fade reads are stubbed: without
  // them the "more below" branch is unreachable and the cue would go untested.
  it.each([
    [500, 96, true],
    [96, 96, false],
  ])('fades a tier list only while more of it is below (scrollHeight %i, clientHeight %i)', async (scrollHeight, clientHeight, faded) => {
    const proto = HTMLSpanElement.prototype
    const original = {
      scrollHeight: Object.getOwnPropertyDescriptor(proto, 'scrollHeight'),
      clientHeight: Object.getOwnPropertyDescriptor(proto, 'clientHeight'),
    }
    Object.defineProperty(proto, 'scrollHeight', { configurable: true, value: scrollHeight })
    Object.defineProperty(proto, 'clientHeight', { configurable: true, value: clientHeight })
    try {
      renderActions(true)
      fireEvent.keyDown(screen.getByTestId('soft-confirm-always'), { key: 'Enter' })
      const item = await screen.findByTestId('soft-confirm-always-rule')
      const list = item.querySelector('span.font-mono') as HTMLElement
      // jsdom's ResizeObserver never reports, so the hook is made to measure by a scroll.
      fireEvent.scroll(list)
      await waitFor(() => expect(list.hasAttribute('data-more-below')).toBe(faded))
    } finally {
      for (const [key, desc] of Object.entries(original)) {
        if (desc) Object.defineProperty(proto, key, desc)
        else delete (proto as unknown as Record<string, unknown>)[key]
      }
    }
  })

  it.each([
    ['the owner', true, ['exact', 'root', 'rule']],
    ['a teammate', false, ['rule']],
  ])('offers %s only the tiers the route lets them save', async (_who, ownerOk, shown) => {
    ownerOkRead.mockResolvedValue(ownerOk)
    renderActions(true)
    await waitFor(() => expect(ownerOkRead).toHaveBeenCalled())
    fireEvent.keyDown(screen.getByTestId('soft-confirm-always'), { key: 'Enter' })
    await screen.findByTestId('soft-confirm-always-rule')
    await waitFor(() => {
      for (const tier of ['exact', 'root', 'rule']) {
        expect(!!screen.queryByTestId(`soft-confirm-always-${tier}`)).toBe(shown.includes(tier))
      }
    })
  })

  it('offers only the rule tier when the server named no narrower one', async () => {
    renderActions(true, false)
    fireEvent.keyDown(screen.getByTestId('soft-confirm-always'), { key: 'Enter' })
    expect(await screen.findByTestId('soft-confirm-always-rule')).toHaveTextContent('aws s3 rb, rm')
    expect(screen.queryByTestId('soft-confirm-always-exact')).not.toBeInTheDocument()
    expect(screen.queryByTestId('soft-confirm-always-root')).not.toBeInTheDocument()
  })

  it('offers the root tier when the command pins no exact allow', async () => {
    addAllow.mockResolvedValue({ rows: [], all_off: false, allows: [] })
    const onAllowOnce = vi.fn()
    renderWithProviders(<SoftConfirmActions rule="aws-s3-rm-rb" always exact="" root="aws s3 rb" ruleLabel="aws s3 rb, rm" disabled={false} className="" onAllowOnce={onAllowOnce} onError={vi.fn()} />)
    await pick('root')
    await waitFor(() => expect(onAllowOnce).toHaveBeenCalledOnce())
    expect(addAllow).toHaveBeenCalledWith({ scope: 'root', rule: 'aws-s3-rm-rb', command: 'aws s3 rb' })
    expect(screen.queryByTestId('soft-confirm-always-exact')).not.toBeInTheDocument()
  })

  it('a failed write approves nothing', async () => {
    addAllow.mockRejectedValue(new Error('403'))
    const { onAllowOnce, onError } = renderActions(true)
    await pick('exact')
    await waitFor(() => expect(onError).toHaveBeenCalledOnce())
    expect(onAllowOnce).not.toHaveBeenCalled()
  })

  it('offers no Always allow outside the owner chat', () => {
    renderActions(false)
    expect(screen.queryByTestId('soft-confirm-always')).not.toBeInTheDocument()
  })
})

describe('SoftConfirmWarning', () => {
  it('says the command cannot be undone and links to Settings', () => {
    cleanup()
    renderWithProviders(<SoftConfirmWarning why="Deletes the bucket." />)
    expect(screen.getByRole('alert')).toHaveTextContent(/cannot be undone/)
    expect(screen.getByTestId('soft-confirm-why')).toHaveTextContent('Deletes the bucket.')
    expect(screen.getByRole('link')).toHaveAttribute('href', SOFT_CONFIRM_SETTINGS_URL)
  })
})

describe('ApprovalActions on a soft-confirm card', () => {
  const base = {
    approvalId: 'r1', approvalMid: 'm1', approvalSubmitting: false, approvalDenyFamily: '',
    approvalTrustGrantable: false, approvalTrustCommandGrantable: false, approvalTrustAllGrantable: false,
    approvalIsReadOnly: false, approvalAlwaysAllowRef: '', approvalAlwaysAllowRefusal: '',
    approvalFullCommand: 'aws s3 rb s3://b', approvalBaseCommand: 'aws', approvalIsShell: true,
    approvalTrustBaseGrantable: false, approvalTakesReason: false, handleApprovalAction: vi.fn(),
    approvalActionsRef: { current: null }, approvalBrowserTrustClass: undefined,
    approvalSoftConfirm: 'aws-s3-rm-rb', approvalSoftConfirmAlways: true, showApprovalError: vi.fn(),
  }
  type Approval = Parameters<typeof ApprovalActions>[0]['approval']

  it('draws the soft-confirm buttons', () => {
    cleanup()
    renderWithProviders(<ApprovalActions approval={{ ...base, approvalDenyRule: '' } as unknown as Approval} slotId="s" />)
    expect(screen.getByTestId('soft-confirm-always')).toBeInTheDocument()
  })

  it('keeps a deny-rule override card on its own actions', () => {
    cleanup()
    renderWithProviders(<ApprovalActions approval={{ ...base, approvalDenyRule: 'aws-destructive-s3-rb' } as unknown as Approval} slotId="s" />)
    expect(screen.queryByTestId('soft-confirm-always')).not.toBeInTheDocument()
    expect(screen.queryByTestId('soft-confirm-allow-once')).not.toBeInTheDocument()
  })
})
