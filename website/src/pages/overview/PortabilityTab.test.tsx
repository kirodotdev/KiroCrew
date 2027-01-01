import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'

import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { api } from '../../api/client'
import PortabilityTab, { IMPORT_RESULT_KEY, agentsFolderHeader, chatImportLines, importedItemCount, keptSettingsFiles, refusalText, settingsFileLabel, refusedItems, unbundledTemplates } from './PortabilityTab'
import { __resetUiPrefsSyncForTests, resumeUiPrefsSync } from '../../lib/uiPrefs'
import { i18nT } from '../../i18n/t'
import { confirmAction } from '../../test/confirmAction'
import { waitForMenuFocusRestore } from '../../test/focusRestore'

// Spied, not replaced: the tab must hand the sync back exactly when it does not
// reload, and the real pause/adopt behaviour still runs underneath.
vi.mock('../../lib/uiPrefs', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../lib/uiPrefs')>()
  return { ...actual, resumeUiPrefsSync: vi.fn(actual.resumeUiPrefsSync) }
})

describe('refusalText', () => {
  const fallback = 'Import failed.'

  it('prefers the localized fallback over a coded 5xx boilerplate message', () => {
    // What these handlers actually answer with: opaque English produced in
    // Python, which says no more than the catalog string already says.
    expect(refusalText(500, { error: 'Import failed', code: 'import_failed' }, fallback))
      .toBe(fallback)
    expect(refusalText(500, { error: 'Preview failed', code: 'preview_failed' }, fallback))
      .toBe(fallback)
  })

  it('keeps the validator detail a coded 4xx carries', () => {
    // `import_archive_invalid` reports the archive validator's own finding.
    // That prose is the whole value of the message, so it must survive.
    expect(refusalText(
      400,
      { error: 'manifest.json is missing', code: 'import_archive_invalid' },
      fallback,
    )).toBe('manifest.json is missing')
  })

  it('keeps the prose of an uncoded refusal at any status', () => {
    // No machine-readable identity means the refusal may not be from these
    // handlers at all — a proxy, an edge, a gateway — and there the message can
    // be the only detail there is.
    expect(refusalText(500, { error: 'Bad gateway' }, fallback)).toBe('Bad gateway')
    expect(refusalText(400, { error: 'nope' }, fallback)).toBe('nope')
  })

  it('falls back when the body carries no message at all', () => {
    expect(refusalText(500, {}, fallback)).toBe(fallback)
    expect(refusalText(400, { error: '' }, fallback)).toBe(fallback)
  })
})

describe('unbundledTemplates', () => {
  it('reads the header list and drops anything that is not a name', () => {
    expect(unbundledTemplates('["a", 3, "b"]')).toEqual({ names: ['a', 'b'], more: 0 })
    expect(unbundledTemplates('["a", "+12"]')).toEqual({ names: ['a'], more: 12 })
    expect(unbundledTemplates(null)).toEqual({ names: [], more: 0 })
    expect(unbundledTemplates('{not json')).toEqual({ names: [], more: 0 })
    expect(unbundledTemplates('{"a": 1}')).toEqual({ names: [], more: 0 })
  })
})

describe('agentsFolderHeader', () => {
  it('reads the folder the header names, and nothing from a malformed one', () => {
    expect(agentsFolderHeader('"/srv/kiro-home/agents"')).toBe('/srv/kiro-home/agents')
    expect(agentsFolderHeader('"~/r\\u00e9sum\\u00e9/agents"')).toBe('~/résumé/agents')
    expect(agentsFolderHeader(null)).toBe('')
    expect(agentsFolderHeader('{not json')).toBe('')
    expect(agentsFolderHeader('["/srv"]')).toBe('')
  })
})

describe('settingsFileLabel', () => {
  it('names each kept file by what it holds, and keeps an unknown name as-is', () => {
    expect(['config.json', 'config.local.json', 'ui-prefs.json', 'notification_settings.json', 'other.json'].map(settingsFileLabel))
      .toEqual(['agent and gateway settings', 'local settings overrides', 'display preferences', 'notification settings', 'other.json'])
  })
})

describe('keptSettingsFiles', () => {
  it('keeps distinct file names only, at most the five settings documents', () => {
    expect(keptSettingsFiles(['config.json', 3, '', 'config.json', 'ui-prefs.json'])).toEqual(['config.json', 'ui-prefs.json'])
    expect(keptSettingsFiles(['a', 'b', 'c', 'd', 'e', 'f'])).toEqual(['a', 'b', 'c', 'd', 'e'])
    expect(keptSettingsFiles(undefined)).toEqual([])
    expect(keptSettingsFiles({ a: 1 })).toEqual([])
  })
})

describe('refusedItems', () => {
  it('names distinct labels and counts the overflow', () => {
    expect(refusedItems(['config', 'config', 7, 'crons'])).toEqual({ names: ['config', 'crons'], more: 0 })
    const eight = Array.from({ length: 8 }, (_, i) => `item${i}`)
    expect(refusedItems(eight)).toEqual({ names: eight.slice(0, 6), more: 2 })
    expect(refusedItems(null)).toEqual({ names: [], more: 0 })
  })
})

describe('importedItemCount', () => {
  it('does not count an item the import refused', () => {
    expect(importedItemCount(['config (restored)', 'ui-prefs (skipped: not JSON)', 'notifications (SKIPPED: x)', 'crons (merged)'])).toBe(2)
    expect(importedItemCount(undefined)).toBe(0)
  })

  const REPORT_LINES = [
    'bot Ana (not whole: binding)',
    'bot Ana (notice: starting_abilities_only)',
    'bot dashboards (not carried: the archive was made before Bot stores)',
    'bots (3 more not listed)',
    'bots (failed: OSError)',
  ]

  it('does not count the per-Bot report lines the summary lists in report_items', () => {
    expect(importedItemCount(['config (restored)', ...REPORT_LINES], REPORT_LINES)).toBe(1)
  })

  it('leaves out only exact report_items entries, never an item by its wording', () => {
    // An applied item that shares an opener with a report line still counts.
    expect(importedItemCount(['sessions/x (failed: e)', 'config (restored)'], REPORT_LINES)).toBe(2)
    expect(importedItemCount(['sessions/x (failed: e)'])).toBe(1)
  })

  it('counts every item the openers do not exclude when an older backend sends no report_items', () => {
    expect(importedItemCount(['config (restored)', ...REPORT_LINES])).toBe(1 + REPORT_LINES.length)
    expect(importedItemCount(['config (restored)', 'crons (skipped: x)'], 'not a list')).toBe(1)
  })

  // Every non-applied shape portability.py emits, verbatim. Each used to be
  // counted as imported while the panel listed the same file as left untouched.
  it.each([
    'config (kept this install\'s; import with Replace to restore the archive\'s)',
    'ui-prefs (kept this install\'s; import with Replace to restore the archive\'s)',
    'config.local (not installed: a Merge never installs the overlay, which would outrank this install\'s config.json; import with Replace to restore the archive\'s)',
    'ui-prefs (nothing to restore)',
    'ui-prefs (nothing to restore; 3 unstorable entries dropped)',
    'hooks (skipped, already exists)',
    'skills (skipped: held back, not installed: helper, loose.sh)',
    'crons (skipped: unreadable or invalid cron store)',
    'memory_stores/work (kept the existing store; the archive\'s copy was not merged into it)',
  ])('does not count an item the import left alone: %s', (item) => {
    expect(importedItemCount([item])).toBe(0)
    expect(importedItemCount(['config (restored)', item])).toBe(1)
  })

  it('counts every applied shape, including one whose note mentions a skip inside', () => {
    expect(importedItemCount([
      'full replace',
      'memory (copied)',
      'crons (merged)',
      'ui-prefs (restored; 1 unstorable entry dropped)',
      'notification-settings (restored)',
      'skills (merged, auto/ skipped)',
    ])).toBe(6)
  })
})

