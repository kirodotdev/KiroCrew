import { describe, it, expect, vi, afterEach, beforeEach, onTestFinished } from 'vitest'
import { useLayoutEffect, useRef, useState } from 'react'
import { render, fireEvent, waitFor, within, act, cleanup } from '@testing-library/react'
import MarkdownRenderer from '../components/MarkdownRenderer'
import { BlockedLinkChip, RedactionCardSlot, RedactionCoach, RedactionProvider, REVEAL_MS, setAllowHold, useRedactionUi } from '../components/RedactionCards'
import { LocalOverlayRoot } from '../components/overlayRoot'
import { api } from '../api/client'
import { queryClient } from '../api/queryClient'
import { expectCardListsHostRecords } from './blockedLinkCardAsserts'

const copied: string[] = []
let copyResult = true
vi.mock('../utils/clipboard', async importOriginal => {
  const actual = await importOriginal<typeof import('../utils/clipboard')>()
  return {
    ...actual,
    copyToClipboard: (text: string) => {
      copied.push(text)
      return Promise.resolve(copyResult)
    },
  }
})

/**
 * The redaction UI (rfc-redaction-explain-and-reveal, prototype variants C+A):
 * a neutral lock tag per removed credential and a Blocked link chip drawn in
 * place of each link the server decided is not rendered live, each opening one
 * details card after its block. The reply's text keeps every address as
 * written: a chip replaces the rendered link, never the text.
 */

/** A link's address as the reply holds it, the one the default record names. */
const addr = (d: string) => `https://${d}/reviews?filter=abc`
const CRED = '[REDACTED: credential]'

const link = (over: Record<string, unknown> = {}) => {
  const domain = (over.domain as string) ?? 'reviews.corp.example'
  return {
    url: addr(domain),
    domain,
    rule: 'exfil_query_length',
    query_chars: 290,
    withheld: null,
    ...over,
  }
}

const cred = (over: Record<string, unknown> = {}) => ({
  ordinal: 0,
  rule: 'aws_secret_access_key',
  label: 'aws_secret_access_key = ',
  source: { type: 'file', path: '~/.aws/credentials', section: 'default' },
  view_command: 'aws configure get aws_secret_access_key --profile default',
  profile_command: null,
  ...over,
})

afterEach(() => {
  copied.length = 0
  copyResult = true
  vi.restoreAllMocks()
  queryClient.removeQueries({ queryKey: ['redaction-allowed-hosts'] })
})

