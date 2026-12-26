/**
 * The app detail page's settings only the owner changes (`ownerCeilings`): hidden for an
 * app that declares none, one plain control per declared field, a save that sends exactly
 * the stored shape with the revision it read, no form over a file it cannot show, and the
 * fragment an app's page links to.
 */
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import type { ReactNode } from 'react'
import { MemoryRouter } from 'react-router-dom'
import { beforeEach, describe, expect, it, onTestFinished, vi } from 'vitest'
import type { AppOwnerCeiling, AppOwnerCeilingField } from '../api/client/apps'

const api = vi.hoisted(() => ({
  getAppOwnerCeilings: vi.fn(),
  setAppOwnerCeiling: vi.fn(),
}))
vi.mock('../api/client', () => ({ api }))

import { ApiError } from '../api/apiError'
import { i18nT } from '../i18n/t'
import AppDetailOwnerCeilings, { OWNER_CEILINGS_ANCHOR } from './AppDetailOwnerCeilings'
import { CeilingField, CeilingFormProblem, toForm, toWire } from './appDetailOwnerCeilingFields'

const MODE: AppOwnerCeilingField = {
  key: 'mode',
  label: 'Most it may do',
  type: 'choice',
  required: false,
  choices: [
    { value: 'observe', label: 'Only watch' },
    { value: 'act', label: 'Act on its own' },
  ],
}
const RULES: AppOwnerCeilingField = {
  key: 'rules',
  label: 'Signals it may act on',
  type: 'list',
  required: false,
  maxItems: 5,
  fields: [
    { key: 'source', label: 'Signal source', type: 'text', required: true, maxLength: 64 },
    { key: 'actions', label: 'Allowed actions', type: 'choices', required: false, choices: [{ value: 'ack', label: 'Acknowledge' }, { value: 'resolve', label: 'Resolve' }] },
    { key: 'labels', label: 'Only with these labels', type: 'pairs', required: false, maxItems: 4 },
  ],
}

function ceiling(over: Partial<AppOwnerCeiling> = {}): AppOwnerCeiling {
  return {
    file: 'tunes_policy.json',
    title: 'What Tunes may do',
    fields: [MODE, RULES],
    state: 'ok',
    revision: 'rev-1',
    values: { mode: 'observe', rules: [{ source: 'pager', actions: ['ack'] }] },
    ...over,
  }
}

function wrap(children: ReactNode, path = '/apps/detail/tunes') {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return <MemoryRouter initialEntries={[path]}><QueryClientProvider client={client}>{children}</QueryClientProvider></MemoryRouter>
}

beforeEach(() => {
  // Nothing else clears these mocks, so calls and answers from an earlier test would carry in.
  vi.resetAllMocks()
  api.getAppOwnerCeilings.mockResolvedValue({ ceilings: [ceiling()] })
})