describe('PortabilityTab for a teammate', () => {
  afterEach(() => { cleanup(); vi.unstubAllGlobals(); vi.restoreAllMocks() })

  it('turns the export and the import off, and still previews an archive', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => new Response(JSON.stringify(
      { ok: true, manifest: { version: 1, created_at: 't', hostname: 'archive-host', user: 'u', contents: {} } },
    ), { status: 200 })))
    vi.spyOn(api, 'viewerOwnerOk').mockResolvedValue(false)
    render(<QueryClientProvider client={new QueryClient()}><PortabilityTab held /></QueryClientProvider>)
    expect(await screen.findByTestId('owner-only-notice')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /download export/i })).toBeDisabled()
    fireEvent.change(screen.getByLabelText(/choose import file/i), { target: { files: [new File(['PK'], 'e.zip')] } })
    await screen.findByText(/archive-host/)
    expect(screen.getByRole('button', { name: /^import$/i })).toBeDisabled()
  })
})

describe('PortabilityTab template warnings', () => {
  afterEach(() => vi.unstubAllGlobals())

  it('names the templates an export leaves out, and still downloads', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => new Response(new Blob(['PK']), {
      status: 200,
      headers: {
        'X-Kirocrew-Unbundled-Templates': '["reviewer", "writer", "+3"]',
        'X-Kirocrew-Agents-Folder': '"/srv/kiro-home/agents"',
      },
    })))
    vi.stubGlobal('URL', class extends URL {
      static createObjectURL = () => 'blob:x'
      static revokeObjectURL = () => {}
    })
    render(<PortabilityTab />)
    fireEvent.click(screen.getByRole('button', { name: /download export/i }))
    const warning = await screen.findByTestId('portability-export-warning')
    expect(warning.textContent).toContain('reviewer, writer, and 3 more')
    expect(warning.textContent).not.toContain('+3')
    // Exported without the box, so the box comes first and copying by hand second.
    expect(warning.textContent).toContain('To bring them, turn on “Include agent templates” and export again')
    // The folder the server reads, which KIRO_HOME can move from ~/.kiro/agents.
    expect(warning.textContent).toContain('or copy them from /srv/kiro-home/agents to the agents folder on the other machine.')
    expect(warning.textContent).not.toContain('~/.kiro/agents')
    expect(screen.getByText('Download started.')).toBeTruthy()
  })

  it('names only what a ticked export could not carry, and says to copy it by hand', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => new Response(new Blob(['PK']), {
      status: 200,
      headers: {
        'X-Kirocrew-Unbundled-Templates': '["reviewer"]',
        'X-Kirocrew-Agents-Folder': '"/srv/kiro-home/agents"',
      },
    })))
    vi.stubGlobal('URL', class extends URL {
      static createObjectURL = () => 'blob:x'
      static revokeObjectURL = () => {}
    })
    render(<PortabilityTab />)
    fireEvent.click(screen.getByRole('checkbox', { name: /include agent templates/i }))
    fireEvent.click(screen.getByRole('button', { name: /download export/i }))
    const warning = await screen.findByTestId('portability-export-warning')
    expect(warning.textContent).toBe(
      "This export doesn't include the agent templates your crews use: reviewer. Copy them from /srv/kiro-home/agents to the agents folder on the other machine.",
    )
  })

  it('names the installed apps an export leaves out, beside the template line', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => new Response(new Blob(['PK']), {
      status: 200,
      headers: {
        'X-Kirocrew-Unbundled-Templates': '["reviewer"]',
        'X-Kirocrew-Unbundled-Apps': '["Minimal App", "Notes", "+2"]',
      },
    })))
    vi.stubGlobal('URL', class extends URL {
      static createObjectURL = () => 'blob:x'
      static revokeObjectURL = () => {}
    })
    render(<PortabilityTab />)
    fireEvent.click(screen.getByRole('button', { name: /download export/i }))
    const apps = await screen.findByTestId('portability-export-apps-warning')
    expect(apps.textContent).toBe(
      "This export doesn't include these apps or their data: Minimal App, Notes, and 2 more. On the other machine, install them again or turn them back on; their data stays on this one.",
    )
    expect(screen.getByTestId('portability-export-warning').textContent).toContain('reviewer')
  })

  it('does not revoke the export blob URL synchronously after the click (issue #13047)', async () => {
    // Electron turns the <a download> click into an async DownloadItem in the
    // main process; revoking the blob URL synchronously after click() tears the
    // source down before that item resolves, so no file is written. The export
    // must go through downloadBlob(), which defers the revoke (setTimeout) so
    // the revoke has NOT run by the time "Download started." is shown. Asserted
    // with real timers (no fake-clock leak): the deferred revoke is a tick away,
    // so it cannot have fired synchronously.
    vi.stubGlobal('fetch', vi.fn(async () => new Response(new Blob(['PK']), { status: 200 })))
    const revoke = vi.fn()
    vi.stubGlobal('URL', class extends URL {
      static createObjectURL = () => 'blob:x'
      static revokeObjectURL = revoke
    })
    render(<PortabilityTab />)
    fireEvent.click(screen.getByRole('button', { name: /download export/i }))
    await screen.findByText('Download started.')
    // The revoke is deferred, not run inline after click(): this is the fix.
    expect(revoke).not.toHaveBeenCalled()
  })

  it('names each imported crew whose template is missing, beside the success line', async () => {
    vi.stubGlobal('fetch', vi.fn(async (url: string) => new Response(JSON.stringify(
      url.includes('preview')
        ? { ok: true, manifest: { version: 1, created_at: 't', hostname: 'h', user: 'u', contents: {} } }
        : {
          ok: true,
          summary: { items: ['config (restored)'], missing_agent_templates: [{ crew: 'triage', kiro_agent: 'local-only' }] },
          agents_folder: '/srv/kiro-home/agents',
        },
    ), { status: 200 })))
    render(<PortabilityTab />)
    const input = screen.getByLabelText(/choose import file/i) as HTMLInputElement
    fireEvent.change(input, { target: { files: [new File(['PK'], 'e.zip')] } })
    const importButton = screen.getByRole('button', { name: /^import$/i })
    await waitFor(() => expect((importButton as HTMLButtonElement).disabled).toBe(false))
    fireEvent.click(importButton)
    const warning = await screen.findByTestId('portability-import-warning')
    expect(warning.textContent).toContain('triage \u2192 local-only')
    expect(warning.textContent).toContain('Copy the missing templates into /srv/kiro-home/agents before you use these crews.')
    expect(warning.textContent).not.toContain('~/.kiro/agents')
    expect(screen.getByText(/Import complete/)).toBeTruthy()
  })

  it('names the apps from the other machine this one has not set up, as a warning line', async () => {
    vi.stubGlobal('fetch', vi.fn(async (url: string) => new Response(JSON.stringify(
      url.includes('preview')
        ? { ok: true, manifest: { version: 1, created_at: 't', hostname: 'h', user: 'u', contents: {} } }
        : { ok: true, summary: { items: ['config (merged)'], missing_apps: ['Minimal App', 'Notes'], missing_apps_more: 2 } },
    ), { status: 200 })))
    render(<PortabilityTab />)
    const input = screen.getByLabelText(/choose import file/i) as HTMLInputElement
    fireEvent.change(input, { target: { files: [new File(['PK'], 'e.zip')] } })
    const importButton = screen.getByRole('button', { name: /^import$/i })
    await waitFor(() => expect((importButton as HTMLButtonElement).disabled).toBe(false))
    fireEvent.click(importButton)
    const warning = await screen.findByTestId('portability-import-warning')
    expect(warning.textContent).toBe(
      "These apps from the other machine aren't set up here: Minimal App, Notes, and 2 more. Install them again or turn them on; the archive doesn't include any app data.",
    )
    expect(screen.getByText(/Import complete/)).toBeTruthy()
  })

  it('counts the apps past the archive list on their own line, after the missing-apps one', async () => {
    vi.stubGlobal('fetch', vi.fn(async (url: string) => new Response(JSON.stringify(
      url.includes('preview')
        ? { ok: true, manifest: { version: 1, created_at: 't', hostname: 'h', user: 'u', contents: {} } }
        : { ok: true, summary: { items: ['config (merged)'], missing_apps: ['Notes'], missing_apps_unlisted: 1234 } },
    ), { status: 200 })))
    render(<PortabilityTab />)
    const input = screen.getByLabelText(/choose import file/i) as HTMLInputElement
    fireEvent.change(input, { target: { files: [new File(['PK'], 'e.zip')] } })
    const importButton = screen.getByRole('button', { name: /^import$/i })
    await waitFor(() => expect((importButton as HTMLButtonElement).disabled).toBe(false))
    fireEvent.click(importButton)
    await screen.findByText(/Import complete/)
    const lines = screen.getAllByTestId('portability-import-warning').map(w => w.textContent)
    expect(lines).toEqual([
      "These apps from the other machine aren't set up here: Notes. Install them again or turn them on; the archive doesn't include any app data.",
      "Apps on the other machine that the archive doesn't list: 1,234. They were not checked here.",
    ])
  })

  it('counts the saved project folders this computer does not have, as a warning line', async () => {
    vi.stubGlobal('fetch', vi.fn(async (url: string) => new Response(JSON.stringify(
      url.includes('preview')
        ? { ok: true, manifest: { version: 1, created_at: 't', hostname: 'h', user: 'u', contents: {} } }
        : { ok: true, summary: { items: ['config (restored)'], home_paths_unmoved: 2 } },
    ), { status: 200 })))
    render(<PortabilityTab />)
    const input = screen.getByLabelText(/choose import file/i) as HTMLInputElement
    fireEvent.change(input, { target: { files: [new File(['PK'], 'e.zip')] } })
    const importButton = screen.getByRole('button', { name: /^import$/i })
    await waitFor(() => expect((importButton as HTMLButtonElement).disabled).toBe(false))
    fireEvent.click(importButton)
    const warning = await screen.findByTestId('portability-import-warning')
    expect(warning.textContent).toBe(
      "Saved project folders this computer doesn't have: 2. Set the project again if a chat opens in the wrong folder.",
    )
  })
})