describe('Blocked link chip', () => {
  it('shows the label, the host alone and Inspect in place of the link, never its path or query length', () => {
    const { getByTestId, queryByTestId } = render(<MarkdownRenderer content={`The page: ${addr('reviews.corp.example')}`} blockedLinks={[link()]} slotKey="s1" />)
    const chip = getByTestId('blocked-link-chip')
    expect(chip.textContent).toContain('Blocked link')
    // The host is the only thing the chip can prove about its own link: the
    // one record on the host does not prove it is this chip's.
    expect(getByTestId('blocked-link-target').textContent).toBe('reviews.corp.example')
    expect(queryByTestId('blocked-link-query')).toBeNull()
    expect(chip.textContent).not.toContain('/reviews')
    expect(chip.textContent).not.toContain('290')
    expect(getByTestId('blocked-link-inspect').textContent).toBe('Inspect')
    expect(chip.closest('a')).toBeNull()
    // The link is not rendered live: no anchor carries its address.
    expect(document.querySelector(`a[href="${addr('reviews.corp.example')}"]`)).toBeNull()
  })

  it('draws a markdown link and an image to a blocked address as the chip, and leaves other links live', () => {
    const u = addr('reviews.corp.example')
    const md = `[the report](${u}) and ![shot](${u}) and [docs](https://docs.example/guide)`
    const { getAllByTestId, container } = render(<MarkdownRenderer content={md} blockedLinks={[link()]} slotKey="s1" />)
    expect(getAllByTestId('blocked-link-chip')).toHaveLength(2)
    expect(container.querySelector(`a[href="${u}"]`)).toBeNull()
    expect(container.querySelector(`img[src="${u}"]`)).toBeNull()
    expect(container.querySelector('a[href="https://docs.example/guide"]')).toBeTruthy()
  })



  it('Inspect opens the card after the paragraph with the prototype sections', () => {
    const { getByTestId, container } = render(<MarkdownRenderer content={addr('reviews.corp.example')} blockedLinks={[link()]} slotKey="s1" />)
    fireEvent.click(getByTestId('blocked-link-inspect'))
    const card = getByTestId('blocked-link-card')
    expect(card.textContent).toContain('Blocked links to this host in this reply')
    expect(card.textContent).toContain('Destination: reviews.corp.example')
    expect(card.textContent).toContain('Reason: the query has 290 characters.')
    expect(getByTestId('blocked-link-review').textContent).toContain('Review full URL')
    expect(card.textContent).not.toContain('rule: exfil_query_length')
    fireEvent.click(within(getByTestId('blocked-link-review')).getByRole('button', { name: /Review full URL/ }))
    expect(card.textContent).toContain('rule: exfil_query_length · threshold 200')
    for (const id of ['blocked-link-copy', 'blocked-link-open-once', 'blocked-link-allow']) expect(getByTestId(id)).toBeTruthy()
    expect(card.textContent).toContain('Not suspicious? Report a false positive')
    expect(card.textContent).toContain('About blocked links')
    // The card follows the block holding the chip, not inside it.
    expect(container.querySelector('p')?.contains(card)).toBe(false)
  })

  it('Open once asks first, with Cancel focused, then opens without referrer', async () => {
    const open = vi.spyOn(window, 'open').mockReturnValue(null)
    const { getByTestId, queryByTestId } = render(<MarkdownRenderer content={addr('reviews.corp.example')} blockedLinks={[link()]} slotKey="s1" />)
    fireEvent.click(getByTestId('blocked-link-inspect'))
    fireEvent.click(getByTestId('blocked-link-open-once'))
    const confirm = getByTestId('blocked-link-open-confirm')
    expect(confirm.textContent).toContain('Open reviews.corp.example one time?')
    expect(confirm.textContent).toContain('The shown 290-character query will be sent to this host.')
    expect(document.activeElement?.textContent).toBe('Cancel')
    expect(open).not.toHaveBeenCalled()
    fireEvent.click(getByTestId('blocked-link-open-confirmed'))
    expect(open).toHaveBeenCalledWith('https://reviews.corp.example/reviews?filter=abc', '_blank', 'noopener,noreferrer')
    await waitFor(() => expect(queryByTestId('blocked-link-open-confirm')).toBeNull())
    expect(getByTestId('blocked-link-feedback').textContent).toContain('this link stays blocked here')
  })

  it('Allow for this host confirms, saves for the slot, and offers Undo', async () => {
    const allow = vi.spyOn(api, 'redactionAllowHost').mockResolvedValue({ ok: true, workspace: 'default' })
    const revoke = vi.spyOn(api, 'redactionRevokeHost').mockResolvedValue({ ok: true, removed: true })
    const { getByTestId } = render(<MarkdownRenderer content={addr('reviews.corp.example')} blockedLinks={[link()]} slotKey="s1" />)
    fireEvent.click(getByTestId('blocked-link-inspect'))
    fireEvent.click(getByTestId('blocked-link-allow'))
    expect(getByTestId('blocked-link-allow-confirm').textContent).toContain('this workspace only')
    expect(allow).not.toHaveBeenCalled()
    fireEvent.click(getByTestId('blocked-link-allow-confirmed'))
    await waitFor(() => expect(getByTestId('blocked-link-feedback').textContent).toContain('Allowed reviews.corp.example for this workspace'))
    expect(allow).toHaveBeenCalledWith('s1', 'reviews.corp.example')
    fireEvent.click(getByTestId('blocked-link-undo'))
    await waitFor(() => expect(revoke).toHaveBeenCalledWith('default', 'reviews.corp.example'))
  })

  it('marks the Settings allowed-hosts list stale after Allow and after Undo (#34384)', async () => {
    vi.spyOn(api, 'redactionAllowHost').mockResolvedValue({ ok: true, workspace: 'default' })
    vi.spyOn(api, 'redactionRevokeHost').mockResolvedValue({ ok: true, removed: true })
    queryClient.setQueryData(['redaction-allowed-hosts'], { workspaces: {} })
    const stale = () => queryClient.getQueryState(['redaction-allowed-hosts'])?.isInvalidated
    const { getByTestId } = render(<MarkdownRenderer content={addr('reviews.corp.example')} blockedLinks={[link()]} slotKey="s1" />)
    fireEvent.click(getByTestId('blocked-link-inspect'))
    fireEvent.click(getByTestId('blocked-link-allow'))
    fireEvent.click(getByTestId('blocked-link-allow-confirmed'))
    await waitFor(() => expect(stale()).toBe(true))
    queryClient.setQueryData(['redaction-allowed-hosts'], { workspaces: { default: ['reviews.corp.example'] } })
    expect(stale()).toBe(false)
    fireEvent.click(getByTestId('blocked-link-undo'))
    await waitFor(() => expect(stale()).toBe(true))
  })

  it("reads the bell's briefs again after Allow and after Undo, since they carry the blocked links", async () => {
    vi.spyOn(api, 'redactionAllowHost').mockResolvedValue({ ok: true, workspace: 'default' })
    vi.spyOn(api, 'redactionRevokeHost').mockResolvedValue({ ok: true, removed: true })
    const brief = ['notifications', 'inbox', 'approval:a1']
    onTestFinished(() => queryClient.removeQueries({ queryKey: brief }))
    queryClient.setQueryData(brief, { items: [] })
    const stale = () => queryClient.getQueryState(brief)?.isInvalidated
    const { getByTestId } = render(<MarkdownRenderer content={addr('reviews.corp.example')} blockedLinks={[link()]} slotKey="s1" />)
    fireEvent.click(getByTestId('blocked-link-inspect'))
    fireEvent.click(getByTestId('blocked-link-allow'))
    fireEvent.click(getByTestId('blocked-link-allow-confirmed'))
    await waitFor(() => expect(stale()).toBe(true))
    queryClient.setQueryData(brief, { items: [] })
    fireEvent.click(getByTestId('blocked-link-undo'))
    await waitFor(() => expect(stale()).toBe(true))
  })

  it('offers no Allow for a host the server refuses and says why in its place', () => {
    for (const domain of ['10.0.0.5', '[::1]', 'my_box.corp.example', 'api.localhost']) {
      const ui = render(<MarkdownRenderer content={`[page](${addr(domain)})`} blockedLinks={[link({ domain })]} slotKey="s1" />)
      fireEvent.click(ui.getByTestId('blocked-link-inspect'))
      expect(ui.queryByTestId('blocked-link-allow')).toBeNull()
      expect(ui.getByTestId('blocked-link-allow-unsupported').textContent).toContain('Only a host name like example.com')
      ui.unmount()
    }
    const dns = render(<MarkdownRenderer content={addr('reviews.corp.example')} blockedLinks={[link()]} slotKey="s1" />)
    fireEvent.click(dns.getByTestId('blocked-link-inspect'))
    expect(dns.queryByTestId('blocked-link-allow-unsupported')).toBeNull()
  })

  it('asks the page to reload the slot once a host is allowed, so the link shows again', async () => {
    vi.spyOn(api, 'redactionAllowHost').mockResolvedValue({ ok: true, workspace: 'default' })
    const seen: unknown[] = []
    const onChange = (e: Event) => seen.push((e as CustomEvent).detail)
    window.addEventListener('mc:redaction-hosts-changed', onChange)
    try {
      const { getByTestId } = render(<MarkdownRenderer content={addr('reviews.corp.example')} blockedLinks={[link()]} slotKey="s1" messageTs="2026-01-01T00:00:05Z" />)
      fireEvent.click(getByTestId('blocked-link-inspect'))
      fireEvent.click(getByTestId('blocked-link-allow'))
      fireEvent.click(getByTestId('blocked-link-allow-confirmed'))
      // The reply's own time rides along, so the reload re-serves this row even
      // when it sits above the newest page (#17023).
      await waitFor(() => expect(seen).toEqual([{ slot: 's1', messageTs: '2026-01-01T00:00:05Z' }]))
    } finally {
      window.removeEventListener('mc:redaction-hosts-changed', onChange)
    }
  })

  it('keeps the card open with Undo when the reloaded reply shows the host as a plain link', async () => {
    vi.spyOn(api, 'redactionAllowHost').mockResolvedValue({ ok: true, workspace: 'default' })
    const revoke = vi.spyOn(api, 'redactionRevokeHost').mockResolvedValue({ ok: true } as never)
    const blocked = `See ${addr('reviews.corp.example')} now.`
    // The text is unchanged by Allow: the reload only drops the host's records.
    const restored = blocked
    const { getByTestId, queryByTestId, rerender, container } = render(
      <MarkdownRenderer content={blocked} blockedLinks={[link()]} slotKey="s1" messageTs="2026-09-25T02:50:00Z" />,
    )
    fireEvent.click(getByTestId('blocked-link-inspect'))
    fireEvent.click(getByTestId('blocked-link-allow'))
    fireEvent.click(getByTestId('blocked-link-allow-confirmed'))
    await waitFor(() => expect(getByTestId('blocked-link-undo')).toBeTruthy())
    // The server's reply after the reload: the same text, its record gone.
    rerender(<MarkdownRenderer content={restored} blockedLinks={[]} slotKey="s1" messageTs="2026-09-25T02:50:00Z" />)
    expect(queryByTestId('blocked-link-chip')).toBeNull()
    expect(container.querySelector('a[href="https://reviews.corp.example/reviews?filter=abc"]')).toBeTruthy()
    expect(getByTestId('blocked-link-card')).toBeTruthy()
    fireEvent.click(getByTestId('blocked-link-undo'))
    await waitFor(() => expect(revoke).toHaveBeenCalledWith('default', 'reviews.corp.example'))
  })

  it('reopens the held card when the reloaded reply remounts', async () => {
    vi.spyOn(api, 'redactionAllowHost').mockResolvedValue({ ok: true, workspace: 'default' })
    const blocked = `See ${addr('reviews.corp.example')} now.`
    // The text is unchanged by Allow: the reload only drops the host's records.
    const restored = blocked
    const ts = '2026-09-25T02:52:00Z'
    const first = render(<MarkdownRenderer content={blocked} blockedLinks={[link()]} slotKey="s1" messageTs={ts} />)
    fireEvent.click(first.getByTestId('blocked-link-inspect'))
    fireEvent.click(first.getByTestId('blocked-link-allow'))
    fireEvent.click(first.getByTestId('blocked-link-allow-confirmed'))
    await waitFor(() => expect(first.getByTestId('blocked-link-undo')).toBeTruthy())
    // The reload rebuilds the row: a fresh renderer with the server's reply.
    first.unmount()
    const again = render(<MarkdownRenderer content={restored} blockedLinks={[]} slotKey="s1" messageTs={ts} />)
    expect(again.getByTestId('blocked-link-card')).toBeTruthy()
    expect(again.getByTestId('blocked-link-undo')).toBeTruthy()
    fireEvent.keyDown(document, { key: 'Escape' })
    await waitFor(() => expect(again.queryByTestId('blocked-link-card')).toBeNull())
  })

  it('lets the plain link stand alone once the card of an allowed host closes', async () => {
    vi.spyOn(api, 'redactionAllowHost').mockResolvedValue({ ok: true, workspace: 'default' })
    const blocked = `See ${addr('reviews.corp.example')} now.`
    // The text is unchanged by Allow: the reload only drops the host's records.
    const restored = blocked
    const { getByTestId, queryByTestId, rerender } = render(
      <MarkdownRenderer content={blocked} blockedLinks={[link()]} slotKey="s1" messageTs="2026-09-25T02:51:00Z" />,
    )
    fireEvent.click(getByTestId('blocked-link-inspect'))
    fireEvent.click(getByTestId('blocked-link-allow'))
    fireEvent.click(getByTestId('blocked-link-allow-confirmed'))
    await waitFor(() => expect(getByTestId('blocked-link-undo')).toBeTruthy())
    rerender(<MarkdownRenderer content={restored} blockedLinks={[]} slotKey="s1" messageTs="2026-09-25T02:51:00Z" />)
    fireEvent.keyDown(document, { key: 'Escape' })
    await waitFor(() => expect(queryByTestId('blocked-link-card')).toBeNull())
  })

  it('offers no Allow for a rule the host exemption does not relax', () => {
    const { getByTestId, queryByTestId } = render(<MarkdownRenderer content={addr('reviews.corp.example')} blockedLinks={[link({ rule: 'exfil_percent_encoding' })]} slotKey="s1" />)
    fireEvent.click(getByTestId('blocked-link-inspect'))
    expect(queryByTestId('blocked-link-allow')).toBeNull()
  })

  it('a withheld address has no Open or Copy, only why', () => {
    const { getByTestId, queryByTestId } = render(<MarkdownRenderer content={addr('reviews.corp.example')} blockedLinks={[link({ withheld: 'credential' })]} slotKey="s1" />)
    fireEvent.click(getByTestId('blocked-link-inspect'))
    expect(queryByTestId('blocked-link-open-once')).toBeNull()
    expect(queryByTestId('blocked-link-copy')).toBeNull()
    expect(getByTestId('blocked-link-withheld').textContent).toContain('looks like a secret')
  })

  it('Copy URL copies the kept address exactly', async () => {
    const { getByTestId } = render(<MarkdownRenderer content={addr('reviews.corp.example')} blockedLinks={[link()]} slotKey="s1" />)
    fireEvent.click(getByTestId('blocked-link-inspect'))
    fireEvent.click(getByTestId('blocked-link-copy'))
    await waitFor(() => expect(copied).toEqual(['https://reviews.corp.example/reviews?filter=abc']))
  })

  // #17568: one host blocked in four paragraphs. The card used to be keyed on
  // the host, so one Inspect opened a card under every paragraph, each listing
  // all four addresses with nothing saying which chip was clicked.
  describe('several blocked links on one host in separate blocks', () => {
    const host = 'reviews.corp.example'
    const records = [1, 2, 3, 4].map(n => link({ url: `https://${host}/r${n}?q=${'x'.repeat(250)}` }))
    const content = [1, 2, 3, 4].map(n => `Link ${n}: ${records[n - 1].url}`).join('\n\n')
    /** The text of the block a card opens after: the nearest earlier sibling
     *  on the card's way up to the rendered reply. */
    const blockBefore = (card: HTMLElement): string => {
      for (let el: HTMLElement | null = card; el; el = el.parentElement) {
        if (el.previousElementSibling) return el.previousElementSibling.textContent ?? ''
      }
      return ''
    }
    const targets = (card: HTMLElement) => within(card).queryAllByTestId('blocked-link-entry-target').map(e => e.textContent)
    const marks = (card: HTMLElement) => within(card).getAllByTestId('blocked-link-entry').filter(e => e.getAttribute('aria-current') !== null)

    it('one Inspect opens one card, right after the block holding that chip', () => {
      const { getAllByTestId } = render(<MarkdownRenderer content={content} blockedLinks={records} slotKey="s1" />)
      const chips = getAllByTestId('blocked-link-inspect')
      expect(chips).toHaveLength(4)
      fireEvent.click(chips[2])
      const cards = getAllByTestId('blocked-link-card')
      expect(cards).toHaveLength(1)
      expect(blockBefore(cards[0])).toMatch(/^Link 3: /)
      // Each chip's block has its own card id, so the chips of other blocks
      // report that card closed.
      expect(chips[2].getAttribute('aria-expanded')).toBe('true')
      for (const i of [0, 1, 3]) expect(chips[i].getAttribute('aria-expanded')).toBe('false')
      expect(chips[2].getAttribute('aria-controls')).toBe(cards[0].id)
      for (const i of [0, 1, 3]) expect(chips[i].getAttribute('aria-controls')).not.toBe(cards[0].id)
    })

    it('lists every address of the host in record order, whichever chip was clicked, and presents none as the clicked link', () => {
      // A chip's place among the host's chips is not evidence of which record
      // it stands for, so no click moves an entry to the top.
      for (const i of [0, 1, 2, 3]) {
        const { getAllByTestId, getByTestId, unmount } = render(<MarkdownRenderer content={content} blockedLinks={records} slotKey="s1" />)
        fireEvent.click(getAllByTestId('blocked-link-inspect')[i])
        const card = getByTestId('blocked-link-card')
        expect(targets(card)).toEqual([1, 2, 3, 4].map(n => `${host}/r${n}`))
        expectCardListsHostRecords(card, records, host)
        unmount()
      }
    })

    it('keeps the host title and per-entry Destination line when the card lists several links', () => {
      const { getAllByTestId, getByTestId } = render(<MarkdownRenderer content={content} blockedLinks={records} slotKey="s1" />)
      fireEvent.click(getAllByTestId('blocked-link-inspect')[0])
      const card = getByTestId('blocked-link-card')
      expect(card.textContent).toContain('Blocked links to this host in this reply')
      expect(card.textContent?.match(/Destination: reviews\.corp\.example/g)).toHaveLength(4)
      expect(card.textContent).toContain('Reason: the query has 290 characters.')
    })

    it('two chips of the host in one block share its one card', () => {
      const list = [1, 2, 3, 4].map(n => `- Link ${n}: ${records[n - 1].url}`).join('\n')
      const { getAllByTestId, getByTestId, queryAllByTestId } = render(<MarkdownRenderer content={list} blockedLinks={records} slotKey="s1" />)
      const chips = getAllByTestId('blocked-link-inspect')
      fireEvent.click(chips[0])
      expect(getAllByTestId('blocked-link-card')).toHaveLength(1)
      expect(targets(getByTestId('blocked-link-card'))).toEqual([1, 2, 3, 4].map(n => `${host}/r${n}`))
      expect(marks(getByTestId('blocked-link-card'))).toEqual([])
      // Every chip of the block controls that one card, so each reports it
      // open, and any of them closes it, as on main.
      const card = getByTestId('blocked-link-card')
      for (const c of chips) expect(c.getAttribute('aria-controls')).toBe(card.id)
      expect(chips.map(c => c.getAttribute('aria-expanded'))).toEqual(['true', 'true', 'true', 'true'])
      fireEvent.click(chips[3])
      expect(queryAllByTestId('blocked-link-card')).toEqual([])
    })

    it('lists a one-record host the same way, whatever the number of links standing at it', () => {
      const one = [records[1]]
      const u = one[0].url
      // One link, a repeated address, and an image beside a link: the card
      // lists the one record under its own address and never says it is the
      // link clicked.
      for (const md of [`Only: ${u}`, `A ${u}\n\nB ${u}`, `![shot](${u}) then ${u}`]) {
        const { getAllByTestId, getByTestId, unmount } = render(<MarkdownRenderer content={md} blockedLinks={one} slotKey="s1" />)
        fireEvent.click(getAllByTestId('blocked-link-inspect')[0])
        expectCardListsHostRecords(getByTestId('blocked-link-card'), one, host)
        unmount()
      }
    })

    it('styles every chip alike while their card is open', () => {
      const list = [1, 2, 3, 4].map(n => `- Link ${n}: ${records[n - 1].url}`).join('\n')
      const { getAllByTestId } = render(<MarkdownRenderer content={list} blockedLinks={records} slotKey="s1" />)
      const chips = getAllByTestId('blocked-link-inspect')
      fireEvent.click(chips[2])
      // No visual "pressed" state: a filled chip would read as tied to the
      // card's first entry, which the card does not claim.
      expect(new Set(chips.map(c => c.className)).size).toBe(1)
    })

    it('shows the outcome of Allow under the entry it was pressed from', async () => {
      vi.spyOn(api, 'redactionAllowHost').mockResolvedValue({ ok: true, workspace: 'default' })
      const revoke = vi.spyOn(api, 'redactionRevokeHost').mockResolvedValue({ ok: true } as never)
      const { getAllByTestId, getByTestId } = render(
        <MarkdownRenderer content={content} blockedLinks={records} slotKey="s1" messageTs="2026-10-07T06:00:00Z" />,
      )
      fireEvent.click(getAllByTestId('blocked-link-inspect')[0])
      const entries = () => within(getByTestId('blocked-link-card')).getAllByTestId('blocked-link-entry')
      fireEvent.click(within(entries()[1]).getByTestId('blocked-link-allow'))
      fireEvent.click(within(entries()[1]).getByTestId('blocked-link-allow-confirmed'))
      await waitFor(() => expect(within(entries()[1]).getByTestId('blocked-link-feedback').textContent).toContain(host))
      expect(entries().map(e => within(e).queryByTestId('blocked-link-feedback') !== null)).toEqual([false, true, false, false])
      expect(marks(getByTestId('blocked-link-card'))).toEqual([])
      fireEvent.click(within(entries()[1]).getByTestId('blocked-link-undo'))
      await waitFor(() => expect(revoke).toHaveBeenCalledWith('default', host))
    })

    it('offers Allow for the host until one entry allows it, then titles the card allowed (#18675)', async () => {
      vi.spyOn(api, 'redactionAllowHost').mockResolvedValue({ ok: true, workspace: 'default' })
      vi.spyOn(api, 'redactionRevokeHost').mockResolvedValue({ ok: true } as never)
      const { getAllByTestId, getByTestId } = render(
        <MarkdownRenderer content={content} blockedLinks={records} slotKey="s1" messageTs="2026-10-07T07:00:00Z" />,
      )
      fireEvent.click(getAllByTestId('blocked-link-inspect')[0])
      const card = () => getByTestId('blocked-link-card')
      const entries = () => within(card()).getAllByTestId('blocked-link-entry')
      fireEvent.click(within(entries()[1]).getByTestId('blocked-link-allow'))
      fireEvent.click(within(entries()[1]).getByTestId('blocked-link-allow-confirmed'))
      await waitFor(() => expect(within(card()).queryAllByTestId('blocked-link-allow')).toHaveLength(0))
      expectCardListsHostRecords(card(), records, host, true)
      fireEvent.click(within(entries()[1]).getByTestId('blocked-link-undo'))
      await waitFor(() => expect(within(card()).getAllByTestId('blocked-link-allow')).toHaveLength(4))
      expectCardListsHostRecords(card(), records, host)
    })

    it('never commits a card with no Allow left before the pressed entry shows Undo (#39501)', async () => {
      vi.spyOn(api, 'redactionAllowHost').mockResolvedValue({ ok: true, workspace: 'default' })
      const { getAllByTestId, getByTestId } = render(
        <MarkdownRenderer content={content} blockedLinks={records} slotKey="s1" messageTs="2026-10-07T07:30:00Z" />,
      )
      fireEvent.click(getAllByTestId('blocked-link-inspect')[0])
      const card = () => getByTestId('blocked-link-card')
      const entries = () => within(card()).getAllByTestId('blocked-link-entry')
      // The shared hold is an external store and can render ahead of the
      // entry's own state; every committed DOM must have Allow or Undo.
      let torn = 0
      const mo = new MutationObserver(() => {
        const c = document.querySelector('[data-testid="blocked-link-card"]')
        if (c && !c.querySelector('[data-testid="blocked-link-allow"]') && !c.querySelector('[data-testid="blocked-link-undo"]')) torn++
      })
      mo.observe(document.body, { subtree: true, childList: true, attributes: true })
      fireEvent.click(within(entries()[1]).getByTestId('blocked-link-allow'))
      fireEvent.click(within(entries()[1]).getByTestId('blocked-link-allow-confirmed'))
      await waitFor(() => expect(within(card()).queryAllByTestId('blocked-link-undo')).toHaveLength(1))
      mo.disconnect()
      expect(torn).toBe(0)
    })

    it('keeps Allowed and Undo under the pressed entry across closing and reopening the card of a reply with no message time (#18675)', async () => {
      vi.spyOn(api, 'redactionAllowHost').mockResolvedValue({ ok: true, workspace: 'default' })
      const { getAllByTestId, getByTestId, queryByTestId } = render(<MarkdownRenderer content={content} blockedLinks={records} slotKey="s1" />)
      fireEvent.click(getAllByTestId('blocked-link-inspect')[0])
      const card = () => getByTestId('blocked-link-card')
      const entries = () => within(card()).getAllByTestId('blocked-link-entry')
      fireEvent.click(within(entries()[1]).getByTestId('blocked-link-allow'))
      fireEvent.click(within(entries()[1]).getByTestId('blocked-link-allow-confirmed'))
      await waitFor(() => expect(within(entries()[1]).getByTestId('blocked-link-undo')).toBeTruthy())
      fireEvent.keyDown(document, { key: 'Escape' })
      await waitFor(() => expect(queryByTestId('blocked-link-card')).toBeNull())
      fireEvent.click(getAllByTestId('blocked-link-inspect')[0])
      expect(entries().map(e => within(e).queryByTestId('blocked-link-undo') !== null)).toEqual([false, true, false, false])
      expect(within(card()).queryAllByTestId('blocked-link-allow')).toHaveLength(0)
      expectCardListsHostRecords(card(), records, host, true)
    })

    it('keeps the one card under its block when the reloaded reply shows the host as plain links', async () => {
      vi.spyOn(api, 'redactionAllowHost').mockResolvedValue({ ok: true, workspace: 'default' })
      const ts = '2026-10-07T05:00:00Z'
      const { getAllByTestId, getByTestId, rerender, container } = render(
        <MarkdownRenderer content={content} blockedLinks={records} slotKey="s1" messageTs={ts} />,
      )
      fireEvent.click(getAllByTestId('blocked-link-inspect')[2])
      const entry = within(getByTestId('blocked-link-card')).getAllByTestId('blocked-link-entry')[2]
      expect(within(entry).getByTestId('blocked-link-entry-target').textContent).toBe(`${host}/r3`)
      fireEvent.click(within(entry).getByTestId('blocked-link-allow'))
      fireEvent.click(within(entry).getByTestId('blocked-link-allow-confirmed'))
      await waitFor(() => expect(getByTestId('blocked-link-undo')).toBeTruthy())
      // The reload serves the same text without the host's records.
      rerender(<MarkdownRenderer content={content} blockedLinks={[]} slotKey="s1" messageTs={ts} />)
      const cards = getAllByTestId('blocked-link-card')
      expect(cards).toHaveLength(1)
      expect(blockBefore(cards[0])).toMatch(/^Link 3: /)
      // The reload dropped the records; the card lists the same records, and
      // the pressed entry keeps its outcome with Undo.
      expectCardListsHostRecords(cards[0], records, host, true)
      const withOutcome = getAllByTestId('blocked-link-feedback')
      expect(withOutcome).toHaveLength(1)
      const pressed = withOutcome[0].closest('[data-testid="blocked-link-entry"]') as HTMLElement
      expect(within(pressed).getByTestId('blocked-link-entry-target').textContent).toBe(`${host}/r3`)
      fireEvent.keyDown(document, { key: 'Escape' })
      await waitFor(() => expect(container.querySelector('[data-testid="blocked-link-card"]')).toBeNull())
    })

    it('keeps a one-address card listing that address after Allow and the reload', async () => {
      vi.spyOn(api, 'redactionAllowHost').mockResolvedValue({ ok: true, workspace: 'default' })
      const ts = '2026-10-09T01:00:00Z'
      const { getByTestId, rerender } = render(<MarkdownRenderer content={`Only: ${records[0].url}`} blockedLinks={[records[0]]} slotKey="s1" messageTs={ts} />)
      fireEvent.click(getByTestId('blocked-link-inspect'))
      fireEvent.click(getByTestId('blocked-link-allow'))
      fireEvent.click(getByTestId('blocked-link-allow-confirmed'))
      await waitFor(() => expect(getByTestId('blocked-link-undo')).toBeTruthy())
      rerender(<MarkdownRenderer content={`Only: ${records[0].url}`} blockedLinks={[]} slotKey="s1" messageTs={ts} />)
      expectCardListsHostRecords(getByTestId('blocked-link-card'), [records[0]], host, true)
    })

    it('reopens the held card under its own block, which Allow leaves in place', async () => {
      vi.spyOn(api, 'redactionAllowHost').mockResolvedValue({ ok: true, workspace: 'default' })
      const ts = '2026-10-12T04:00:00Z'
      const { getAllByTestId, getByTestId, rerender } = render(
        <MarkdownRenderer content={content} blockedLinks={records} slotKey="s1" messageTs={ts} />,
      )
      fireEvent.click(getAllByTestId('blocked-link-inspect')[3])
      const opened = getByTestId('blocked-link-card').id
      const entry = within(getByTestId('blocked-link-card')).getAllByTestId('blocked-link-entry')[0]
      fireEvent.click(within(entry).getByTestId('blocked-link-allow'))
      fireEvent.click(within(entry).getByTestId('blocked-link-allow-confirmed'))
      await waitFor(() => expect(getByTestId('blocked-link-undo')).toBeTruthy())
      // The reload serves the same text without the host's records.
      rerender(<MarkdownRenderer content={content} blockedLinks={[]} slotKey="s1" messageTs={ts} />)
      const cards = getAllByTestId('blocked-link-card')
      expect(cards).toHaveLength(1)
      expect(cards[0].id).toBe(opened)
      expect(blockBefore(cards[0])).toMatch(/^Link 4: /)
    })

    it('labels the chip with the host alone when one kept address is recorded twice', () => {
      const same = link({ url: `https://${host}/same?q=${'x'.repeat(250)}` })
      const body = `First ${same.url} and again ${same.url}.`
      const { getAllByTestId, queryAllByTestId } = render(<MarkdownRenderer content={body} blockedLinks={[same, { ...same }]} slotKey="s1" />)
      for (const t of getAllByTestId('blocked-link-target')) expect(t.textContent).toBe(host)
      expect(queryAllByTestId('blocked-link-query')).toEqual([])
    })

    it('labels the chip with the host alone when two records differ', () => {
      const body = `First ${records[0].url} and second ${records[1].url}.`
      const { getAllByTestId, queryAllByTestId } = render(<MarkdownRenderer content={body} blockedLinks={[records[0], records[1]]} slotKey="s1" />)
      for (const t of getAllByTestId('blocked-link-target')) expect(t.textContent).toBe(host)
      expect(queryAllByTestId('blocked-link-query')).toEqual([])
    })

    it('lists records that agree on every field as one entry, as on main', () => {
      const twin = link({ url: `https://${host}/same?q=x`, withheld: 'credential', query_chars: 26 })
      const body = `First ${twin.url} and second ${twin.url}.`
      const { getAllByTestId, getByTestId } = render(<MarkdownRenderer content={body} blockedLinks={[twin, { ...twin }]} slotKey="s1" />)
      for (const t of getAllByTestId('blocked-link-target')) expect(t.textContent).toBe(host)
      fireEvent.click(getAllByTestId('blocked-link-inspect')[1])
      const card = getByTestId('blocked-link-card')
      expect(within(card).getAllByTestId('blocked-link-entry')).toHaveLength(1)
      expect(marks(card)).toEqual([])
    })
  })

  it('a destination written with a character reference or an escape still meets its record', () => {
    // The record holds the address as the reply writes it; the renderer decodes
    // `&amp;`, `&#38;`, `&#x26;` and `\\&` before the link reaches the matcher.
    const query = 'q'.repeat(300)
    for (const amp of ['&amp;', '&#38;', '&#x26;', '\\&']) {
      const written = `https://tracker.example/collect?ctx=${query}${amp}view=1`
      const record = link({ url: written, domain: 'tracker.example' })
      const { container, getAllByTestId, unmount } = render(
        <MarkdownRenderer content={`[the report](${written})`} blockedLinks={[record]} slotKey="s1" />,
      )
      expect(getAllByTestId('blocked-link-chip')).toHaveLength(1)
      expect(container.querySelector('a[href*="tracker.example"]')).toBeNull()
      unmount()
    }
  })

  it('a link no record names renders live', () => {
    const { container, queryByTestId } = render(<MarkdownRenderer content={addr('other.example')} blockedLinks={[link()]} />)
    expect(queryByTestId('blocked-link-chip')).toBeNull()
    expect(container.querySelector(`a[href="${addr('other.example')}"]`)).toBeTruthy()
  })

  it('a link inside inline code or a fence is never a link, so it stays text', () => {
    const u = addr('reviews.corp.example')
    const { container, queryByTestId } = render(<MarkdownRenderer content={`\`${u}\`\n\n\`\`\`\n${u}\n\`\`\``} blockedLinks={[link()]} />)
    expect(queryByTestId('blocked-link-chip')).toBeNull()
    expect(container.querySelector('a')).toBeNull()
    expect(container.textContent).toContain(u)
  })

  it('a record whose url names another host is dropped', () => {
    const { queryByTestId } = render(<MarkdownRenderer content={addr('reviews.corp.example')} blockedLinks={[link({ url: 'https://evil.example/x' })]} />)
    expect(queryByTestId('blocked-link-chip')).toBeNull()
  })
})