describe('AppDetailOwnerCeilings', () => {
  it('renders nothing and asks nothing for an app that declares no ceiling', () => {
    const { container } = render(wrap(<AppDetailOwnerCeilings appName="tunes" declared={undefined} />))
    expect(container.textContent).toBe('')
    expect(api.getAppOwnerCeilings).not.toHaveBeenCalled()
  })

  it('shows the declared fields with the stored values and saves the stored shape', async () => {
    api.setAppOwnerCeiling.mockImplementation(async (_n: string, _f: string, values: Record<string, unknown>) =>
      ceiling({ revision: 'rev-2', values }))
    render(wrap(<AppDetailOwnerCeilings appName="tunes" declared={[{}]} />))
    const card = await screen.findByTestId('app-owner-ceiling')
    expect(within(card).getByText('What Tunes may do')).toBeInTheDocument()
    expect(within(card).getByRole('radio', { name: 'Only watch' })).toBeChecked()
    expect(within(card).getByRole('checkbox', { name: 'Acknowledge' })).toBeChecked()
    const save = within(card).getByRole('button', { name: i18nT('pages.appDetailPage.owner_ceilings_save') })
    expect(save).toBeDisabled()

    fireEvent.click(within(card).getByRole('radio', { name: 'Act on its own' }))
    fireEvent.click(within(card).getByRole('checkbox', { name: 'Acknowledge' }))
    fireEvent.click(save)

    await waitFor(() => expect(api.setAppOwnerCeiling).toHaveBeenCalledTimes(1))
    // The unticked list is left out, never sent as [] (an app may read [] differently).
    expect(api.setAppOwnerCeiling).toHaveBeenCalledWith('tunes', 'tunes_policy.json', { mode: 'act', rules: [{ source: 'pager' }] }, 'rev-1')
    expect(await within(card).findByRole('status')).toHaveTextContent(i18nT('pages.appDetailPage.owner_ceilings_saved'))
  })

  it('shows why and offers no form over a file it cannot show', async () => {
    api.getAppOwnerCeilings.mockResolvedValue({ ceilings: [ceiling({
      state: 'outside_shape', values: undefined, error: 'file.mode holds an empty value',
      errorField: 'mode', path: '/home/me/.kiro/crew/tunes_policy.json',
    })] })
    render(wrap(<AppDetailOwnerCeilings appName="tunes" declared={[{}]} />))
    const card = await screen.findByTestId('app-owner-ceiling')
    // It names the field by its label and the file by its path, to be fixed by hand, and
    // the hand-off asks why rather than promising a fix the agent cannot make.
    expect(within(card).getByText(i18nT('pages.appDetailPage.owner_ceilings_state_outside_shape', {
      file: 'tunes_policy.json', path: '/home/me/.kiro/crew/tunes_policy.json', field: 'Most it may do',
    }))).toBeInTheDocument()
    expect(within(card).getByText(i18nT('pages.appDetailPage.owner_ceilings_ask_why'))).toBeInTheDocument()
    expect(within(card).queryByRole('radio')).toBeNull()
    expect(within(card).queryByRole('button', { name: i18nT('pages.appDetailPage.owner_ceilings_save') })).toBeNull()
  })

  it('says the file changed elsewhere and reads it again when the save is refused as stale', async () => {
    api.setAppOwnerCeiling.mockRejectedValue(
      new ApiError(409, 'the file changed', JSON.stringify({ code: 'owner_ceiling_changed', error: 'the file changed' })),
    )
    render(wrap(<AppDetailOwnerCeilings appName="tunes" declared={[{}]} />))
    const card = await screen.findByTestId('app-owner-ceiling')
    fireEvent.click(within(card).getByRole('radio', { name: 'Act on its own' }))
    api.getAppOwnerCeilings.mockResolvedValue({ ceilings: [ceiling({ revision: 'rev-9', values: { mode: 'act' } })] })
    fireEvent.click(within(card).getByRole('button', { name: i18nT('pages.appDetailPage.owner_ceilings_save') }))
    expect(await within(card).findByText(i18nT('pages.appDetailPage.owner_ceilings_changed'))).toBeInTheDocument()
    await waitFor(() => expect(api.getAppOwnerCeilings).toHaveBeenCalledTimes(2))
    await waitFor(() => expect(within(card).queryAllByTestId('owner-ceiling-row')).toHaveLength(0))
  })

  it('turns Save off while two entries share a name, says why, and sends nothing', async () => {
    api.getAppOwnerCeilings.mockResolvedValue({ ceilings: [ceiling({ values: { rules: [{ source: 'pager', labels: { env: 'prod' } }] } })] })
    render(wrap(<AppDetailOwnerCeilings appName="tunes" declared={[{}]} />))
    const card = await screen.findByTestId('app-owner-ceiling')
    const names = within(card).getAllByRole('textbox', { name: i18nT('pages.appDetailPage.owner_ceilings_pair_name') })
    expect(names).toHaveLength(1)
    fireEvent.click(within(card).getAllByRole('button', { name: i18nT('pages.appDetailPage.owner_ceilings_add') })[0])
    const [, second] = within(card).getAllByRole('textbox', { name: i18nT('pages.appDetailPage.owner_ceilings_pair_name') })
    fireEvent.change(second, { target: { value: 'env' } })
    const save = within(card).getByRole('button', { name: i18nT('pages.appDetailPage.owner_ceilings_save') })
    expect(save).toBeDisabled()
    fireEvent.click(save)
    const hint = await within(card).findByTestId('owner-ceiling-hint')
    expect(hint).toHaveTextContent(i18nT('pages.appDetailPage.owner_ceilings_save_failed', {
      error: i18nT('pages.appDetailPage.owner_ceilings_pair_duplicate', { label: 'Only with these labels', name: 'env' }),
    }))
    // A hint about the form, not a failed request: no error notice.
    expect(within(card).queryByRole('alert')).toBeNull()
    expect(api.setAppOwnerCeiling).not.toHaveBeenCalled()
    // A name and its value is an entry: "row" already names a whole item of a list field
    // (Add row, Remove row), so the hint must not use it for one entry of that row.
    expect(i18nT('pages.appDetailPage.owner_ceilings_pair_duplicate', { label: 'L', name: 'n' })).not.toMatch(/\brows?\b/i)
    expect(i18nT('pages.appDetailPage.owner_ceilings_pair_unnamed', { label: 'L' })).not.toMatch(/\brows?\b/i)
  })

  it('keeps the Save row pinned over the card styles that would stop it sticking', async () => {
    // The shared card clips with `overflow: hidden` and sets every child `relative`, both
    // declared after the utilities, so plain `sticky` would lose and Save would scroll away
    // under a long list. The important forms are what win that cascade.
    render(wrap(<AppDetailOwnerCeilings appName="tunes" declared={[{}]} />))
    const card = await screen.findByTestId('app-owner-ceiling')
    expect(card.className.split(/\s+/)).toContain('!overflow-clip')
    expect(within(card).getByTestId('owner-ceiling-save-row').className.split(/\s+/)).toContain('!sticky')
  })

  it('renders a field a newer declaration adds, with no draft for it yet', async () => {
    const before = ceiling({ fields: [MODE], values: { mode: 'observe' } })
    api.getAppOwnerCeilings.mockResolvedValue({ ceilings: [before] })
    const labels: AppOwnerCeilingField = { key: 'labels', label: 'Labels', type: 'pairs', required: false, maxItems: 4 }
    api.setAppOwnerCeiling.mockResolvedValue(ceiling({ fields: [MODE, labels], revision: 'rev-2', values: { mode: 'act' } }))
    render(wrap(<AppDetailOwnerCeilings appName="tunes" declared={[{}]} />))
    const card = await screen.findByTestId('app-owner-ceiling')
    fireEvent.click(within(card).getByRole('radio', { name: 'Act on its own' }))
    fireEvent.click(within(card).getByRole('button', { name: i18nT('pages.appDetailPage.owner_ceilings_save') }))
    expect(await within(card).findByText('Labels')).toBeInTheDocument()
    expect(within(card).getByRole('radio', { name: 'Act on its own' })).toBeChecked()
  })

  it('renders nothing for a session the owner gate refuses', async () => {
    api.getAppOwnerCeilings.mockRejectedValue(Object.assign(new Error('owner authorization required'), {
      status: 403,
      body: JSON.stringify({ code: 'owner_only', error: 'owner authorization required' }),
    }))
    const { container } = render(wrap(<AppDetailOwnerCeilings appName="tunes" declared={[{}]} />))
    await waitFor(() => expect(api.getAppOwnerCeilings).toHaveBeenCalledTimes(1))
    await waitFor(() => expect(container.textContent).toBe(''))
  })

  it('scrolls to the ceilings when an app page links to its fragment', async () => {
    // happy-dom may not define it, so it is set here and put back when the test ends.
    const original = Element.prototype.scrollIntoView
    const scroll = vi.fn()
    Element.prototype.scrollIntoView = scroll
    onTestFinished(() => { Element.prototype.scrollIntoView = original })
    render(wrap(<AppDetailOwnerCeilings appName="tunes" declared={[{}]} />, `/apps/detail/tunes#${OWNER_CEILINGS_ANCHOR}`))
    const block = await screen.findByTestId('app-owner-ceilings')
    expect(block).toHaveAttribute('id', OWNER_CEILINGS_ANCHOR)
    await waitFor(() => expect(scroll).toHaveBeenCalledTimes(1))
  })
})