describe('PortabilityTab restoring browser settings', () => {
  const originalLocation = window.location
  let reload: ReturnType<typeof vi.fn>

  beforeEach(() => {
    localStorage.clear()
    sessionStorage.clear()
    __resetUiPrefsSyncForTests()
    vi.mocked(resumeUiPrefsSync).mockClear()
    reload = vi.fn()
    Object.defineProperty(window, 'location', { configurable: true, value: { ...originalLocation, reload } })
  })

  afterEach(() => {
    Object.defineProperty(window, 'location', { configurable: true, value: originalLocation })
    vi.unstubAllGlobals()
    vi.restoreAllMocks()
    sessionStorage.clear()
    __resetUiPrefsSyncForTests()
  })

  async function importWith(summary: Record<string, unknown>) {
    vi.stubGlobal('fetch', vi.fn(async (url: string) => new Response(JSON.stringify(
      url.includes('preview')
        ? { ok: true, manifest: { version: 1, created_at: 't', hostname: 'h', user: 'u', contents: {} } }
        : { ok: true, summary },
    ), { status: 200 })))
    const view = render(<PortabilityTab />)
    const input = screen.getByLabelText(/choose import file/i) as HTMLInputElement
    fireEvent.change(input, { target: { files: [new File(['PK'], 'e.zip')] } })
    const importButton = screen.getByRole('button', { name: /^import$/i })
    await waitFor(() => expect((importButton as HTMLButtonElement).disabled).toBe(false))
    fireEvent.click(importButton)
    await screen.findByText(/Import complete/)
    return view
  }

  /** What the reloaded page shows: a fresh mount, with no import run on it. */
  function remount(view: ReturnType<typeof render>) {
    view.unmount()
    vi.unstubAllGlobals()
    render(<PortabilityTab />)
  }

  function carried(): { msg: string; warnings: string[]; errors?: string[] } | null {
    return JSON.parse(sessionStorage.getItem(IMPORT_RESULT_KEY) ?? 'null')
  }

  it('re-arms the host hydrate and reloads when the import restored browser settings', async () => {
    localStorage.setItem('mc-ui-prefs-synced', '{}')
    await importWith({ items: ['ui-prefs (merged)'], ui_prefs_restored: true })

    await waitFor(() => expect(reload).toHaveBeenCalledTimes(1))
    expect(localStorage.getItem('mc-ui-prefs-synced')).toBeNull()
    expect(JSON.parse(localStorage.getItem('mc-ui-prefs-hydrate-pending') ?? 'null')).toEqual([])
    // Paused until the reload adopts the host copy: resuming would let this
    // page's values overwrite the restored ones.
    expect(resumeUiPrefsSync).not.toHaveBeenCalled()
  })

  it('says a withheld overlay was not installed, and does not call it kept', async () => {
    await importWith({
      mode: 'replace',
      items: ['full replace'],
      settings_kept: ['config.json'],
      settings_not_installed: ['config.local.json'],
      settings_installed: ['hooks.json'],
    })

    const lines = (await screen.findAllByTestId('portability-import-warning')).map(n => n.textContent ?? '')
    // One line per outcome, none of them contradicting another.
    // The box was left off: the hooks file only filled a gap, and the line says so.
    expect(lines.filter(l => l.startsWith('Added from the archive because this install had none: hooks.'))).toHaveLength(1)
    expect(lines.some(l => l.startsWith('Installed from the archive'))).toBe(false)
    expect(lines.filter(l => l.startsWith('Not installed: local settings overrides.'))).toHaveLength(1)
    const kept = lines.filter(l => l.startsWith('This install kept its own'))
    expect(kept).toHaveLength(1)
    expect(kept[0]).toContain('agent and gateway settings')
    expect(kept[0]).not.toContain('local settings overrides')
    // Already in Replace: the step is the box, never "set the mode to Replace".
    expect(kept[0]).toContain('tick "Also replace my settings')
    expect(kept[0]).not.toContain('set the mode to Replace')
  })

  it('names the settings box for a kept file only that box brings over', async () => {
    await importWith({ items: ['config (merged)'], settings_kept: ['hooks.json'] })

    const line = await screen.findByTestId('portability-import-warning')
    expect(line.textContent).toContain("tick \"Also replace my settings and hooks with the archive's\"")
  })

  it('does not name the settings box when only files a plain Replace installs were kept', async () => {
    await importWith({ items: ['config (merged)'], settings_kept: ['ui-prefs.json', 'notification_settings.json'] })

    const line = await screen.findByTestId('portability-import-warning')
    expect(line.textContent).toContain('change Merge to Replace next to Choose file')
    expect(line.textContent).not.toContain('tick')
  })

  it('keeps the success line and warnings visible without carrying or reloading when adoption fails', async () => {
    localStorage.setItem('mc-ui-prefs-synced', '{}')
    const setItem = Storage.prototype.setItem
    vi.spyOn(Storage.prototype, 'setItem').mockImplementation(function (key, value) {
      if (key === 'mc-ui-prefs-hydrate-pending') throw new DOMException('full', 'QuotaExceededError')
      setItem.call(this, key, value)
    })

    await importWith({
      items: ['ui-prefs (restored)'],
      ui_prefs_restored: true,
      settings_kept: ['config.json'],
    })

    await waitFor(() => expect(resumeUiPrefsSync).toHaveBeenCalledTimes(1))
    expect(reload).not.toHaveBeenCalled()
    expect(carried()).toBeNull()
    expect(localStorage.getItem('mc-ui-prefs-synced')).toBe('{}')
    expect(screen.getByText('Import complete (1 item). To apply every change, restart the gateway: Settings → About → Restart gateway.')).toBeTruthy()
    expect(screen.getByTestId('portability-import-warning').textContent).toContain("This install kept its own agent and gateway settings.")
    expect(screen.queryByText('Import complete — reloading to apply your display settings…')).toBeNull()
  })

  it('reloads even with warnings to show, and shows them one per line after the reload', async () => {
    localStorage.setItem('mc-ui-prefs-synced', '{}')
    const view = await importWith({
      items: ['ui-prefs (merged)'],
      ui_prefs_restored: true,
      missing_agent_templates: [{ crew: 'triage', kiro_agent: 'local-only' }],
      settings_kept: ['config.json'],
    })

    await waitFor(() => expect(reload).toHaveBeenCalledTimes(1))
    expect(resumeUiPrefsSync).not.toHaveBeenCalled()
    const stored = carried()
    expect(stored?.msg).toMatch(/Import complete \(1 item\)\. To apply every change, restart the gateway: Settings → About → Restart gateway\./)
    expect(stored?.warnings).toHaveLength(2)
    expect(stored?.warnings[0]).toContain('triage → local-only')
    expect(stored?.warnings[1]).toContain("This install kept its own agent and gateway settings.")

    remount(view)
    expect(screen.getByText(/Import complete \(1 item\)\. To apply every change, restart the gateway: Settings → About → Restart gateway\./)).toBeTruthy()
    const lines = screen.getAllByTestId('portability-import-warning')
    expect(lines).toHaveLength(2)
    expect(lines[0].textContent).toContain('triage → local-only')
    expect(lines[1].textContent).toContain("This install kept its own agent and gateway settings.")
    expect(screen.queryByText(/Reload the page/)).toBeNull()
    expect(sessionStorage.getItem(IMPORT_RESULT_KEY)).toBeNull()
  })

  it('names the skills a Merge held back, with the overflow, on its own warning line', async () => {
    await importWith({
      items: ['config (merged)', 'skills (skipped: held back, not installed: helper, loose.sh +3 more)'],
      skills_held: ['helper', 'loose.sh'],
      skills_held_more: 3,
    })

    expect(screen.getByText(/Import complete \(1 item\)/)).toBeTruthy()
    const line = screen.getByTestId('portability-import-warning').textContent ?? ''
    expect(line).toContain('helper')
    expect(line).toContain('loose.sh')
    expect(line).toContain('3 more')
    expect(line).toContain('Merge never installs')
  })

  it('shows no held-skills line when the summary names none', async () => {
    await importWith({ items: ['config (merged)'] })
    expect(screen.queryByTestId('portability-import-warning')).toBeNull()
  })

  it('reloads after a clean restore and shows the success line after the reload', async () => {
    const view = await importWith({ items: ['ui-prefs (merged)', 'config (merged)'], ui_prefs_restored: true })

    await waitFor(() => expect(reload).toHaveBeenCalledTimes(1))
    expect(carried()).toEqual({ msg: expect.stringMatching(/Import complete \(2 items\)/), warnings: [], errors: [] })

    remount(view)
    expect(screen.getByText(/Import complete \(2 items\)\. To apply every change, restart the gateway: Settings → About → Restart gateway\./)).toBeTruthy()
    expect(screen.queryByTestId('portability-import-warning')).toBeNull()
    expect(sessionStorage.getItem(IMPORT_RESULT_KEY)).toBeNull()
  })

  it('says it is reloading before the reload, not the result it carries', async () => {
    await importWith({ items: ['ui-prefs (restored)'], ui_prefs_restored: true })

    await waitFor(() => expect(reload).toHaveBeenCalledTimes(1))
    expect(screen.getByText('Import complete — reloading to apply your display settings…')).toBeTruthy()
    expect(carried()?.msg).toMatch(/Import complete \(1 item\)\. To apply every change, restart the gateway/)
  })

  it('carries a refused item across the reload and shows it as an error', async () => {
    localStorage.setItem('mc-ui-prefs-synced', '{}')
    await importWith({ items: ['ui-prefs (restored)', 'crons (skipped: x)'], ui_prefs_restored: true, refused_merges: ['crons'] })
    await waitFor(() => expect(reload).toHaveBeenCalledTimes(1))
    expect(carried()?.errors).toEqual(['Some items could not be imported and were left unchanged: crons.'])
    cleanup()
    render(<PortabilityTab />)
    expect(screen.getByTestId('portability-import-refused').textContent).toContain('crons')
    expect(screen.queryAllByTestId('portability-import-warning')).toHaveLength(0)
  })

  it('shows a carried result once: a later mount starts empty', () => {
    sessionStorage.setItem(IMPORT_RESULT_KEY, JSON.stringify({ msg: 'Import complete (1 item).', warnings: ['w'] }))
    const first = render(<PortabilityTab />)
    expect(screen.getByText('Import complete (1 item).')).toBeTruthy()
    first.unmount()
    render(<PortabilityTab />)
    expect(screen.queryByText(/Import complete/)).toBeNull()
    expect(screen.queryByTestId('portability-import-warning')).toBeNull()
  })

  it('leaves the profile synced, resumes the sync and does not reload when browser settings were untouched', async () => {
    localStorage.setItem('mc-ui-prefs-synced', '{}')
    await importWith({ items: ['config (merged)'] })

    await waitFor(() => expect(resumeUiPrefsSync).toHaveBeenCalledTimes(1))
    expect(localStorage.getItem('mc-ui-prefs-synced')).toBe('{}')
    expect(localStorage.getItem('mc-ui-prefs-hydrate-pending')).toBeNull()
    expect(sessionStorage.getItem(IMPORT_RESULT_KEY)).toBeNull()
    expect(reload).not.toHaveBeenCalled()
  })

  it('shows refused items as an error and each caveat on its own warning line', async () => {
    await importWith({
      items: ['config (merged)', 'ui-prefs (skipped: the archive\'s ui-prefs.json is not valid JSON)', 'crons (merged)'],
      missing_agent_templates: [{ crew: 'triage', kiro_agent: 'local-only' }],
      refused_merges: ['ui-prefs'],
      settings_kept: ['config.json', 'config.local.json', 'notification_settings.json'],
    })
    const [missing, keptLine, ...rest] = await screen.findAllByTestId('portability-import-warning')
    expect(rest).toHaveLength(0)
    expect(missing.textContent).toContain('triage → local-only')
    // A refused item is a failure: it renders through ErrorNotice, not as a warning.
    expect(screen.getByTestId('portability-import-refused').textContent)
      .toContain('Some items could not be imported and were left unchanged: ui-prefs.')
    expect(keptLine.textContent).toBe(
      "This install kept its own agent and gateway settings, local settings overrides, and notification settings. "
      + "To use the archive's instead, set the mode to Replace, tick \"Also replace my settings and hooks with the archive's\", then import again. "
      + "Replace backs up this install first.",
    )
    // The refused item is not counted as imported.
    expect(screen.getByText(/Import complete \(2 items\)\. To apply every change, restart the gateway: Settings → About → Restart gateway\./)).toBeTruthy()
    expect(reload).not.toHaveBeenCalled()
  })

  it('names the cron jobs the import dropped, without calling them unchanged', async () => {
    await importWith({ items: ['crons'], rejected_crons: ['nightly', 'digest'] })
    const text = (await screen.findByTestId('portability-import-refused')).textContent
    expect(text).toContain('Cron jobs not imported: nightly and digest.')
    expect(text).not.toContain('left unchanged')
  })

  it('counts dropped cron jobs that share a name', async () => {
    await importWith({ items: ['crons'], rejected_crons: ['nightly', '<unnamed>', '<unnamed>'] })
    const text = (await screen.findByTestId('portability-import-refused')).textContent
    expect(text).toContain('Cron jobs not imported: nightly, <unnamed>, and 1 more.')
  })
})