describe('credential lock tag', () => {
  const ini = ['```ini', '[default]', CRED, '```'].join('\n')

  it('renders inside a code block as the label plus a blue lock tag, first one asking why', () => {
    const { getAllByTestId, getByTestId } = render(<MarkdownRenderer content={ini} redactions={[cred()]} slotKey="s1" />)
    const block = getByTestId('redacted-code-block')
    expect(block.textContent).toContain('aws_secret_access_key = ')
    const [tag] = getAllByTestId('credential-tag')
    expect(tag.textContent).toBe('credential· why?')
    expect(tag.className).toContain('border-info')
    expect(tag.className).not.toContain('danger')
  })

  it('tags a credential inside a diagram or diff fence too', () => {
    for (const lang of ['mermaid', 'excalidraw', 'diff', 'markdown']) {
      const block = ['```' + lang, `aws_secret_access_key = ${CRED}`, '```'].join('\n')
      const { getAllByTestId, unmount } = render(<MarkdownRenderer content={block} redactions={[cred()]} slotKey="s1" />)
      expect(getAllByTestId('credential-tag')).toHaveLength(1)
      unmount()
    }
  })

  it('opens the credential card with the prototype sections', () => {
    const { getByTestId } = render(<MarkdownRenderer content={ini} redactions={[cred()]} slotKey="s1" />)
    fireEvent.click(getByTestId('credential-tag'))
    const card = getByTestId('credential-card')
    expect(card.textContent).toContain('A credential was removed here')
    expect(card.textContent).toContain('It was removed before saving, and no saved copy of this conversation contains it')
    expect(card.textContent).toContain('Source: ~/.aws/credentials section [default].')
    expect(card.textContent).toContain('View the value in the built-in Terminal')
    expect(card.textContent).toContain('aws configure get aws_secret_access_key --profile default')
    fireEvent.click(within(getByTestId('credential-technical')).getByRole('button'))
    expect(getByTestId('credential-technical').textContent).toContain('rule: aws_secret_access_key')
    fireEvent.click(within(getByTestId('credential-more')).getByRole('button'))
    expect(getByTestId('credential-more').textContent).toContain('Copy path')
    expect(card.textContent).toContain('Not a secret? Report a false positive')
    const report = getByTestId('redaction-report') as HTMLAnchorElement
    const issue = new URL(report.href)
    expect(`${issue.origin}${issue.pathname}`).toBe('https://github.com/kirodotdev/KiroCrew/issues/new')
    expect(issue.searchParams.get('title')).toBe('Redaction false positive: aws_secret_access_key')
    expect(issue.searchParams.get('body')).toContain('**Card:** credential redaction')
    // Only the rule name leaves: no path, no command, no session.
    expect(report.href).not.toContain('credentials')
    expect(report.href).not.toContain('s1')
    expect(report.target).toBe('_blank')
    expect(card.textContent).toContain('About redaction')
  })

  it('Open in Terminal types the command without running it', async () => {
    const seen: string[] = []
    const onPrefill = (e: Event) => {
      const d = (e as CustomEvent).detail
      seen.push(d.command)
      window.dispatchEvent(new CustomEvent('mc:prefill-terminal-result', { detail: { reqId: d.reqId, ok: true } }))
    }
    window.addEventListener('mc:prefill-terminal', onPrefill)
    try {
      const { getByTestId } = render(<MarkdownRenderer content={ini} redactions={[cred()]} slotKey="s1" />)
      fireEvent.click(getByTestId('credential-tag'))
      fireEvent.click(getByTestId('redaction-open-terminal'))
      await waitFor(() => expect(getByTestId('redaction-terminal-added').textContent).toContain('nothing was run'))
      expect(seen).toEqual(['aws configure get aws_secret_access_key --profile default'])
    } finally {
      window.removeEventListener('mc:prefill-terminal', onPrefill)
    }
  })

  it('warns in red to check a command the agent ran before it is prefilled', () => {
    const ran = cred({ source: { type: 'command', command: 'cat .env' }, view_command: 'cat .env' })
    const { getByTestId } = render(<MarkdownRenderer content={ini} redactions={[ran]} slotKey="s1" />)
    fireEvent.click(getByTestId('credential-tag'))
    const warning = getByTestId('redaction-command-warning')
    expect(warning.textContent).toContain('Check it carefully before you press Enter')
    expect(warning.className).toContain('text-danger')
  })

  it('drops a record whose command carries a bidi or invisible character, so nothing is prefilled', () => {
    for (const bad of ['cat ~/.aws/credentials \u202e#', 'cat\u200b .env']) {
      const ran = cred({ source: { type: 'command', command: bad }, view_command: bad })
      const { queryByTestId, unmount } = render(<MarkdownRenderer content={ini} redactions={[ran]} slotKey="s1" />)
      expect(queryByTestId('credential-tag')).toBeNull()
      expect(queryByTestId('redaction-open-terminal')).toBeNull()
      unmount()
    }
  })

  it('shows no agent warning for a fixed command template', () => {
    const { getByTestId, queryByTestId } = render(<MarkdownRenderer content={ini} redactions={[cred()]} slotKey="s1" />)
    fireEvent.click(getByTestId('credential-tag'))
    expect(getByTestId('redaction-open-terminal')).toBeTruthy()
    expect(queryByTestId('redaction-command-warning')).toBeNull()
  })

  it('a session token recommends the profile', () => {
    const token = cred({ rule: 'aws_session_token', label: 'aws_session_token = ', source: { type: 'file', path: '~/.aws/credentials', section: 'dev' }, view_command: 'aws configure get aws_session_token --profile dev', profile_command: 'AWS_PROFILE=dev aws sts get-caller-identity' })
    const { getByTestId } = render(<MarkdownRenderer content={ini} redactions={[token]} slotKey="s1" />)
    expect(getByTestId('credential-tag').textContent).toContain('session token')
    fireEvent.click(getByTestId('credential-tag'))
    const card = getByTestId('credential-card')
    expect(card.textContent).toContain('A session token was removed here')
    expect(card.textContent).toContain('AWS_PROFILE=dev aws sts get-caller-identity')
  })

  it('copying the block turns each tag into its label plus <REDACTED>', async () => {
    const { getByTestId } = render(<MarkdownRenderer content={ini} redactions={[cred()]} slotKey="s1" />)
    fireEvent.click(getByTestId('redacted-code-block').querySelector('button[aria-label]') as HTMLElement)
    await waitFor(() => expect(copied).toEqual(['[default]\naws_secret_access_key = <REDACTED>']))
  })

  it('says so when copying the block fails', async () => {
    copyResult = false
    const { getByTestId } = render(<MarkdownRenderer content={ini} redactions={[cred()]} slotKey="s1" />)
    fireEvent.click(getByTestId('redacted-code-block').querySelector('button[aria-label]') as HTMLElement)
    await waitFor(() => expect(getByTestId('redacted-code-copy-error').textContent).toContain('Copy failed'))
  })

  it('says so when copying the source path fails', async () => {
    copyResult = false
    const { getByTestId, getAllByTestId } = render(<MarkdownRenderer content={ini} redactions={[cred()]} slotKey="s1" />)
    fireEvent.click(getAllByTestId('credential-tag')[0])
    fireEvent.click(within(getByTestId('credential-more')).getByRole('button'))
    fireEvent.click(getByTestId('credential-copy-path'))
    await waitFor(() => expect(getByTestId('credential-copy-path-error').textContent).toContain('Copy failed'))
  })

  it('pairs tags across blocks by ordinal', () => {
    const md = [`first ${CRED}`, '', '```ini', CRED, '```'].join('\n')
    const { getAllByTestId } = render(<MarkdownRenderer content={md} redactions={[cred({ ordinal: 0, label: '' }), cred({ ordinal: 1 })]} slotKey="s1" />)
    expect(getAllByTestId('credential-tag')).toHaveLength(2)
  })

  it('an unrecorded tag stays the plain placeholder', () => {
    const { queryByTestId, container } = render(<MarkdownRenderer content={`x ${CRED}`} redactions={[cred({ ordinal: 5 })]} />)
    expect(queryByTestId('credential-tag')).toBeNull()
    expect(container.textContent).toContain(CRED)
  })

  it('a record with a multi-line command is dropped', () => {
    const { queryByTestId } = render(<MarkdownRenderer content={`x ${CRED}`} redactions={[cred({ label: '', view_command: 'a\nb' })]} />)
    expect(queryByTestId('credential-tag')).toBeNull()
  })
})

