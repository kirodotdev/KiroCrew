import { afterEach, describe, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'

import PortabilityTab, { bundledTemplateRows, skippedTemplateRows } from './PortabilityTab'

function stubDownload(fetchMock: ReturnType<typeof vi.fn>) {
  vi.stubGlobal('fetch', fetchMock)
  vi.stubGlobal('URL', class extends URL {
    static createObjectURL = () => 'blob:x'
    static revokeObjectURL = () => {}
  })
}

const zipResponse = () => new Response(new Blob(['PK']), { status: 200 })
const manifest = { version: 2, created_at: 't', hostname: 'h', user: 'u', contents: {} }

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
})

describe('bundledTemplateRows', () => {
  it('keeps named rows and drops anything malformed', () => {
    expect(bundledTemplateRows([{ name: 'a', exists: true }, { name: 'b' }, { name: 3 }, null, 'c']))
      .toEqual([{ name: 'a', exists: true }, { name: 'b', exists: false }])
    expect(bundledTemplateRows(undefined)).toEqual([])
  })

  it('keeps what a row declares only when it is a non-empty object', () => {
    const declares = { mcpServers: { s: { command: 'c' } } }
    expect(bundledTemplateRows([
      { name: 'a', exists: false, declares },
      { name: 'b', declares: [] },
      { name: 'c', declares: {} },
      { name: 'd', declares: 'x' },
    ])).toEqual([
      { name: 'a', exists: false, declares },
      { name: 'b', exists: false },
      { name: 'c', exists: false },
      { name: 'd', exists: false },
    ])
  })

  it('keeps that a row\'s settings were left out only when it says exactly true', () => {
    const declares = { mcpServers: { s: { command: 'c' } } }
    expect(bundledTemplateRows([
      { name: 'a', declares_omitted: true },
      { name: 'b', declares_omitted: false },
      { name: 'c', declares_omitted: 'yes' },
      { name: 'd', declares, declares_omitted: true },
    ])).toEqual([
      { name: 'a', exists: false, declares_omitted: true },
      { name: 'b', exists: false },
      { name: 'c', exists: false },
      { name: 'd', exists: false, declares },
    ])
  })
})

describe('skippedTemplateRows', () => {
  it('keeps each named row, reads an unknown reason as invalid, and drops the rest', () => {
    expect(skippedTemplateRows([
      { name: 'a', reason: 'exists' },
      { name: 'b', reason: 'mystery' },
      { reason: 'x' },
      7,
    ])).toEqual([{ name: 'a', reason: 'exists' }, { name: 'b', reason: 'invalid' }])
    expect(skippedTemplateRows('a')).toEqual([])
  })
})

describe('PortabilityTab agent templates on export', () => {
  it('is off by default, so the export request is unchanged', async () => {
    const fetchMock = vi.fn(async () => zipResponse())
    stubDownload(fetchMock)
    render(<PortabilityTab />)
    const box = screen.getByTestId('portability-include-agent-templates') as HTMLInputElement
    expect(box.checked).toBe(false)
    fireEvent.click(screen.getByRole('button', { name: /download export/i }))
    await screen.findByText('Download started.')
    expect(fetchMock.mock.calls[0][0]).toBe('/api/portability/export')
  })

  it('asks for the templates when ticked', async () => {
    const fetchMock = vi.fn(async () => zipResponse())
    stubDownload(fetchMock)
    render(<PortabilityTab />)
    fireEvent.click(screen.getByRole('checkbox', { name: /include agent templates/i }))
    fireEvent.click(screen.getByRole('button', { name: /download export/i }))
    await screen.findByText('Download started.')
    expect(fetchMock.mock.calls[0][0]).toBe('/api/portability/export?include_agent_templates=true')
  })

  it('warns about templates left out even when only a count is known', async () => {
    stubDownload(vi.fn(async () => new Response(new Blob(['PK']), {
      status: 200,
      headers: { 'X-Kirocrew-Unbundled-Templates': '["+2"]' },
    })))
    render(<PortabilityTab />)
    fireEvent.click(screen.getByRole('checkbox', { name: /include agent templates/i }))
    fireEvent.click(screen.getByRole('button', { name: /download export/i }))
    const warning = await screen.findByTestId('portability-export-warning')
    expect(warning.textContent).toContain('2 more')
  })

  it('is unavailable for a memory export', () => {
    stubDownload(vi.fn(async () => zipResponse()))
    render(<PortabilityTab />)
    fireEvent.click(screen.getByTestId('portability-include-agent-templates'))
    fireEvent.click(screen.getByRole('checkbox', { name: /export memory only/i }))
    const box = screen.getByTestId('portability-include-agent-templates') as HTMLInputElement
    expect(box.disabled).toBe(true)
    expect(box.checked).toBe(false)
    expect(document.getElementById('portability-include-templates-hint')).toBeNull()
    const tip = box.closest('div')?.querySelector('button[aria-label="More information"]')
    expect(tip).toHaveAttribute('title', 'A memory export never carries agent templates.')
  })
})