describe('chatImportLines', () => {
  it('says nothing for an archive that carried no chats', () => {
    expect(chatImportLines({ items: ['config (restored)'] })).toEqual([])
  })

  it('reports added and kept chats, and the withheld ones only when there are any', () => {
    expect(chatImportLines({ sessions_added: 3, sessions_skipped_existing: 1, sessions_withheld: 0 })).toEqual([
      'Chats added: 3. Already on this install: 1.',
    ])
    expect(chatImportLines({ sessions_added: 0, sessions_skipped_existing: 0, sessions_withheld: 2 })).toEqual([
      'Chats added: 0. Already on this install: 0.',
      'Chats not imported because they are Incognito, Temporary or unreadable: 2.',
    ])
  })

  it('reports the chats whose folder this computer does not have', () => {
    expect(chatImportLines({ sessions_added: 2, sessions_skipped_existing: 0, sessions_project_cleared: 1 })).toEqual([
      'Chats added: 2. Already on this install: 0.',
      "Imported chats whose folder this computer doesn't have: 1. They open in the default workspace instead.",
    ])
  })

  it('ignores a malformed count rather than rendering it', () => {
    expect(chatImportLines({ sessions_added: '3' })).toEqual([])
    expect(chatImportLines({ sessions_added: 1, sessions_skipped_existing: -4 })).toEqual([
      'Chats added: 1. Already on this install: 0.',
    ])
  })
})

