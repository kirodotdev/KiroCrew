import { describe, it, expect, afterEach } from 'vitest'
import { act, fireEvent, screen, waitFor } from '@testing-library/react'
import type { PostureControl } from '../../api/client'
import { i18next } from '../../i18n/all'
import { renderWithProviders } from '../../test/helpers'
import { PostureDisclosureRow } from './PostureDisclosure'

/* The row's name, accessible name and count badge are built in the user's
 * language. The server sends `label` and `unit` in English, so the wording comes
 * from the catalog by the control's stable `key`, with the server's text kept
 * only as the fallback for a key this build does not know yet. */

function control(over: Partial<PostureControl> = {}): PostureControl {
  return {
    key: 'denied_commands',
    label: 'Denied commands',
    unit: 'built-in rules',
    summary: '',
    source: '',
    count: 2,
    items: [{ label: 'rm -rf /', detail: '' }, { label: 'curl | bash', detail: '' }],
    unavailable: false,
    ...over,
  }
}

function header() {
  return screen.getByRole('button', { expanded: false })
}

afterEach(async () => {
  await act(async () => { await i18next.changeLanguage('en') })
})

describe('PostureDisclosureRow — language of the row', () => {
  it('names the row, its control and its count in the UI language, not English', async () => {
    await act(async () => { await i18next.changeLanguage('ja') })
    renderWithProviders(<PostureDisclosureRow control={control()} icon={null} />)

    expect(header()).toHaveAttribute('aria-label', '拒否されるコマンド の詳細を表示 — 2 件の組み込みルール')
    expect(screen.getByText('拒否されるコマンド')).toBeInTheDocument()
    expect(screen.getByText('2 件の組み込みルール')).toBeInTheDocument()
    expect(screen.queryByText(/built-in rules|Denied commands/)).not.toBeInTheDocument()
  })

  it('translates the unavailable wording too', async () => {
    await act(async () => { await i18next.changeLanguage('de') })
    renderWithProviders(<PostureDisclosureRow control={control()} icon={null} countOverride={null} />)

    expect(header()).toHaveAttribute(
      'aria-label',
      'Details anzeigen: Verbotene Befehle — derzeit nicht verfügbar',
    )
  })

  it('uses the singular for one item in English', () => {
    renderWithProviders(<PostureDisclosureRow control={control()} icon={null} countOverride={1} />)

    expect(header()).toHaveAttribute('aria-label', 'Show Denied commands details — 1 built-in rule')
    expect(screen.getByText('1 built-in rule')).toBeInTheDocument()
  })

  it('falls back to the server label and unit for a control this build has no wording for', () => {
    renderWithProviders(
      <PostureDisclosureRow control={control({ key: 'brand_new', label: 'Brand new', unit: 'widgets' })} icon={null} />,
    )

    expect(header()).toHaveAttribute('aria-label', 'Show Brand new details — 2 widgets')
    expect(screen.getByText('Brand new')).toBeInTheDocument()
    expect(screen.getByText('2 widgets')).toBeInTheDocument()
  })
})

describe('PostureDisclosureRow — a security log that is not recording', () => {
  const audit = { key: 'audit_surfaces', label: 'SEL audit logging', unit: 'session-key surfaces' }

  it('warns on the closed row and gives the reason, with no ok count', () => {
    renderWithProviders(
      <PostureDisclosureRow control={control({ ...audit, recording_problem: 'The key is too short.' })} icon={null} />,
    )

    expect(header()).toHaveAttribute('aria-label', 'Show SEL audit logging details — Not recording')
    expect(screen.getByText('Not recording')).toHaveClass('text-warn-text')
    expect(screen.getByText('The key is too short.')).toBeInTheDocument()
    expect(screen.queryByText(/2 session-key surfaces/)).not.toBeInTheDocument()
  })

  it('keeps the items but not the summary when the row is opened', async () => {
    const summary = 'the chain is verifiable'
    renderWithProviders(
      <PostureDisclosureRow control={control({ ...audit, summary, recording_problem: 'The key is too short.' })} icon={null} />,
    )
    fireEvent.click(header())

    expect(await screen.findByText('rm -rf /')).toBeInTheDocument()
    expect(screen.queryByText(summary)).not.toBeInTheDocument()
  })

  it('shows what is missing from the log beside its count, and not the summary', async () => {
    const summary = 'the chain is verifiable'
    renderWithProviders(
      <PostureDisclosureRow control={control({ ...audit, summary, history_notice: 'An entry is not there now.' })} icon={null} />,
    )
    expect(screen.getByText('An entry is not there now.')).toBeInTheDocument()
    expect(screen.getByText('2 session-key surfaces')).not.toHaveClass('text-ok-text')
    expect(screen.queryByText('Not recording')).not.toBeInTheDocument()
    fireEvent.click(header())
    expect(await screen.findByText('rm -rf /')).toBeInTheDocument()
    expect(screen.queryByText(summary)).not.toBeInTheDocument()
  })

  it('shows both when the log drops events and its end is missing', () => {
    renderWithProviders(
      <PostureDisclosureRow control={control({ ...audit, recording_problem: 'The disk is full.', history_notice: 'An entry is not there now.' })} icon={null} />,
    )
    expect(screen.getByText('The disk is full.')).toBeInTheDocument()
    expect(screen.getByText('An entry is not there now.')).toBeInTheDocument()
  })

  it.each([undefined, ''])('keeps the ok count when the problem is %j', problem => {
    renderWithProviders(<PostureDisclosureRow control={control({ ...audit, recording_problem: problem })} icon={null} />)

    expect(screen.getByText('2 session-key surfaces')).toHaveClass('text-ok-text')
    expect(screen.queryByText('Not recording')).not.toBeInTheDocument()
  })
})

describe('PostureDisclosureRow — link to the setting', () => {
  it.each([
    ['denied_commands', 'Open Denied Commands', '/settings/security/rules?highlight=security.denied-commands'],
    ['redaction_paths', 'Open Redaction', '/settings/security/redaction?highlight=security.redact-credentials'],
  ])('opens the section that changes %s', (key, name, href) => {
    renderWithProviders(<PostureDisclosureRow control={control({ key })} icon={null} />)
    fireEvent.click(header())
    expect(screen.getByRole('link', { name })).toHaveAttribute('href', href)
  })

  it('offers no link on a control nobody can change', () => {
    renderWithProviders(<PostureDisclosureRow control={control({ key: 'sensitive_paths' })} icon={null} />)
    fireEvent.click(header())
    expect(screen.queryByRole('link')).not.toBeInTheDocument()
  })
})

describe('PostureDisclosureRow — show more', () => {
  it('moves keyboard focus to the first revealed row when Show more leaves', async () => {
    const items = Array.from({ length: 30 }, (_, i) => ({ label: `rule-${i}`, detail: '' }))
    renderWithProviders(<PostureDisclosureRow control={control({ count: 30, items })} icon={null} />)
    fireEvent.click(header())
    const more = await screen.findByRole('button', { name: /5 more/ })
    more.focus()
    fireEvent.click(more)
    expect(screen.queryByRole('button', { name: /5 more/ })).toBeNull()
    const revealed = screen.getByText('rule-25').parentElement
    await waitFor(() => expect(document.activeElement).toBe(revealed))
  })
})