describe('reveal focus ownership', () => {
  const animateDescriptor = Object.getOwnPropertyDescriptor(HTMLElement.prototype, 'animate')

  beforeEach(() => {
    // Keep closing cards mounted until animation completion, as in a browser.
    // The tests advance the focus timer without completing these animations.
    Object.defineProperty(HTMLElement.prototype, 'animate', {
      configurable: true,
      value: vi.fn(() => ({ cancel: vi.fn(), onfinish: null })),
    })
  })

  afterEach(() => {
    cleanup()
    vi.useRealTimers()
    if (animateDescriptor) Object.defineProperty(HTMLElement.prototype, 'animate', animateDescriptor)
    else Reflect.deleteProperty(HTMLElement.prototype, 'animate')
  })

  it.each([
    ['blocked link', addr('reviews.corp.example'), 'blocked-link-inspect', 'blocked-link-card'],
    ['credential', CRED, 'credential-tag', 'credential-card'],
  ])('hands focus from the %s opener to its revealed card', (_kind, content, triggerId, cardId) => {
    const ui = render(<MarkdownRenderer content={content} blockedLinks={[link()]} redactions={[cred()]} slotKey="s1" />)
    const trigger = ui.getByTestId(triggerId)
    act(() => { trigger.focus() })
    vi.useFakeTimers()
    fireEvent.click(trigger)
    expect(document.activeElement).toBe(trigger)
    act(() => { vi.advanceTimersByTime(REVEAL_MS) })
    expect(document.activeElement).toBe(ui.getByTestId(cardId))
    fireEvent.keyDown(document, { key: 'Escape' })
    expect(document.activeElement).toBe(trigger)
  })

  it('hands focus to the card when the click left focus on the body', () => {
    const ui = render(<MarkdownRenderer content={addr('reviews.corp.example')} blockedLinks={[link()]} />)
    const trigger = ui.getByTestId('blocked-link-inspect')
    act(() => { (document.activeElement as HTMLElement | null)?.blur() })
    expect(document.activeElement).toBe(document.body)
    vi.useFakeTimers()
    // A mouse click that does not focus the button, as on Safari, iOS and Firefox on macOS.
    fireEvent.click(trigger)
    act(() => { vi.advanceTimersByTime(REVEAL_MS) })
    expect(document.activeElement).toBe(ui.getByTestId('blocked-link-card'))
  })

  it('announces a held card that reopens when its reply remounts without an opener', () => {
    const replyKey = 's1:held-remount'
    setAllowHold(replyKey, 'reviews.corp.example', { workspace: 'w', records: [link()], outcome: 'allowed', cardId: 'rx-link-reviews.corp.example~0.0', entry: 0 })
    try {
      act(() => { (document.activeElement as HTMLElement | null)?.blur() })
      vi.useFakeTimers()
      const ui = render(
        <RedactionProvider credentials={[]} blockedLinks={[link()]} replyKey={replyKey}>
          <BlockedLinkChip domain="reviews.corp.example" block="0.0" />
          <RedactionCardSlot ids="rx-link-reviews.corp.example~0.0" />
        </RedactionProvider>,
      )
      act(() => { vi.advanceTimersByTime(REVEAL_MS) })
      expect(document.activeElement).toBe(ui.getByTestId('blocked-link-card'))
    } finally {
      act(() => { setAllowHold(replyKey, 'reviews.corp.example', null) })
    }
  })

  it('leaves focus on a control reached while the card reveals', () => {
    const ui = render(<><MarkdownRenderer content={addr('reviews.corp.example')} blockedLinks={[link()]} /><input aria-label="Next request" /></>)
    const trigger = ui.getByTestId('blocked-link-inspect')
    act(() => { trigger.focus() })
    vi.useFakeTimers()
    fireEvent.click(trigger)
    const input = ui.getByRole('textbox', { name: 'Next request' })
    act(() => { input.focus() })
    act(() => { vi.advanceTimersByTime(REVEAL_MS) })
    expect(document.activeElement).toBe(input)
  })

  it('uses the actual opener when another control takes focus before passive effects', () => {
    function NextRequest() {
      const { openId } = useRedactionUi()
      const ref = useRef<HTMLInputElement>(null)
      useLayoutEffect(() => { if (openId) ref.current?.focus() }, [openId])
      return <input ref={ref} aria-label="Next request" />
    }
    const ui = render(
      <RedactionProvider credentials={[]} blockedLinks={[link()]}>
        <BlockedLinkChip domain="reviews.corp.example" block="0.0" />
        <RedactionCardSlot ids="rx-link-reviews.corp.example~0.0" />
        <NextRequest />
      </RedactionProvider>,
    )
    const trigger = ui.getByTestId('blocked-link-inspect')
    act(() => { trigger.focus() })
    vi.useFakeTimers()
    fireEvent.click(trigger)
    const input = ui.getByRole('textbox', { name: 'Next request' })
    expect(document.activeElement).toBe(input)
    act(() => { vi.advanceTimersByTime(REVEAL_MS) })
    expect(document.activeElement).toBe(input)
  })

  it('preserves Cancel focus in a confirmation opened before reveal completes', () => {
    const ui = render(<MarkdownRenderer content={addr('reviews.corp.example')} blockedLinks={[link()]} />)
    const trigger = ui.getByTestId('blocked-link-inspect')
    act(() => { trigger.focus() })
    vi.useFakeTimers()
    fireEvent.click(trigger)
    fireEvent.click(ui.getByTestId('blocked-link-open-once'))
    const cancel = within(ui.getByTestId('blocked-link-open-confirm')).getByRole('button', { name: 'Cancel' })
    expect(document.activeElement).toBe(cancel)
    act(() => { vi.advanceTimersByTime(REVEAL_MS) })
    expect(document.activeElement).toBe(cancel)
  })

  it('does not focus a closed card that remains mounted during its exit', () => {
    const ui = render(<MarkdownRenderer content={addr('reviews.corp.example')} blockedLinks={[link()]} />)
    const trigger = ui.getByTestId('blocked-link-inspect')
    act(() => { trigger.focus() })
    vi.useFakeTimers()
    fireEvent.click(trigger)
    const card = ui.getByTestId('blocked-link-card')
    fireEvent.keyDown(document, { key: 'Escape' })
    expect(card.isConnected).toBe(true)
    expect(trigger.getAttribute('aria-expanded')).toBe('false')
    act(() => { vi.advanceTimersByTime(REVEAL_MS) })
    expect(document.activeElement).toBe(trigger)
  })

  it('cancels the old card handoff when another block opens, then focuses the new card', () => {
    const ui = render(<MarkdownRenderer content={`${addr('reviews.corp.example')}\n\n${addr('other.corp.example')}`} blockedLinks={[link(), link({ domain: 'other.corp.example' })]} />)
    const [first, next] = ui.getAllByTestId('blocked-link-inspect')
    act(() => { first.focus() })
    vi.useFakeTimers()
    fireEvent.click(first)
    const oldCard = ui.getByTestId('blocked-link-card')
    act(() => { vi.advanceTimersByTime(REVEAL_MS / 2) })
    act(() => { next.focus() })
    fireEvent.click(next)
    expect(oldCard.isConnected).toBe(true)
    act(() => { vi.advanceTimersByTime(REVEAL_MS / 2) })
    expect(document.activeElement).toBe(next)
    act(() => { vi.advanceTimersByTime(REVEAL_MS / 2) })
    expect(document.activeElement?.id).toMatch(/^rx-link-other\.corp\.example~/)
  })
})