describe('PortabilityTab chat history', () => {
  afterEach(() => vi.unstubAllGlobals())

  function stubDownload(): ReturnType<typeof vi.fn> {
    const fetchMock = vi.fn(async (_url: string) => new Response(new Blob(['PK']), { status: 200 }))
    vi.stubGlobal('fetch', fetchMock)
    vi.stubGlobal('URL', class extends URL {
      static createObjectURL = () => 'blob:x'
      static revokeObjectURL = () => {}
    })
    return fetchMock
  }

  it('exports without chats unless the box is ticked', async () => {
    const fetchMock = stubDownload()
    render(<PortabilityTab />)
    const box = screen.getByRole('checkbox', { name: 'Include chat history' }) as HTMLInputElement
    expect(box.checked).toBe(false)

    fireEvent.click(screen.getByRole('button', { name: /download export/i }))
    await screen.findByText('Download started.')
    expect(fetchMock.mock.calls[0][0]).toBe('/api/portability/export')

    fireEvent.click(box)
    fireEvent.click(screen.getByRole('button', { name: /download export/i }))
    await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(2))
    expect(fetchMock.mock.calls[1][0]).toBe('/api/portability/export?include_sessions=true')
  })

  it('explains what a chat archive holds next to the box', () => {
    render(<PortabilityTab />)
    const box = screen.getByRole('checkbox', { name: 'Include chat history' })
    // The privacy warning stays on screen, tied to the box.
    const hint = document.getElementById(box.getAttribute('aria-describedby') ?? '')
    expect(hint?.textContent).toContain('Keep this archive private')
    // What the box adds sits in the info button beside it.
    const tip = box.closest('div')?.querySelector('button[aria-label="More information"]')
    expect(tip?.getAttribute('title')).toContain('Adds every chat in your Sessions list.')
    expect(tip?.getAttribute('title')).toContain('Incognito and Temporary chats are never included.')
  })

  async function preview(contents: Record<string, number>) {
    vi.stubGlobal('fetch', vi.fn(async () => new Response(JSON.stringify(
      { ok: true, manifest: { version: 1, created_at: 't', hostname: 'h', user: 'u', contents } },
    ), { status: 200 })))
    render(<PortabilityTab />)
    const input = screen.getByLabelText(/choose import file/i) as HTMLInputElement
    fireEvent.change(input, { target: { files: [new File(['PK'], 'e.zip')] } })
    await screen.findByText('Archive contents:')
  }

  it('labels archive file sizes with the shared byte formatter', async () => {
    await preview({ 'config.json': 2_000, 'memory.db': 1_500_000, 'crons.json': 512 })
    expect(screen.getByText(/Config: 2kB/)).toBeTruthy()
    expect(screen.getByText('Memory DB: 1.5MB')).toBeTruthy()
    expect(screen.getByText(/Crons: 512B/)).toBeTruthy()
  })

  it('shows a busy line while the chosen archive is checked, and clears it after', async () => {
    let answer: (resp: Response) => void = () => {}
    vi.stubGlobal('fetch', vi.fn(() => new Promise<Response>(resolve => { answer = resolve })))
    render(<PortabilityTab />)
    const input = screen.getByLabelText(/choose import file/i) as HTMLInputElement
    fireEvent.change(input, { target: { files: [new File(['PK'], 'e.zip')] } })
    const busy = await screen.findByTestId('portability-preview-checking')
    expect(busy.getAttribute('role')).toBe('status')
    expect(busy.textContent).toBe('Checking the archive... A large file can take a few minutes.')
    expect(input.disabled).toBe(true)
    expect((screen.getByRole('button', { name: /^import$/i }) as HTMLButtonElement).disabled).toBe(true)
    answer(new Response(JSON.stringify(
      { ok: true, manifest: { version: 1, created_at: 't', hostname: 'h', user: 'u', contents: { skill_count: 1 } } },
    ), { status: 200 }))
    await screen.findByText('Archive contents:')
    expect(screen.queryByTestId('portability-preview-checking')).toBeNull()
    expect(input.disabled).toBe(false)
    expect((screen.getByRole('button', { name: /^import$/i }) as HTMLButtonElement).disabled).toBe(false)
  })

  it('clears the busy line when the check is refused', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => new Response(JSON.stringify(
      { ok: false, error: 'manifest.json is missing', code: 'import_archive_invalid' },
    ), { status: 400 })))
    render(<PortabilityTab />)
    const input = screen.getByLabelText(/choose import file/i) as HTMLInputElement
    fireEvent.change(input, { target: { files: [new File(['PK'], 'e.zip')] } })
    await screen.findByText('manifest.json is missing')
    expect(screen.queryByTestId('portability-preview-checking')).toBeNull()
    expect(input.disabled).toBe(false)
  })

  it('says in the open Mode menu what Merge and Replace do, and shows the name alone when closed', async () => {
    await preview({})
    const mode = screen.getByRole('combobox', { name: 'Mode' })
    expect(mode).toHaveTextContent(/^Merge$/)
    fireEvent.keyDown(mode, { key: 'ArrowDown' })
    expect(await screen.findByRole('option', { name: 'Merge Adds to what you have. Overwrites nothing.' })).toBeInTheDocument()
    fireEvent.click(screen.getByRole('option', { name: 'Replace Backs up this install, then overwrites its data.' }))
    expect(mode).toHaveTextContent(/^Replace$/)
    await waitForMenuFocusRestore()
  })

  it('marks the Skills row not imported under Merge, and not under Replace', async () => {
    await preview({ skill_count: 2 })
    expect(screen.getByTestId('portability-preview-skills-held').textContent).toBe(' (not imported)')
    fireEvent.keyDown(screen.getByRole('combobox', { name: 'Mode' }), { key: 'ArrowDown' })
    fireEvent.click(await screen.findByRole('option', { name: /^Replace / }))
    expect(screen.queryByTestId('portability-preview-skills-held')).toBeNull()
    await waitForMenuFocusRestore()
  })

  it('says when the chosen archive has no chats', async () => {
    await preview({ skill_count: 1 })
    expect(screen.getByTestId('portability-preview-no-chats').textContent)
      .toBe('This archive has no chats. To bring chats, export again with Include chat history ticked.')
  })

  async function exportWith(headers: Record<string, string>, tickChats: boolean) {
    const fetchMock = vi.fn(async () => new Response(new Blob(['PK']), { status: 200, headers }))
    vi.stubGlobal('fetch', fetchMock)
    vi.stubGlobal('URL', class extends URL {
      static createObjectURL = () => 'blob:x'
      static revokeObjectURL = () => {}
    })
    render(<PortabilityTab />)
    if (tickChats) fireEvent.click(screen.getByRole('checkbox', { name: 'Include chat history' }))
    fireEvent.click(screen.getByRole('button', { name: /download export/i }))
    await screen.findByText('Download started.')
    return fetchMock
  }

  it('says how many older chats an export with chats left out for size', async () => {
    const fetchMock = await exportWith({ 'X-Kirocrew-Sessions-Skipped-Size': '3' }, true)
    expect(String(fetchMock.mock.calls[0][0])).toContain('include_sessions=true')
    expect(screen.getByTestId('portability-export-chats-skipped').textContent)
      .toBe("Older chats left out because they didn't fit in this archive: 3.")
  })

  it.each([
    ['nothing was left out', { 'X-Kirocrew-Sessions-Skipped-Size': '0' }, true],
    ['the header is not a bare integer', { 'X-Kirocrew-Sessions-Skipped-Size': '3; x' }, true],
    ['the export carried no chats', { 'X-Kirocrew-Sessions-Skipped-Size': '3' }, false],
  ])('shows no left-out line when %s', async (_why, headers, tickChats) => {
    await exportWith(headers, tickChats)
    expect(screen.queryByTestId('portability-export-chats-skipped')).toBeNull()
  })

  it('counts the chats the chosen archive carries', async () => {
    await preview({ session_count: 4, sessions_withheld: 1 })
    expect(screen.queryByTestId('portability-preview-no-chats')).toBeNull()
    expect(screen.getByText('Chats: 4')).toBeTruthy()
  })

  it('reports what the import did with the chats', async () => {
    vi.stubGlobal('fetch', vi.fn(async (url: string) => new Response(JSON.stringify(
      url.includes('preview')
        ? { ok: true, manifest: { version: 1, created_at: 't', hostname: 'h', user: 'u', contents: { session_count: 3 } } }
        : { ok: true, summary: { items: ['sessions (merged: 2 added, 1 already here, 0 withheld)'], sessions_added: 2, sessions_skipped_existing: 1, sessions_withheld: 0 } },
    ), { status: 200 })))
    render(<PortabilityTab />)
    const input = screen.getByLabelText(/choose import file/i) as HTMLInputElement
    fireEvent.change(input, { target: { files: [new File(['PK'], 'e.zip')] } })
    const importButton = screen.getByRole('button', { name: /^import$/i })
    await waitFor(() => expect((importButton as HTMLButtonElement).disabled).toBe(false))
    fireEvent.click(importButton)
    const line = await screen.findByTestId('portability-import-chats')
    expect(line.textContent).toBe('Chats added: 2. Already on this install: 1.')
  })
})