describe('owner ceiling form values', () => {
  it('reads and writes each type in the stored shape, empty left out and a list as rows', () => {
    const labels: AppOwnerCeilingField = { key: 'labels', label: 'Labels', type: 'pairs', required: false, maxItems: 4 }
    expect(toForm(labels, { env: 'prod' })).toEqual([['env', 'prod']])
    // Sent as entered; the gateway is the one place that trims, so an untouched value
    // (here a leading U+FEFF, which the gateway keeps) goes back byte for byte.
    expect(toWire(labels, [['', ''], ['env', '\uFEFFprod']])).toEqual({ env: '\uFEFFprod' })
    expect(toWire(RULES.fields![0], ' pager ')).toBe(' pager ')
    expect(toWire(labels, [['', '']])).toBeUndefined()
    expect(toWire(MODE, '')).toBeUndefined()
    expect(toWire(RULES, [])).toEqual([])
    expect(toWire(RULES, toForm(RULES, [{ source: 'pager', actions: [], labels: {} }]))).toEqual([{ source: 'pager' }])
    expect(() => toWire(labels, [['env', 'a'], [' env', 'b']])).toThrow(CeilingFormProblem)
    expect(() => toWire(labels, [['', 'orphan']])).toThrow(CeilingFormProblem)
    // Names are judged as the gateway trims them, so a space never hides a repeat.
    expect(() => toWire(labels, [['  ', 'orphan']])).toThrow(CeilingFormProblem)
    expect(toWire(labels, [['  ', '  ']])).toBeUndefined()
    // A value of another field's shape reads as the empty value, never as a crash.
    expect(toWire(labels, undefined)).toBeUndefined()
    expect(toWire(RULES, 'not rows')).toEqual([])
  })

  it('renders a control whose value has another shape as empty', () => {
    const labels: AppOwnerCeilingField = { key: 'labels', label: 'Labels', type: 'pairs', required: false, maxItems: 4 }
    render(<CeilingField field={labels} value={undefined} id="x" disabled={false} onChange={() => {}} />)
    expect(screen.getByText('Labels')).toBeInTheDocument()
    expect(screen.queryAllByRole('textbox')).toHaveLength(0)
  })
})