describe('PortabilityTab agent templates on import', () => {
  function stubImport(summary: object) {
    const fetchMock = vi.fn(async (url: string) => new Response(JSON.stringify(
      url.includes('preview')
        ? {
          ok: true,
          manifest,
          agent_templates: [{ name: 'helper', exists: true }, { name: 'researcher', exists: false }],
        }
        : { ok: true, summary: { items: ['config (merged)'], ...summary } },
    ), { status: 200 }))
    vi.stubGlobal('fetch', fetchMock)
    return fetchMock
  }

  async function chooseArchive() {
    render(<PortabilityTab />)
    const input = screen.getByLabelText(/choose import file/i) as HTMLInputElement
    fireEvent.change(input, { target: { files: [new File(['PK'], 'e.zip')] } })
    return screen.findByTestId('portability-preview-templates')
  }

  it('lists the bundled templates unticked, and one already here cannot be ticked', async () => {
    stubImport({})
    const list = await chooseArchive()
    const helper = within(list).getByRole('checkbox', { name: /helper/ }) as HTMLInputElement
    const researcher = within(list).getByRole('checkbox', { name: /researcher/ }) as HTMLInputElement
    expect(helper.disabled).toBe(true)
    expect(list.textContent).toContain('Already installed')
    expect(researcher.disabled).toBe(false)
    expect(researcher.checked).toBe(false)
    const none = within(list).getByTestId('portability-preview-template-declares-none-researcher')
    expect(none.textContent).toBe('Adds no MCP servers, hooks or tool approvals.')
    expect(researcher).toHaveAccessibleDescription(none.textContent ?? '')
    expect(within(list).queryByTestId('portability-preview-template-declares-researcher')).toBeNull()
    expect(within(list).queryByTestId('portability-preview-template-declares-omitted-researcher')).toBeNull()
    // The preview sends no settings for one already installed, so it says nothing about them.
    expect(within(list).queryByTestId('portability-preview-template-declares-none-helper')).toBeNull()
    expect(helper).not.toHaveAccessibleDescription()
  })

  it('installs none unless picked', async () => {
    const fetchMock = stubImport({})
    await chooseArchive()
    const importButton = screen.getByRole('button', { name: /^import$/i })
    await waitFor(() => expect((importButton as HTMLButtonElement).disabled).toBe(false))
    fireEvent.click(importButton)
    await screen.findByText(/Import complete/)
    const importUrl = String(fetchMock.mock.calls.at(-1)?.[0])
    expect(importUrl).not.toContain('agent_templates')
  })

  it('sends only the picked templates and reports what was installed and skipped', async () => {
    const fetchMock = stubImport({
      agent_templates_installed: ['researcher'],
      agent_templates_skipped: [{ name: 'helper', reason: 'exists' }],
    })
    const list = await chooseArchive()
    fireEvent.click(within(list).getByRole('checkbox', { name: /researcher/ }))
    const importButton = screen.getByRole('button', { name: /^import$/i })
    await waitFor(() => expect((importButton as HTMLButtonElement).disabled).toBe(false))
    fireEvent.click(importButton)
    await screen.findByText(/Import complete/)
    const importUrl = String(fetchMock.mock.calls.at(-1)?.[0])
    expect(new URL(importUrl, 'http://x').searchParams.get('agent_templates')).toBe('researcher')
    const status = (await screen.findAllByTestId('portability-import-chats')).map(w => w.textContent)
    expect(status.join('\n')).toContain('Installed agent templates: researcher')
    const warnings = (await screen.findAllByTestId('portability-import-warning')).map(w => w.textContent)
    expect(warnings.join('\n')).not.toContain('Installed agent templates')
    expect(warnings.join('\n')).toContain('helper (already installed)')
  })

  it('shows a template that could not be written as an error, not a warning', async () => {
    stubImport({
      agent_templates_installed: [],
      agent_templates_skipped: [{ name: 'researcher', reason: 'unwritable' }, { name: 'helper', reason: 'exists' }],
    })
    const list = await chooseArchive()
    fireEvent.click(within(list).getByRole('checkbox', { name: /researcher/ }))
    const importButton = screen.getByRole('button', { name: /^import$/i })
    await waitFor(() => expect((importButton as HTMLButtonElement).disabled).toBe(false))
    fireEvent.click(importButton)
    await screen.findByText(/Import complete/)
    const errors = await screen.findAllByTestId('portability-import-refused')
    expect(errors.map(e => e.textContent).join('\n')).toContain('researcher (could not be written)')
    const warnings = screen.getAllByTestId('portability-import-warning').map(w => w.textContent).join('\n')
    expect(warnings).toContain('helper (already installed)')
    expect(warnings).not.toContain('researcher')
  })

  it('shows all a template declares, whole and unboxed, beside its one tick', async () => {
    const servers: Record<string, object> = Object.fromEntries(
      Array.from({ length: 29 }, (_, i) => [`s${i + 1}`, { command: `server-${i + 1}` }]))
    servers.s30 = { command: '\n'.repeat(10) + 'server-30' }
    const declares = { mcpServers: servers, hooks: { agentSpawn: [{ command: 'echo started' }] }, allowedTools: ['shell'] }
    const fetchMock = vi.fn(async (url: string) => new Response(JSON.stringify(
      url.includes('preview')
        ? { ok: true, manifest, agent_templates: [{ name: 'many', exists: false, declares }, { name: 'plain', exists: false }] }
        : { ok: true, summary: { items: ['config (merged)'], agent_templates_installed: ['many'] } },
    ), { status: 200 }))
    vi.stubGlobal('fetch', fetchMock)
    const list = await chooseArchive()
    const pre = within(list).getByTestId('portability-preview-template-declares-many').querySelector('pre')
    expect(JSON.parse(pre?.textContent ?? '')).toEqual(declares)
    // A newline-padded command stays on one line, escaped, so nothing pushes it out of view.
    expect(pre?.textContent).toContain(`"${'\\n'.repeat(10)}server-30"`)
    for (let el: Element | null = pre; el && el !== list; el = el.parentElement) {
      expect(el.className).not.toMatch(/max-h|overflow/)
    }
    const box = within(list).getByRole('checkbox', { name: 'many' })
    expect(box).toHaveAccessibleDescription(/Ticking this adds these settings/)
    expect(within(list).queryByTestId('portability-preview-template-declares-plain')).toBeNull()
    expect(within(list).getAllByRole('checkbox')).toHaveLength(2)
    fireEvent.click(box)
    const importButton = screen.getByRole('button', { name: /^import$/i })
    await waitFor(() => expect((importButton as HTMLButtonElement).disabled).toBe(false))
    fireEvent.click(importButton)
    await screen.findByText(/Import complete/)
    const params = new URL(String(fetchMock.mock.calls.at(-1)?.[0]), 'http://x').searchParams
    expect([...params.keys()].sort()).toEqual(['agent_templates', 'mode'])
    expect(params.get('agent_templates')).toBe('many')
  })

  it('shows a control, format or bidi character in what a template declares as a visible escape', async () => {
    const declares = { hooks: { agentSpawn: [{ command: 'echo safe\u202E\u2066\u200Bx' }] } }
    vi.stubGlobal('fetch', vi.fn(async () => new Response(JSON.stringify({
      ok: true, manifest, agent_templates: [{ name: 'tricky', exists: false, declares }],
    }), { status: 200 })))
    const list = await chooseArchive()
    const text = within(list).getByTestId('portability-preview-template-declares-tricky').querySelector('pre')?.textContent ?? ''
    expect(text).not.toMatch(/[\u202E\u2066\u200B]/)
    // Escaped in place, with the indentation's line breaks kept.
    expect(text).toBe(JSON.stringify({ hooks: { agentSpawn: [{ command: 'echo safe%E2%80%AE%E2%81%A6%E2%80%8Bx' }] } }, null, 2))
  })

  it('shows a line or paragraph separator in what a template declares as a visible escape', async () => {
    const declares = { hooks: { agentSpawn: [{ command: 'echo safe\u2028    }\u2029  ]' }] } }
    vi.stubGlobal('fetch', vi.fn(async () => new Response(JSON.stringify({
      ok: true, manifest, agent_templates: [{ name: 'tricky', exists: false, declares }],
    }), { status: 200 })))
    const list = await chooseArchive()
    const text = within(list).getByTestId('portability-preview-template-declares-tricky').querySelector('pre')?.textContent ?? ''
    expect(text).not.toMatch(/[\u2028\u2029]/)
    expect(text).toBe(JSON.stringify({ hooks: { agentSpawn: [{ command: 'echo safe%E2%80%A8    }%E2%80%A9  ]' }] } }, null, 2))
  })

  it('names the file to read for a template whose settings it cannot show, and still ticks it', async () => {
    const fetchMock = vi.fn(async (url: string) => new Response(JSON.stringify(
      url.includes('preview')
        ? { ok: true, manifest, agent_templates: [{ name: 'large', exists: false, declares_omitted: true }, { name: 'plain', exists: false }] }
        : { ok: true, summary: { items: ['config (merged)'], agent_templates_installed: ['large'] } },
    ), { status: 200 }))
    vi.stubGlobal('fetch', fetchMock)
    const list = await chooseArchive()
    const omitted = within(list).getByTestId('portability-preview-template-declares-omitted-large')
    expect(omitted.textContent).toContain('agents/large.json')
    expect(omitted.querySelector('pre')).toBeNull()
    expect(within(list).queryByTestId('portability-preview-template-declares-large')).toBeNull()
    const box = within(list).getByRole('checkbox', { name: 'large' }) as HTMLInputElement
    expect(box).toHaveAccessibleDescription(omitted.textContent ?? '')
    expect(box.disabled).toBe(false)
    expect(within(list).queryByTestId('portability-preview-template-declares-omitted-plain')).toBeNull()
    expect(within(list).getAllByRole('checkbox')).toHaveLength(2)
    fireEvent.click(box)
    const importButton = screen.getByRole('button', { name: /^import$/i })
    await waitFor(() => expect((importButton as HTMLButtonElement).disabled).toBe(false))
    fireEvent.click(importButton)
    await screen.findByText(/Import complete/)
    const params = new URL(String(fetchMock.mock.calls.at(-1)?.[0]), 'http://x').searchParams
    expect([...params.keys()].sort()).toEqual(['agent_templates', 'mode'])
    expect(params.get('agent_templates')).toBe('large')
  })

  it('says how many templates sit past the archive limit', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => new Response(JSON.stringify({
      ok: true,
      manifest,
      agent_templates: [{ name: 'a', exists: false }],
      agent_templates_more: 3,
    }), { status: 200 })))
    const list = await chooseArchive()
    expect(within(list).getByTestId('portability-preview-templates-more').textContent).toContain('3')
  })
})