describe('PortabilityTab replace-import confirmation', () => {
  afterEach(() => {
    cleanup()
    vi.unstubAllGlobals()
    __resetUiPrefsSyncForTests()
  })

  async function askToReplace(options: { includeSettings?: boolean } = {}) {
    const fetchMock = vi.fn(async (url: string) => new Response(JSON.stringify(
      url.includes('preview')
        ? { ok: true, manifest: { version: 1, created_at: 't', hostname: 'h', user: 'u', contents: {} } }
        : { ok: true, summary: { items: ['full replace'] } },
    ), { status: 200 }))
    vi.stubGlobal('fetch', fetchMock)
    const view = render(<PortabilityTab />)
    const input = screen.getByLabelText(/choose import file/i)
    const file = new File(['PK'], 'original.zip')
    fireEvent.change(input, { target: { files: [file] } })
    const importButton = screen.getByRole('button', { name: /^import$/i })
    await waitFor(() => expect(importButton).toBeEnabled())
    fireEvent.keyDown(screen.getByRole('combobox', { name: 'Mode' }), { key: 'ArrowDown' })
    fireEvent.click(await screen.findByRole('option', { name: /^Replace / }))
    if (options.includeSettings) {
      fireEvent.click(await screen.findByRole('checkbox', { name: i18nT('pages.overview.portabilityTab.import_include_settings') }))
    }
    fireEvent.click(importButton)
    const dialog = await screen.findByRole('dialog')
    expect(dialog).toHaveAccessibleName('Import')
    const body = within(dialog).getByText(i18nT('pages.overview.portabilityTab.replace_confirm_lead'), { selector: 'p' })
    expect(body).toHaveStyle({ overflowWrap: 'anywhere' })
    return { fetchMock, dialog, input, file, view }
  }

  it('does not import after cancellation', async () => {
    const { fetchMock } = await askToReplace()
    await confirmAction('Cancel')
    expect(fetchMock.mock.calls.some(([url]) => url.includes('/import'))).toBe(false)
  })

  it('imports the original file after the chosen file changes during confirmation', async () => {
    const { fetchMock, input, file } = await askToReplace()
    fireEvent.change(input, { target: { files: [new File(['NEW'], 'replacement.zip')] } })
    await waitFor(() => expect(fetchMock.mock.calls.filter(([url]) => url.includes('/preview'))).toHaveLength(2))
    await confirmAction('Import')
    await screen.findByText(/Import complete/)
    const request = fetchMock.mock.calls.find(([url]) => url.includes('/import'))
    expect(request?.[0]).toBe('/api/portability/import?mode=replace')
    const options = (request as unknown as [string, RequestInit])[1]
    expect((options.body as FormData).get('file')).toBe(file)
  })

  it('imports with the mode and memory selection captured before confirmation', async () => {
    const { fetchMock } = await askToReplace()
    fireEvent.keyDown(screen.getByRole('combobox', { name: 'Mode' }), { key: 'ArrowDown' })
    fireEvent.click(await screen.findByRole('option', { name: /^Merge / }))
    const memoryOnly = screen.getByRole('checkbox', { name: i18nT('pages.overview.portabilityTab.import_memory_only') })
    await waitFor(() => expect(memoryOnly).toBeEnabled())
    fireEvent.click(memoryOnly)
    expect(memoryOnly).toBeChecked()
    await confirmAction('Import')
    await screen.findByText(/Import complete/)
    expect(fetchMock.mock.calls.find(([url]) => url.includes('/import'))?.[0]).toBe('/api/portability/import?mode=replace')
  })

  describe('the settings documents', () => {
    const importRequest = (fetchMock: ReturnType<typeof vi.fn>) => fetchMock.mock.calls.find(([url]) => url.includes('/import'))?.[0] as string

    it('offers a checkbox that is off by default and only under Replace', async () => {
      const { fetchMock } = await askToReplace()
      await confirmAction('Cancel')
      // The dialog hands focus back on a zero-delay timer; wait for it before the next step.
      await waitForMenuFocusRestore()
      const box = screen.getByRole('checkbox', { name: i18nT('pages.overview.portabilityTab.import_include_settings') })
      expect(box).not.toBeChecked()
      fireEvent.keyDown(screen.getByRole('combobox', { name: 'Mode' }), { key: 'ArrowDown' })
      fireEvent.click(await screen.findByRole('option', { name: /^Merge / }))
      expect(screen.queryByRole('checkbox', { name: i18nT('pages.overview.portabilityTab.import_include_settings') })).toBeNull()
      expect(fetchMock.mock.calls.some(([url]) => url.includes('/import'))).toBe(false)
      await waitForMenuFocusRestore()
    })

    it('shows no file names beside the box; the tip says what the settings hold', async () => {
      const { dialog } = await askToReplace()
      await confirmAction('Cancel')
      await waitForMenuFocusRestore()
      expect(dialog).not.toBeInTheDocument()
      expect(screen.queryByText(/config\.json|hooks\.json/)).toBeNull()
      expect(screen.queryByText(i18nT('pages.overview.portabilityTab.replace_keeps_settings'))).toBeNull()
      const tip = i18nT('pages.overview.portabilityTab.import_include_settings_tip')
      expect(tip).toContain('agent, approval, channel and hook settings')
      expect(tip).not.toMatch(/\.json/)
    })

    it.each([false, true])('warns that schedules are not paused and to import only your own backup (box ticked: %s)', async ticked => {
      const { dialog } = await askToReplace({ includeSettings: ticked })
      const warning = within(dialog).getByText(i18nT('pages.overview.portabilityTab.replace_import_only_backup'), { selector: 'p' })
      expect(warning.textContent).toContain("does not pause the archive's message schedules")
      expect(warning.textContent).toContain('Import only a backup you made')
      await confirmAction('Cancel')
      await waitForMenuFocusRestore()
    })

    it('sends no settings field when the box is not ticked, and says the files are kept', async () => {
      const { fetchMock, dialog } = await askToReplace()
      const keeps = within(dialog).getByText(i18nT('pages.overview.portabilityTab.replace_keeps_settings'), { selector: 'p' })
      // Only files this install already has are kept; a missing one still installs.
      // Not a second statement of what Replace overwrites: the paragraph begins with the exception.
      expect(keeps.textContent).toMatch(/^Except your agent, approval, channel and hook settings, which stay as they are/)
      expect(keeps.textContent).toContain('taken from the archive')
      expect(keeps.textContent).not.toMatch(/\.json/)
      expect(within(dialog).queryByText(i18nT('pages.overview.portabilityTab.replace_settings_foreign_archive'), { selector: 'p' })).toBeNull()
      // The "kept" line must not be followed by a line saying a settings file is installed.
      expect(within(dialog).queryByText(/no settings file/)).toBeNull()
      await confirmAction('Import')
      await screen.findByText(/Import complete/)
      expect(importRequest(fetchMock)).toBe('/api/portability/import?mode=replace')
    })

    it('sends include_settings=1 when ticked, names the files, and warns about a foreign archive', async () => {
      const { fetchMock, dialog } = await askToReplace({ includeSettings: true })
      const overwrites = within(dialog).getByText(i18nT('pages.overview.portabilityTab.replace_overwrites_settings_dialog'), { selector: 'p' })
      expect(overwrites.textContent).not.toMatch(/\.json/)
      expect(overwrites.textContent).not.toMatch(/jail|skip-permissions|sandbox/i)
      expect(overwrites.textContent).toContain('restart the gateway')
      // The longer detail stays in the page hint only.
      expect(overwrites.textContent).not.toContain('disabled or paused')
      expect(within(dialog).getByText(i18nT('pages.overview.portabilityTab.replace_settings_foreign_archive'), { selector: 'p' })).toBeTruthy()
      expect(within(dialog).queryByText(i18nT('pages.overview.portabilityTab.replace_keeps_settings'), { selector: 'p' })).toBeNull()
      await confirmAction('Import')
      await screen.findByText(/Import complete/)
      expect(importRequest(fetchMock)).toBe('/api/portability/import?mode=replace&include_settings=1')
    })

    it('says the picked files were installed, not merely added, when the box was ticked', async () => {
      const { fetchMock } = await askToReplace({ includeSettings: true })
      fetchMock.mockImplementation(async (url: string) => new Response(JSON.stringify(
        url.includes('preview')
          ? { ok: true, manifest: { version: 1, created_at: 't', hostname: 'h', user: 'u', contents: {} } }
          : { ok: true, summary: { mode: 'replace', items: ['full replace'], settings_installed: ['config.json'] } },
      ), { status: 200 }))
      await confirmAction('Import')
      const line = await screen.findByTestId('portability-import-warning')
      expect(line.textContent).toContain('Installed from the archive: agent and gateway settings.')
      expect(line.textContent).not.toContain('Added from the archive')
    })

    it('names the installed documents and warns about a foreign archive in the result', async () => {
      const { fetchMock } = await askToReplace()
      fetchMock.mockImplementation(async (url: string) => new Response(JSON.stringify(
        url.includes('preview')
          ? { ok: true, manifest: { version: 1, created_at: 't', hostname: 'h', user: 'u', contents: {} } }
          : { ok: true, summary: { items: ['full replace'], settings_installed: ['config.json', 'hooks.json'] } },
      ), { status: 200 }))
      await confirmAction('Import')
      const line = await screen.findByTestId('portability-import-warning')
      expect(line.textContent).toContain('agent and gateway settings')
      expect(line.textContent).toContain('can change your agent, approval and channel settings')
    })

    it('names a kept hooks file in the result', () => {
      expect(keptSettingsFiles(['config.json', 'config.local.json', 'hooks.json', 'ui-prefs.json', 'notification_settings.json'])).toHaveLength(5)
      expect(settingsFileLabel('hooks.json')).toBe(i18nT('pages.overview.portabilityTab.settings_kept_name_hooks'))
      expect(settingsFileLabel('hooks.json')).not.toBe('hooks.json')
    })
  })

  it('cancels a pending replace import when its owner unmounts', async () => {
    const { fetchMock, view } = await askToReplace()
    view.unmount()
    expect(fetchMock.mock.calls.some(([url]) => url.includes('/import'))).toBe(false)
  })
})