describe('first-run coach', () => {
  beforeEach(() => window.localStorage.clear())

  it('teaches the three facts; Got it closes it for this session only', async () => {
    const { getByTestId, queryByTestId, unmount } = render(<RedactionCoach count={3} slotKey="s1" />)
    const coach = getByTestId('redaction-coach')
    expect(coach.textContent).toContain('3 values were removed before saving this reply')
    expect(coach.textContent).toContain('Removed before saving.')
    expect(coach.textContent).toContain('Owner can reveal.')
    expect(coach.textContent).not.toContain('Nothing can show them')
    expect(coach.textContent).toContain('Keep secrets in Settings → Secrets.')
    expect(coach.textContent).toContain('Check the source.')
    expect(coach.textContent).toContain('Keep secrets at their source.')
    expect(getByTestId('redaction-coach-never').textContent).toBe("Don't show again")
    fireEvent.click(getByTestId('redaction-coach-got-it'))
    await waitFor(() => expect(queryByTestId('redaction-coach')).toBeNull())
    unmount()
    expect(render(<RedactionCoach count={3} slotKey="s1" />).queryByTestId('redaction-coach')).toBeNull()
    // Another session still teaches it once.
    expect(render(<RedactionCoach count={3} slotKey="s2" />).queryByTestId('redaction-coach')).toBeTruthy()
  })

  it("Don't show again closes it in every session", async () => {
    const { getByTestId, queryByTestId, unmount } = render(<RedactionCoach count={3} slotKey="s1" />)
    fireEvent.click(getByTestId('redaction-coach-never'))
    await waitFor(() => expect(queryByTestId('redaction-coach')).toBeNull())
    unmount()
    expect(render(<RedactionCoach count={3} slotKey="s2" />).queryByTestId('redaction-coach')).toBeNull()
  })
})