describe('PortabilityTab Bot results before the per-Bot lines', () => {
  beforeEach(() => {
    localStorage.clear()
    sessionStorage.clear()
    __resetUiPrefsSyncForTests()
  })

  afterEach(() => {
    vi.unstubAllGlobals()
    sessionStorage.clear()
    __resetUiPrefsSyncForTests()
  })

  async function importWith(summary: Record<string, unknown>) {
    vi.stubGlobal('fetch', vi.fn(async (url: string) => new Response(JSON.stringify(
      url.includes('preview')
        ? { ok: true, manifest: { version: 1, created_at: 't', hostname: 'h', user: 'u', contents: {} } }
        : { ok: true, summary },
    ), { status: 200 })))
    render(<PortabilityTab />)
    const input = screen.getByLabelText(/choose import file/i) as HTMLInputElement
    fireEvent.change(input, { target: { files: [new File(['PK'], 'e.zip')] } })
    const importButton = screen.getByRole('button', { name: /^import$/i })
    await waitFor(() => expect((importButton as HTMLButtonElement).disabled).toBe(false))
    fireEvent.click(importButton)
    await screen.findByText(/Import complete/)
  }

  function refusedLines(): string[] {
    return screen.queryAllByTestId('portability-import-refused').map(n => n.textContent ?? '')
  }

  function countLine(count: number): HTMLElement {
    return screen.getByText(i18nT('pages.overview.portabilityTab.import_complete_restart_gateway', { count }))
  }

  const whole = { slug: 'bea', roster: 'added', binding: 'rebuilt', crewmate_file: 'written', dashboard: 'restored', reasons: [], notices: [] }

  it('leaves the per-Bot report lines out of the count', async () => {
    await importWith({
      items: ['config (restored)', 'sessions/x (failed: e)', 'bots (failed: OSError)'],
      report_items: ['bots (failed: OSError)'],
      refused_merges: ['bots'],
      bots_failed: 'OSError',
    })
    expect(countLine(2)).toBeTruthy()
    // A failed Bot step shows only the refused line; the exception name is only in its items line.
    const refused = refusedLines()
    expect(refused.some(t => t.includes('left unchanged') && t.includes('bots'))).toBe(true)
    expect(refused.some(t => t.includes('OSError'))).toBe(false)
  })

  it('reports a Bot that did not arrive whole only as Bots left unchanged', async () => {
    const line = 'bot Ada (not whole: binding not rebuilt: no_member_id)'
    await importWith({
      items: ['config (restored)', line],
      report_items: [line],
      refused_merges: ['bots'],
      bots: [{ ...whole, bot: 'Ada', slug: 'ada', binding: 'not_rebuilt', reasons: ['no_member_id'] }],
    })
    const refused = refusedLines()
    expect(refused.some(t => t.includes('left unchanged') && t.includes('bots'))).toBe(true)
    expect(refused.some(t => t.includes('Ada'))).toBe(false)
    expect(countLine(1)).toBeTruthy()
  })

  it('shows no line for an archive Bot the roster step chose not to add', async () => {
    const line = 'bot Ada (not whole: roster skipped: name_taken)'
    await importWith({
      items: ['config (restored)', line],
      report_items: [line],
      bots: [{ ...whole, bot: 'Ada', slug: 'ada', roster: 'skipped', reasons: ['name_taken'], part_reasons: { roster: 'name_taken' } }],
    })
    expect(refusedLines()).toEqual([])
    expect(screen.queryByTestId('portability-import-warning')).toBeNull()
    expect(countLine(1)).toBeTruthy()
  })

  it('reports a Bot skipped because the archive config did not install as Bots left unchanged', async () => {
    const line = 'bot Ada (not whole: roster skipped: config_rejected)'
    await importWith({
      items: ['config (restored)', line],
      report_items: [line],
      refused_merges: ['bots'],
      bots: [{ ...whole, bot: 'Ada', slug: 'ada', roster: 'skipped', reasons: ['config_rejected'], part_reasons: { roster: 'config_rejected' } }],
    })
    expect(refusedLines().some(t => t.includes('left unchanged') && t.includes('bots'))).toBe(true)
  })

  it('reports a Bot on an agent file the import did not write only as Bots left unchanged', async () => {
    const line = 'bot Comet (not whole: crewmate file not written: held_by_other_bot)'
    await importWith({
      items: ['config (restored)', line],
      report_items: [line],
      refused_merges: ['bots'],
      bots: [{
        ...whole, bot: 'Comet', slug: 'comet', roster: 'imported', crewmate_file: 'not_written',
        reasons: ['held_by_other_bot'], part_reasons: { crewmate_file: 'held_by_other_bot' }, in_roster: true,
      }],
    })
    const refused = refusedLines()
    expect(refused.some(t => t.includes('left unchanged') && t.includes('bots'))).toBe(true)
    expect(refused.some(t => t.includes('Comet'))).toBe(false)
    expect(screen.queryByTestId('portability-import-agent-file-held')).toBeNull()
  })

  it('shows no line for a Bot notice', async () => {
    const line = 'bot Bea (notice: rules_not_carried)'
    await importWith({
      items: ['config (restored)', line],
      report_items: [line],
      bots: [{ ...whole, bot: 'Bea', notices: ['rules_not_carried'] }],
    })
    expect(refusedLines()).toEqual([])
    expect(screen.queryByTestId('portability-import-warning')).toBeNull()
  })

  it('shows no line for withheld Bot chats, Bot dashboards an old archive lacks or the Bot counts past the cap', async () => {
    const lines = [
      'bots (3 more not listed)',
      'bot dashboards (not carried: the archive was made before Bot stores)',
      'bots (2 more had rules or goals that were not carried)',
      'bots (1 more had added abilities that were not carried)',
    ]
    await importWith({
      items: ['config (restored)', ...lines],
      report_items: lines,
      bots: [{ ...whole, bot: 'Bea' }],
      bots_more: 3,
      bot_transcripts_orphaned: [{ slug: 'cid', generation: 1, candidates: [] }],
      bot_transcripts_orphaned_more: 5,
      sessions_added: 1,
      sessions_skipped_existing: 0,
      sessions_member_withheld: 1,
      bot_dashboards_not_carried: true,
      member_records_not_carried_more: 2,
      crewmate_files_customised_more: 1,
    })
    expect(refusedLines()).toEqual([])
    expect(screen.queryByTestId('portability-import-warning')).toBeNull()
    // The chats line counts the chats; it says nothing of the withheld Bot chats.
    expect(screen.getAllByTestId('portability-import-chats').map(n => n.textContent)).toEqual([
      i18nT('pages.overview.portabilityTab.import_chats_result', { added: 1, existing: 0 }),
    ])
    expect(countLine(1)).toBeTruthy()
  })
})