describe('first reply with removed values', () => {
  beforeEach(() => window.localStorage.clear())

  it('keeps the labelled lock tag and puts the coach right after the block it explains', () => {
    const md = ['```ini', CRED, '```', '', `Then ${addr('reviews.corp.example')}`].join('\n')
    const { getByTestId, getAllByTestId } = render(
      <MarkdownRenderer content={md} redactions={[cred()]} blockedLinks={[link()]} slotKey="s1" redactionCoach />,
    )
    const [tag] = getAllByTestId('credential-tag')
    expect(tag.textContent).toBe('credential· why?')
    const coach = getByTestId('redaction-coach')
    const block = getByTestId('redacted-code-block')
    const chip = getByTestId('blocked-link-chip')
    expect(block.compareDocumentPosition(coach) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    expect(coach.compareDocumentPosition(chip) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    expect(coach.querySelector('ol')?.className).toContain('list-decimal')
  })
})

describe('card behavior across Crew switches', () => {
  // The card is an inline transcript element (not portalled). When the local
  // Crew is hidden behind a remote one, the card stays open and mounted so the
  // allow hold is preserved. Only the Escape key handler stands down.

  it('keeps the card open and does not close on Escape while the local Crew is hidden', () => {
    function Harness() {
      const [hidden, setHidden] = useState(false)
      return (
        <LocalOverlayRoot hidden={hidden}>
          <RedactionProvider credentials={[]} blockedLinks={[link()]}>
            <BlockedLinkChip domain="reviews.corp.example" block="0.0" />
            <RedactionCardSlot ids="rx-link-reviews.corp.example~0.0" />
            <button onClick={() => setHidden(true)} data-testid="switch-crew">switch</button>
          </RedactionProvider>
        </LocalOverlayRoot>
      )
    }
    const { getByTestId, queryByTestId } = render(<Harness />)
    // Open the card.
    fireEvent.click(getByTestId('blocked-link-inspect'))
    expect(queryByTestId('blocked-link-card')).toBeTruthy()
    // Switch to a remote Crew and fire Escape on it.
    fireEvent.click(getByTestId('switch-crew'))
    fireEvent.keyDown(document, { key: 'Escape' })
    // Card must still be open: closing it would clear the allow hold.
    expect(queryByTestId('blocked-link-card')).toBeTruthy()
  })
})
