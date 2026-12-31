import { describe, it, expect, vi, beforeEach, afterEach, onTestFinished } from 'vitest'
import { screen, waitFor, within, fireEvent, act } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { DisplayPanel } from '../pages/settings/DisplayPanel'
import { GeneralSettings } from '../pages/settings/GeneralSettings'
import { SessionColorsSettings } from '../pages/settings/SessionColorsSettings'
import { renderWithProviders } from './helpers'
import { api } from '../api/client'
import { experiencePack, readExperience, saveExperienceChoice } from '../utils/themeConsent'
import { registerThemeBranding } from '../themeBranding'
import type { ThemeSchedule } from '../utils/themeSchedule'
import { waitForMenuFocusRestore } from './focusRestore'

// The rail mounts one item at a time; each describe sets the item it exercises
// in its beforeEach and renders through this helper.
let displaySub = 'view'
const renderPanel = () => renderWithProviders(<DisplayPanel />, { route: `/settings?tab=display&sub=${displaySub}` })
// The desktop-app rows moved to Settings > General (GeneralSettings.tsx); their
// blocks below render that page instead of the Display panel.
const renderGeneral = () => renderWithProviders(<GeneralSettings />, { route: '/settings/general' })

// Mock useZoomCtx — DisplayPanel uses it for zoom/font controls. The object is
// module-scoped and mutable so individual tests can flip zoomSupported to
// cover both the desktop stepper and the plain-browser shortcut hint.
const zoomCtx = {
  zoom: 100,
  zoomSupported: true,
  pageZoom: false,
  zoomIn: vi.fn(),
  zoomOut: vi.fn(),
  reset: vi.fn(),
  setZoom: vi.fn(),
  family: 'sans',
  setFontFamily: vi.fn(),
  cycleFamily: vi.fn(),
}
vi.mock('../hooks/ZoomProvider', () => ({
  useZoomCtx: () => zoomCtx,
}))

// Mock useTheme — provides color theme state. ThemeProvider is a passthrough
// so renderWithProviders (in helpers.tsx) can still wrap children without
// pulling in the real provider's state machine. `mockUseTheme` is mutable so a
// test can flip `themeSwitching` on; a top-level beforeEach restores the default.
const { mockUseTheme, DEFAULT_THEME } = vi.hoisted(() => {
  const DEFAULT_THEME = {
    preference: 'dark',
    setTheme: vi.fn(),
    colorTheme: 'default',
    setColorTheme: vi.fn(),
    allThemes: [{ value: 'default', label: 'Default', custom: false }],
    customThemes: [],
    customThemesUpdatedAt: 0,
    theme: 'dark',
    themeVersion: 0,
    themeSwitching: false,
    addCustomTheme: vi.fn(),
    deleteCustomTheme: vi.fn(),
    loadCustomThemes: vi.fn(),
    installedThemeLoadFailed: false,
    installedThemeLoadReason: null as string | null,
    customThemeDataMap: new Map(),
  }
  return { mockUseTheme: vi.fn(() => DEFAULT_THEME), DEFAULT_THEME }
})
vi.mock('../hooks/useTheme', () => ({
  useTheme: () => mockUseTheme(),
  ThemeProvider: ({ children }: { children: React.ReactNode }) => children,
  CUSTOM_THEMES_CHANGED_EVENT: 'custom-themes-changed',
}))

// Reset to the default theme shape before every test in this file (runs before
// the describe-scoped beforeEach hooks). clearAllMocks keeps implementations.
beforeEach(() => {
  mockUseTheme.mockReset()
  mockUseTheme.mockImplementation(() => DEFAULT_THEME)
})

// Mock useUIMode — provides chat/cli interface paradigm. UIModeProvider is a
// passthrough so the test doesn't need real provider wiring.
vi.mock('../hooks/useUIMode', () => ({
  useUIMode: () => ({
    uiMode: 'chat',
    setUIMode: vi.fn(),
    toggleUIMode: vi.fn(),
  }),
  UIModeProvider: ({ children }: { children: React.ReactNode }) => children,
}))

// Mock useSessionPalette — provides sidebar color palette data
vi.mock('../hooks/useSessionPalette', () => ({
  useSessionPalette: () => ({
    paletteColors: ['#ff0000', '#00ff00', '#0000ff'],
    colorMode: 'tint' as const,
    paletteName: 'trailhead',
    intensity: 'clear',
    boost: {
      activePct: [60, 60, 60],
      idlePct: [30, 30, 30],
    },
  }),
}))

describe('DisplayPanel – ThemeEditorPanel overlay', () => {
  beforeEach(() => {
    displaySub = 'theme'
    vi.clearAllMocks()
  })

  it('hides the Theme section behind the modal backdrop when ThemeEditorPanel is open', async () => {
    const user = userEvent.setup()
    renderPanel()

    // Verify the Theme section (which hosts the + New Theme button) is visible initially
    expect(screen.getByText('Install Theme')).toBeInTheDocument()

    // Open the theme editor
    const newThemeBtn = screen.getByText('+ New Theme')
    await user.click(newThemeBtn)

    // ThemeEditorPanel modal should be open
    await waitFor(() => {
      expect(screen.getByText('Create Theme')).toBeInTheDocument()
    })

    // The modal backdrop should be present and cover the content
    const dialog = screen.getByRole('dialog', { name: 'Create Theme' })
    const backdrop = document.querySelector('.fixed.inset-0.bg-bg\\/60') as HTMLElement
    expect(backdrop).toBeInTheDocument()

    // The overlay used to be a hand-rolled `fixed inset-0 z-[49] bg-black/50`
    // div. The shared Modal owns the backdrop now and puts the dialog on its
    // own z-[100]/[101] layer, above the page rather than one step under the
    // floating theme-experience toggle.
    expect(document.querySelector('.bg-black\\/50')).toBeNull()
    expect(backdrop.className).toContain('z-[100]')
    expect((dialog.parentElement as HTMLElement).className).toContain('z-[101]')

    // Modal portals to document.body, so the dialog is no longer a sibling of
    // the Theme section in the panel's own tree: it is a child of body,
    // which is what places it above every section regardless of DOM order.
    expect(dialog.closest('body')).toBe(document.body)
    expect(screen.getByText('Install Theme').closest('[role="dialog"]')).toBeNull()
  })

  it('renders ThemeEditorPanel modal outside of SettingsCard to avoid card-glow stacking context', async () => {
    const user = userEvent.setup()
    renderPanel()

    await user.click(screen.getByText('+ New Theme'))

    await waitFor(() => {
      expect(screen.getByText('Create Theme')).toBeInTheDocument()
    })

    // Walk up the DOM tree from the portalled dialog — no ancestor should have
    // card-glow class (a transform/filter ancestor would clip `fixed`).
    let el: HTMLElement | null = screen.getByRole('dialog', { name: 'Create Theme' })
    while (el) {
      expect(el.className).not.toContain('card-glow')
      el = el.parentElement
    }
  })

  it('closes ThemeEditorPanel and shows the Theme section again', async () => {
    const user = userEvent.setup()
    renderPanel()

    // Open theme editor
    await user.click(screen.getByText('+ New Theme'))
    await waitFor(() => {
      expect(screen.getByText('Create Theme')).toBeInTheDocument()
    })

    // Close via Modal's own header close button
    await user.click(screen.getByRole('button', { name: 'Close' }))

    // Modal should be gone
    await waitFor(() => {
      expect(screen.queryByText('Create Theme')).not.toBeInTheDocument()
    })

    // Theme section should still be visible and interactive
    expect(screen.getByText('Install Theme')).toBeInTheDocument()
  })

  it('dismisses the theme editor on Escape and on a backdrop click', async () => {
    // Escape is the capability the hand-rolled overlay lacked; the backdrop
    // click it already had must survive the conversion. Both are the ACCIDENTAL
    // exits, so both are only available while the form is untouched.
    const user = userEvent.setup()
    renderPanel()

    await user.click(screen.getByText('+ New Theme'))
    await screen.findByRole('dialog', { name: 'Create Theme' })
    fireEvent.keyDown(window, { key: 'Escape' })
    await waitFor(() => expect(screen.queryByText('Create Theme')).not.toBeInTheDocument())

    await user.click(screen.getByText('+ New Theme'))
    await screen.findByRole('dialog', { name: 'Create Theme' })
    fireEvent.click(document.querySelector('.fixed.inset-0.bg-bg\\/60') as HTMLElement)
    await waitFor(() => expect(screen.queryByText('Create Theme')).not.toBeInTheDocument())
  })

  it('refuses Escape and backdrop dismissal once the theme draft has content', async () => {
    // Escape is a path this conversion ADDS, and closeEditor discards the draft
    // unconditionally — so on a part-filled form the accidental exits must not
    // fire. Only the explicit ones (header close, the panel's Cancel) close it.
    const user = userEvent.setup()
    renderPanel()

    await user.click(screen.getByText('+ New Theme'))
    await screen.findByRole('dialog', { name: 'Create Theme' })
    await user.type(screen.getByPlaceholderText('My Custom Theme'), 'Midnight')

    // Settle past Modal's exit animation before asserting PRESENCE: the panel
    // lingers in the DOM while AnimatePresence plays the exit, so a short wait
    // would pass whether or not the dismissal was refused.
    fireEvent.keyDown(window, { key: 'Escape' })
    await new Promise(r => setTimeout(r, 600))
    expect(screen.getByRole('dialog', { name: 'Create Theme' })).toBeInTheDocument()

    fireEvent.click(document.querySelector('.fixed.inset-0.bg-bg\\/60') as HTMLElement)
    await new Promise(r => setTimeout(r, 600))
    expect(screen.getByRole('dialog', { name: 'Create Theme' })).toBeInTheDocument()
    // The draft survived both, name included.
    expect(screen.getByPlaceholderText('My Custom Theme')).toHaveValue('Midnight')

    // The explicit exit still works on the same dirty form.
    await user.click(screen.getByRole('button', { name: 'Close' }))
    await waitFor(() => expect(screen.queryByText('Create Theme')).not.toBeInTheDocument())
  })

  it('locks page scroll and puts initial focus inside the dialog while the editor is open', async () => {
    // Both come from the shared Modal (scroll lock + focus trap) and neither
    // existed on the hand-rolled overlay.
    const user = userEvent.setup()
    renderPanel()

    await user.click(screen.getByText('+ New Theme'))
    const dialog = await screen.findByRole('dialog', { name: 'Create Theme' })
    expect(document.body.style.overflow).toBe('hidden')
    expect(dialog.contains(document.activeElement)).toBe(true)
  })
})


describe('DisplayPanel – theme install', () => {
  beforeEach(() => {
    displaySub = 'theme'
    vi.clearAllMocks()
  })

  it('renders the renamed "Theme" section with an Install control', () => {
    renderPanel()
    expect(screen.getByText('Install Theme')).toBeInTheDocument()
    expect(screen.getByLabelText('Theme source')).toBeInTheDocument()
    expect(screen.getByLabelText('Theme source location')).toBeInTheDocument()
  })

  it('installs a theme from a GitHub URL via api.installTheme', async () => {
    const user = userEvent.setup()
    const spy = vi
      .spyOn(api, 'installTheme')
      .mockResolvedValue({ ok: true, slug: 'lcars' })
    renderPanel()

    await user.type(
      screen.getByLabelText('Theme source location'),
      'https://github.com/u/lcars'
    )
    await user.click(screen.getByText('Install'))

    await waitFor(() => {
      expect(spy).toHaveBeenCalledWith({
        type: 'github',
        url: 'https://github.com/u/lcars',
      })
    })
    spy.mockRestore()
  })

  it('picking "Local folder" retargets the install at a filesystem path', async () => {
    // Regression guard for the native-<select> → SimpleSelect migration: the
    // source picker is a Radix Select, so a `change` event on the trigger does
    // nothing — open it, then click the option. The placeholder and the
    // installTheme payload are the two observable consequences of the state move.
    const spy = vi
      .spyOn(api, 'installTheme')
      .mockResolvedValue({ ok: true, slug: 'lcars' })
    renderPanel()

    const trigger = screen.getByRole('combobox', { name: 'Theme source' })
    expect(trigger).toHaveTextContent('GitHub')
    expect(screen.getByLabelText('Theme source location')).toHaveAttribute(
      'placeholder',
      'https://github.com/user/theme'
    )

    fireEvent.click(trigger)
    fireEvent.click(await screen.findByRole('option', { name: 'Local folder' }))

    expect(trigger).toHaveTextContent('Local folder')
    const location = screen.getByLabelText('Theme source location')
    expect(location).toHaveAttribute('placeholder', '/path/to/theme')

    fireEvent.change(location, { target: { value: '/srv/themes/lcars' } })
    fireEvent.click(screen.getByText('Install'))

    await waitFor(() => {
      expect(spy).toHaveBeenCalledWith({ type: 'local', path: '/srv/themes/lcars' })
    })
    spy.mockRestore()
  })

  describe('Browse… for a local theme folder', () => {
    const setBridge = (bridge: unknown) => {
      ;(window as { folderPickAPI?: unknown }).folderPickAPI = bridge
    }
    afterEach(() => {
      delete (window as { folderPickAPI?: unknown }).folderPickAPI
    })
    const chooseLocalFolder = async () => {
      fireEvent.click(screen.getByRole('combobox', { name: 'Theme source' }))
      fireEvent.click(await screen.findByRole('option', { name: 'Local folder' }))
    }

    it('is absent in a plain browser tab, where no native chooser exists', async () => {
      renderPanel()
      await chooseLocalFolder()
      expect(screen.queryByRole('button', { name: 'Browse…' })).toBeNull()
      await waitForMenuFocusRestore()
    })

    it('is absent for a GitHub source even when the shell can pick', async () => {
      setBridge({ available: vi.fn().mockResolvedValue(true), pick: vi.fn() })
      renderPanel()
      expect(screen.queryByRole('button', { name: 'Browse…' })).toBeNull()
    })

    it('fills the location with the chosen folder and installs only on Install', async () => {
      const pick = vi.fn().mockResolvedValue('/Users/me/themes/haunted')
      setBridge({ available: vi.fn().mockResolvedValue(true), pick })
      const spy = vi.spyOn(api, 'installTheme').mockResolvedValue({ ok: true, slug: 'haunted' })
      renderPanel()
      await chooseLocalFolder()
      expect(screen.getByRole('button', { name: 'Install' })).toBeDisabled()

      fireEvent.click(await screen.findByRole('button', { name: 'Browse…' }))
      await waitFor(() => {
        expect(screen.getByLabelText('Theme source location')).toHaveValue('/Users/me/themes/haunted')
      })
      // With a location in place, Install is the enabled next step.
      expect(screen.getByRole('button', { name: 'Install' })).toBeEnabled()
      expect(spy).not.toHaveBeenCalled()

      fireEvent.click(screen.getByText('Install'))
      await waitFor(() => {
        expect(spy).toHaveBeenCalledWith({ type: 'local', path: '/Users/me/themes/haunted' })
      })
      spy.mockRestore()
    })

    it('leaves the field alone on cancel and explains a chooser that could not open', async () => {
      const pick = vi.fn().mockResolvedValueOnce(null).mockRejectedValueOnce(new Error('dialog failed'))
      setBridge({ available: vi.fn().mockResolvedValue(true), pick })
      renderPanel()
      await chooseLocalFolder()
      const location = screen.getByLabelText('Theme source location')
      fireEvent.change(location, { target: { value: '/typed/path' } })

      fireEvent.click(await screen.findByRole('button', { name: 'Browse…' }))
      await waitFor(() => expect(pick).toHaveBeenCalledTimes(1))
      // The chooser starts in the folder already typed in the field.
      expect(pick).toHaveBeenCalledWith('/typed/path')
      expect(location).toHaveValue('/typed/path')

      fireEvent.click(screen.getByRole('button', { name: 'Browse…' }))
      expect(await screen.findByText('The folder chooser could not open. Type the path instead.')).toBeInTheDocument()
      expect(location).toHaveValue('/typed/path')
    })
  })

  it('picking "Zip file" installs the picked archive via api.installThemeZip', async () => {
    // The folder-path source names a directory on the GATEWAY host, so a phone
    // or a browser through a tunnel has nothing to type there. The zip source
    // uploads the file the browser picked instead.
    const setColorTheme = vi.fn()
    mockUseTheme.mockImplementation(() => ({
      ...DEFAULT_THEME,
      setColorTheme,
      loadCustomThemes: vi.fn().mockResolvedValue(true),
    }))
    const zipSpy = vi.spyOn(api, 'installThemeZip').mockResolvedValue({ ok: true, slug: 'haunted-crew' })
    const pathSpy = vi.spyOn(api, 'installTheme')
    renderPanel()

    const trigger = screen.getByRole('combobox', { name: 'Theme source' })
    fireEvent.click(trigger)
    fireEvent.click(await screen.findByRole('option', { name: 'Zip file' }))
    expect(trigger).toHaveTextContent('Zip file')
    expect(screen.queryByLabelText('Theme source location')).not.toBeInTheDocument()

    const install = screen.getByText('Install').closest('button')!
    expect(install).toBeDisabled()

    const file = new File([new Uint8Array([0x50, 0x4b, 0x03, 0x04])], 'haunted-crew.zip', {
      type: 'application/zip',
    })
    fireEvent.change(screen.getByTestId('theme-zip-input'), { target: { files: [file] } })
    expect(screen.getByRole('button', { name: 'haunted-crew.zip' })).toBeInTheDocument()
    expect(install).toBeEnabled()

    fireEvent.click(install)
    await waitFor(() => expect(zipSpy).toHaveBeenCalledWith(file))
    await waitFor(() => expect(setColorTheme).toHaveBeenCalledWith('custom-haunted-crew'))
    expect(pathSpy).not.toHaveBeenCalled()
    // A finished install clears the pick, so a second click cannot resend it.
    await waitFor(() => expect(screen.getByRole('button', { name: 'Choose a .zip file' })).toBeInTheDocument())
    zipSpy.mockRestore()
    pathSpy.mockRestore()
  })

  it('an install whose list refresh failed never selects the pack on its own', async () => {
    // Install lands, the list refresh fails: the notice under the picker says
    // so at once. When a catalog fetch later LANDS (Retry, a background refetch,
    // another tab) the notice is withdrawn -- keyed on `customThemesUpdatedAt`,
    // because a reinstall of an already-listed pack yields a deep-equal listing
    // whose array reference React Query keeps -- and NOTHING is selected: a
    // theme swap made by a refetch minutes later is not the user's choice.
    const setColorTheme = vi.fn()
    const customThemes = [{ value: 'custom-lcars', label: 'LCARS', custom: true }]
    let customThemesUpdatedAt = 1000
    mockUseTheme.mockImplementation(() => ({
      ...DEFAULT_THEME,
      setColorTheme,
      // Rebuilt every render, as the provider does; must not withdraw the notice.
      allThemes: [{ value: 'default', label: 'Default', custom: false }, ...customThemes],
      customThemes, // same reference throughout: the reinstall case
      customThemesUpdatedAt,
      loadCustomThemes: vi.fn().mockResolvedValue(false),
    }))
    const spy = vi.spyOn(api, 'installTheme').mockResolvedValue({ ok: true, slug: 'lcars' })
    const { rerender } = renderPanel()

    fireEvent.change(screen.getByLabelText('Theme source location'), {
      target: { value: 'https://github.com/u/lcars' },
    })
    fireEvent.click(screen.getByText('Install'))
    await screen.findByText(/Press Retry to refresh the list and apply it/)
    rerender(<DisplayPanel />)
    expect(screen.getByText(/Press Retry to refresh the list and apply it/)).toBeInTheDocument()
    expect(setColorTheme).not.toHaveBeenCalled()

    // A catalog fetch lands (deep-equal listing, same array): the notice goes,
    // nothing is selected.
    customThemesUpdatedAt = 2000
    rerender(<DisplayPanel />)
    await waitFor(() => {
      expect(screen.queryByText(/Press Retry to refresh the list and apply it/)).not.toBeInTheDocument()
    })
    expect(setColorTheme).not.toHaveBeenCalled()
    spy.mockRestore()
  })

  it('a user-initiated Retry that succeeds finishes the install by selecting the pack', async () => {
    // The Retry click is the user's action, so its success may complete what
    // the failed refresh left undone: the just-installed pack is selected. Only
    // this path selects; a background refetch never does (previous test).
    const setColorTheme = vi.fn()
    const loadCustomThemes = vi.fn().mockResolvedValueOnce(false).mockResolvedValueOnce(true)
    mockUseTheme.mockImplementation(() => ({
      ...DEFAULT_THEME,
      setColorTheme,
      customThemesLoaded: true,
      loadCustomThemes,
    }))
    const spy = vi.spyOn(api, 'installTheme').mockResolvedValue({ ok: true, slug: 'lcars' })
    renderPanel()

    fireEvent.change(screen.getByLabelText('Theme source location'), {
      target: { value: 'https://github.com/u/lcars' },
    })
    fireEvent.click(screen.getByText('Install'))
    await screen.findByText(/Press Retry to refresh the list and apply it/)
    expect(setColorTheme).not.toHaveBeenCalled()

    fireEvent.click(screen.getByRole('button', { name: 'Retry' }))
    await waitFor(() => expect(setColorTheme).toHaveBeenCalledWith('custom-lcars'))
    expect(loadCustomThemes).toHaveBeenCalledTimes(2)
    spy.mockRestore()
  })

  it('shows the "Applying…" status indicator while a theme switch is in flight', () => {
    mockUseTheme.mockImplementation(() => ({ ...DEFAULT_THEME, themeSwitching: true }))
    renderPanel()
    expect(screen.getByText(/Applying/)).toBeInTheDocument()
  })

  it('does not show the "Applying…" indicator when no switch is in flight', () => {
    renderPanel()
    expect(screen.queryByText(/Applying/)).not.toBeInTheDocument()
  })

  it('shows "Fetching…" on the install button while installTheme is pending', async () => {
    const user = userEvent.setup()
    const spy = vi
      .spyOn(api, 'installTheme')
      .mockReturnValue(new Promise(() => {}) as ReturnType<typeof api.installTheme>)
    renderPanel()

    await user.type(screen.getByLabelText('Theme source location'), 'https://github.com/u/x')
    await user.click(screen.getByText('Install'))

    // installTheme never resolves → the button stays in the 'fetching' phase.
    expect(await screen.findByRole('button', { name: /Fetching/ })).toBeInTheDocument()
    spy.mockRestore()
  })
})

describe('DisplayPanel – font family setting', () => {
  beforeEach(() => {
    displaySub = 'zoom'
    vi.clearAllMocks()
  })

  it('tells the user the code font tracks the theme, not this preference', () => {
    // A theme pack's `mono` face reaches code blocks, inline code and diffs
    // under EVERY option here, System included (website/docs/theming-contract.md
    // § Fonts). Without this sentence a user who picks System and still sees the
    // code font change reads the option as broken.
    // Since OpenDyslexic shipped, the description also carves out that option:
    // it applies its own OpenDyslexicMono to code surfaces, so the "follows the
    // active theme" rule doesn't hold for it. Atkinson Hyperlegible is the second
    // such a11y option and supplies its own mono face the same way, so the
    // sentence names both. The assertion pins all three halves so a future edit
    // can't silently drop any of them.
    renderPanel()

    expect(screen.getByText('Font Family')).toBeInTheDocument()
    // The sentence is the row's info tip (its `title` while closed).
    expect(
      screen.getByTitle('UI font family for the dashboard. Code font follows the active theme, except OpenDyslexic and Atkinson Hyperlegible, which supply their own.'),
    ).toBeInTheDocument()
  })
})

describe('DisplayPanel – plain diffs setting lives on the Chat tab', () => {
  beforeEach(() => {
    displaySub = 'view'
    vi.clearAllMocks()
    localStorage.clear()
  })

  // The toggle governs how a diff READS in the transcript, so it belongs beside
  // File change chips in Chat → Messages, not in Display → View, which holds
  // Language and Interface (app-shell scope). Its behaviour is covered by
  // ChatPanel.plainDiff.test.tsx; this guards only against it reappearing here
  // and shipping as two switches over one localStorage key.
  it('does not render the toggle', () => {
    renderPanel()
    expect(screen.queryByRole('switch', { name: 'Plain diffs' })).toBeNull()
  })
})

// Settings > General > Desktop app (#12204). The row mounts only after
// the main window's close-action read succeeds, so these drive it through the
// real page: its late-mount highlight anchor and its save-failure notice are
// composed here, not in the hook or the toggle primitive.
describe('GeneralSettings – desktop app close-button row', () => {
  const ROW_ID = 'display.keep-running-in-the-background-after-closing-the-window'
  const LABEL = 'Keep running in the background after closing the window'

  beforeEach(() => {
    vi.clearAllMocks()
    localStorage.clear()
  })
  afterEach(() => {
    delete (window as unknown as { closeActionAPI?: unknown }).closeActionAPI
  })

  it('stays absent without the bridge (browser, PWA)', () => {
    renderGeneral()
    expect(screen.queryByRole('switch', { name: LABEL })).toBeNull()
  })

  it('mounts after the read with its highlight anchor, and reports a failed save', async () => {
    let answerGet: (v: string) => void = () => {}
    let refuseSet: () => void = () => {}
    const closeActionAPI = {
      get: vi.fn(() => new Promise<string>(resolve => { answerGet = resolve })),
      set: vi.fn(() => new Promise<string>((_resolve, reject) => {
        refuseSet = () => reject(new Error("close-action:set is restricted to the main window's dashboard"))
      })),
    }
    ;(window as unknown as { closeActionAPI?: unknown }).closeActionAPI = closeActionAPI
    const { container } = renderGeneral()

    // Not yet answered: no row, so a deep link must wait for its anchor.
    expect(container.querySelector(`[data-setting-id="${ROW_ID}"]`)).toBeNull()
    await act(async () => { answerGet('background') })
    const row = await waitFor(() => {
      const el = container.querySelector(`[data-setting-id="${ROW_ID}"]`)
      expect(el).not.toBeNull()
      return el as HTMLElement
    })
    const toggle = within(row).getByRole('switch', { name: LABEL })
    expect(toggle).toHaveAttribute('aria-checked', 'true')

    fireEvent.click(toggle)
    expect(closeActionAPI.set).toHaveBeenCalledWith('quit')
    await act(async () => { refuseSet() })

    expect(await screen.findByText("Couldn't save this setting. Nothing changed. Try again.")).toBeInTheDocument()
    const after = within(container.querySelector(`[data-setting-id="${ROW_ID}"]`) as HTMLElement)
      .getByRole('switch', { name: LABEL })
    expect(after).toHaveAttribute('aria-checked', 'true')
    expect(after).not.toBeDisabled()
  })
})

// Settings > General > Desktop app > Show tray icon (#21924). Off macOS
// the icon is the way back to a window the close button hid, so the main
// process locks it on until the close button quits; the row reads its state
// again whenever the close-button value changes.
describe('GeneralSettings – desktop app tray icon row', () => {
  const CLOSE_LABEL = 'Keep running in the background after closing the window'
  const TRAY_LABEL = 'Show tray icon'

  // A stand-in for the main process on Windows or Linux.
  function fakeMain() {
    const state = { close: 'background', show: true }
    const tray = () => ({ show: state.close === 'quit' ? state.show : true, canHide: state.close === 'quit' })
    const trayIconAPI = {
      get: vi.fn(async () => tray()),
      set: vi.fn(async (show: boolean) => {
        if (show || state.close === 'quit') state.show = show
        return tray()
      }),
    }
    const w = window as unknown as { closeActionAPI?: unknown, trayIconAPI?: unknown }
    w.closeActionAPI = {
      get: vi.fn(async () => state.close),
      set: vi.fn(async (value: string) => { state.close = value; return state.close }),
    }
    w.trayIconAPI = trayIconAPI
    return trayIconAPI
  }

  beforeEach(() => {
    vi.clearAllMocks()
    localStorage.clear()
  })
  afterEach(() => {
    const w = window as unknown as { closeActionAPI?: unknown, trayIconAPI?: unknown }
    delete w.closeActionAPI
    delete w.trayIconAPI
  })

  it('is locked on with its reason while the close button hides the window, and unlocks once it quits', async () => {
    const trayIconAPI = fakeMain()
    renderGeneral()

    const tray = await screen.findByRole('switch', { name: TRAY_LABEL })
    expect(tray).toHaveAttribute('aria-checked', 'true')
    expect(tray).toHaveAttribute('aria-disabled', 'true')
    const note = screen.getByText(/because it is how you open the window again/)
    expect(tray.getAttribute('aria-describedby')).toContain(note.id)

    fireEvent.click(screen.getByRole('switch', { name: CLOSE_LABEL }))
    await waitFor(() => expect(screen.getByRole('switch', { name: TRAY_LABEL })).not.toHaveAttribute('aria-disabled', 'true'))
    expect(screen.queryByText(/because it is how you open the window again/)).toBeNull()

    fireEvent.click(screen.getByRole('switch', { name: TRAY_LABEL }))
    expect(trayIconAPI.set).toHaveBeenCalledWith(false)
    await waitFor(() => expect(screen.getByRole('switch', { name: TRAY_LABEL })).toHaveAttribute('aria-checked', 'false'))
  })
})

// Settings > General > Desktop app > Minimize to tray (#21924). Offered
// only where a tray can bring the window back, and locked off while the tray
// icon is hidden; the row reads its state again whenever the icon changes.
describe('GeneralSettings – desktop app minimize to tray row', () => {
  const TRAY_LABEL = 'Show tray icon'
  const MINIMIZE_LABEL = 'Minimize to tray'
  const BRIDGES = ['closeActionAPI', 'trayIconAPI', 'minimizeToTrayAPI'] as const

  // A stand-in for the main process whose close button quits, so the icon can be hidden.
  function fakeMain(offered: boolean) {
    const state = { show: true, on: false }
    const minimize = () => ({ on: state.show && state.on, offered, canEnable: offered && state.show })
    const minimizeToTrayAPI = {
      get: vi.fn(async () => minimize()),
      set: vi.fn(async (on: boolean) => {
        if (!on || minimize().canEnable) state.on = on
        return minimize()
      }),
    }
    const w = window as unknown as Record<(typeof BRIDGES)[number], unknown>
    w.closeActionAPI = { get: vi.fn(async () => 'quit'), set: vi.fn(async (value: string) => value) }
    w.trayIconAPI = {
      get: vi.fn(async () => ({ show: state.show, canHide: true })),
      set: vi.fn(async (show: boolean) => { state.show = show; return { show, canHide: true } }),
    }
    w.minimizeToTrayAPI = minimizeToTrayAPI
    return minimizeToTrayAPI
  }

  beforeEach(() => {
    vi.clearAllMocks()
    localStorage.clear()
  })
  afterEach(() => {
    const w = window as unknown as Record<string, unknown>
    for (const bridge of BRIDGES) delete w[bridge]
  })

  it('turns on, and is locked off with its reason while the tray icon is hidden', async () => {
    const minimizeToTrayAPI = fakeMain(true)
    renderGeneral()

    fireEvent.click(await screen.findByRole('switch', { name: MINIMIZE_LABEL }))
    expect(minimizeToTrayAPI.set).toHaveBeenCalledWith(true)
    await waitFor(() => expect(screen.getByRole('switch', { name: MINIMIZE_LABEL })).toHaveAttribute('aria-checked', 'true'))

    fireEvent.click(await screen.findByRole('switch', { name: TRAY_LABEL }))
    await waitFor(() => expect(screen.getByRole('switch', { name: MINIMIZE_LABEL })).toHaveAttribute('aria-disabled', 'true'))
    const minimize = screen.getByRole('switch', { name: MINIMIZE_LABEL })
    expect(minimize).toHaveAttribute('aria-checked', 'false')
    const note = screen.getByText(/Turn on Show tray icon to use this/)
    expect(minimize.getAttribute('aria-describedby')).toContain(note.id)
  })

  it('is not offered where no tray can bring the window back', async () => {
    const minimizeToTrayAPI = fakeMain(false)
    renderGeneral()

    await screen.findByRole('switch', { name: TRAY_LABEL })
    await waitFor(() => expect(minimizeToTrayAPI.get).toHaveBeenCalled())
    await act(async () => { await minimizeToTrayAPI.get.mock.results[0]?.value })
    expect(screen.queryByRole('switch', { name: MINIMIZE_LABEL })).toBeNull()
  })
})

// Settings > General > Desktop app > Hide pets from screen capture. On by
// default, and offered only where the desktop app can refuse screen capture.
describe('GeneralSettings – desktop app pet screen-capture row', () => {
  const CLOSE_LABEL = 'Keep running in the background after closing the window'
  const LABEL = 'Hide pets from screen capture'
  const BRIDGES = ['kirocrew', 'closeActionAPI', 'petContentProtectionAPI'] as const

  // A stand-in for the main process on `platform`.
  function fakeMain(platform: string) {
    let on = true
    const petContentProtectionAPI = {
      get: vi.fn(async () => on),
      set: vi.fn(async (next: boolean) => { on = next; return on }),
    }
    const w = window as unknown as Record<(typeof BRIDGES)[number], unknown>
    w.kirocrew = { platform }
    w.closeActionAPI = { get: vi.fn(async () => 'background'), set: vi.fn(async (value: string) => value) }
    w.petContentProtectionAPI = petContentProtectionAPI
    return petContentProtectionAPI
  }

  beforeEach(() => {
    vi.clearAllMocks()
    localStorage.clear()
  })
  afterEach(() => {
    const w = window as unknown as Record<string, unknown>
    for (const bridge of BRIDGES) delete w[bridge]
  })

  it('is on by default on macOS, and turns off', async () => {
    const petContentProtectionAPI = fakeMain('darwin')
    renderGeneral()

    const toggle = await screen.findByRole('switch', { name: LABEL })
    expect(toggle).toHaveAttribute('aria-checked', 'true')
    fireEvent.click(toggle)
    expect(petContentProtectionAPI.set).toHaveBeenCalledWith(false)
    await waitFor(() => expect(screen.getByRole('switch', { name: LABEL })).toHaveAttribute('aria-checked', 'false'))
  })

  it('is not offered on Linux, where the desktop app cannot refuse screen capture', async () => {
    const petContentProtectionAPI = fakeMain('linux')
    renderGeneral()

    await screen.findByRole('switch', { name: CLOSE_LABEL })
    expect(petContentProtectionAPI.get).not.toHaveBeenCalled()
    expect(screen.queryByRole('switch', { name: LABEL })).toBeNull()
  })
})

describe('DisplayPanel – zoom setting', () => {
  beforeEach(() => {
    displaySub = 'zoom'
    vi.clearAllMocks()
    zoomCtx.zoomSupported = true
    zoomCtx.zoom = 100
  })

  /** Scope queries to the zoom stepper's button row — the panel has other
   *  steppers (e.g. "Highlight recent sessions") with identical
   *  Increase/Decrease labels. The zoom value is a number input named
   *  "Zoom Level"; its readout box sits in the row. */
  const zoomInput = () => screen.getByRole('spinbutton', { name: 'Zoom Level' }) as HTMLInputElement
  const zoomRow = () => within(zoomInput().parentElement?.parentElement as HTMLElement)

  it('desktop: renders the native zoom stepper and drives the bridge callbacks', async () => {
    const user = userEvent.setup()
    zoomCtx.zoom = 125
    renderPanel()

    expect(screen.getByText('Zoom Level')).toBeInTheDocument()
    expect(zoomInput().value).toBe('125')
    // The keyboard hint the touch-browser test expects to be absent.
    expect(screen.getByTitle(/Native window zoom/)).toBeInTheDocument()
    // Single zoom control only — the legacy Font Size stepper must be gone.
    expect(screen.queryByText('Font Size')).not.toBeInTheDocument()

    await user.click(zoomRow().getByLabelText('Increase'))
    expect(zoomCtx.zoomIn).toHaveBeenCalledTimes(1)
    await user.click(zoomRow().getByLabelText('Decrease'))
    expect(zoomCtx.zoomOut).toHaveBeenCalledTimes(1)
    await user.clear(zoomInput())
    await user.type(zoomInput(), '113{Enter}')
    expect(zoomCtx.setZoom).toHaveBeenCalledWith(113)
  })

  it('touch browser: renders the page-scale stepper (100–200%) with no keyboard hint', async () => {
    const user = userEvent.setup()
    zoomCtx.pageZoom = true
    zoomCtx.zoom = 100
    try {
      renderPanel()
      expect(zoomInput().value).toBe('100')
      expect(zoomInput().min).toBe('100')
      expect(zoomInput().max).toBe('200')
      // A phone has no Cmd/Ctrl +/- to point at, and no browser-zoom hint either.
      expect(screen.queryByTitle(/Native window zoom/)).not.toBeInTheDocument()
      expect(screen.queryByTitle(/Use your browser's zoom/)).not.toBeInTheDocument()
      // At 100% there is nothing smaller to step to.
      expect(zoomRow().getByLabelText('Decrease')).toBeDisabled()
      await user.click(zoomRow().getByLabelText('Increase'))
      expect(zoomCtx.zoomIn).toHaveBeenCalledTimes(1)
    } finally {
      zoomCtx.pageZoom = false
    }
  })

  it('touch browser: Increase is off at 200%, the top of the page-scale ladder', () => {
    zoomCtx.pageZoom = true
    zoomCtx.zoom = 200
    try {
      renderPanel()
      expect(zoomRow().getByLabelText('Increase')).toBeDisabled()
      expect(zoomRow().getByLabelText('Decrease')).not.toBeDisabled()
    } finally {
      zoomCtx.pageZoom = false
      zoomCtx.zoom = 100
    }
  })

  it('browser: shows the shortcut hint instead of a stepper', () => {
    zoomCtx.zoomSupported = false
    renderPanel()

    expect(screen.getByText('Zoom Level')).toBeInTheDocument()
    expect(screen.getByTitle(/Use your browser's zoom/)).toBeInTheDocument()
    // No zoom % value button renders in browser mode (other steppers keep theirs).
    expect(screen.queryByText(/^\d+%$/)).not.toBeInTheDocument()
    expect(screen.queryByText('Font Size')).not.toBeInTheDocument()
  })
})

describe('DisplayPanel – dropped overrides notice', () => {
  // The runtime scoper silently removes overrides.css rules the theming
  // contract disallows; the ONLY other signal is a console warning no dashboard
  // user has open. These pin the Settings-side surface: shown for the active
  // pack with the rule names an author needs, absent otherwise.
  beforeEach(() => {
    displaySub = 'theme'
    vi.clearAllMocks()
  })

  const REPORT = { slug: 'manrope', rules: ['body { --font-body }', '.session-card'] }

  it('names the dropped rules when the active theme had rules removed', () => {
    mockUseTheme.mockImplementation(() => ({
      ...DEFAULT_THEME,
      colorTheme: 'custom-manrope',
      overridesDropReport: REPORT,
    }))
    renderPanel()
    expect(screen.getByText("Some of this theme's styles were ignored")).toBeInTheDocument()
    // The rule names are the actionable part — a bare count tells an author
    // nothing to edit.
    expect(screen.getByText(/body \{ --font-body \}/)).toBeInTheDocument()
    expect(screen.getByText(/\.session-card/)).toBeInTheDocument()
    const link = screen.getByRole('link', { name: 'Theming guide' })
    expect(link).toHaveAttribute('target', '_blank')
    expect(link).toHaveAttribute('rel', expect.stringContaining('noopener'))
  })

  it('renders nothing when no rules were dropped', () => {
    mockUseTheme.mockImplementation(() => ({
      ...DEFAULT_THEME,
      colorTheme: 'custom-manrope',
      overridesDropReport: null,
    }))
    renderPanel()
    expect(screen.queryByText("Some of this theme's styles were ignored")).not.toBeInTheDocument()
  })

  it('ignores a report that belongs to a theme other than the active one', () => {
    // Belt-and-braces for the switch race: the provider clears the report on
    // theme change, but a stale report must still never be attributed to the
    // wrong pack in the UI.
    mockUseTheme.mockImplementation(() => ({
      ...DEFAULT_THEME,
      colorTheme: 'custom-other',
      overridesDropReport: REPORT,
    }))
    renderPanel()
    expect(screen.queryByText("Some of this theme's styles were ignored")).not.toBeInTheDocument()
  })
})

describe('DisplayPanel – themes that ship with Kiro Crew', () => {
  beforeEach(() => {
    displaySub = 'theme'
  })

  it('leaves them out of the list with Edit and Delete', () => {
    const official = { value: 'custom-kiro-christmas', label: '🎄 Kiro Christmas', custom: true, installed: true, official: true }
    const own = { value: 'custom-manrope', label: 'Manrope', custom: true, installed: true }
    mockUseTheme.mockImplementation(() => ({ ...DEFAULT_THEME, allThemes: [...DEFAULT_THEME.allThemes, official, own] }))
    renderPanel()
    const [remove, ...others] = screen.getAllByRole('button', { name: 'Delete' })
    expect(others).toEqual([])
    expect(remove.parentElement?.parentElement).toHaveTextContent('Manrope')
  })
})

describe('DisplayPanel – Experience parts of the active Level-2 pack', () => {
  const RECORD_KEY = 'mc-theme-experience-bikini-bottom'
  const GRANT_KEY = 'mc-theme-consent-bikini-bottom'
  const THEMES = [
    { value: 'default', label: 'Default', custom: false },
    { value: 'custom-bikini-bottom', label: 'Bikini Bottom', custom: true, installed: true },
  ]
  const FULL_ASSETS = {
    overlays: ['bubbles'],
    hasAudio: true,
    hasPersona: true,
    personaInfo: { sha256: 'sha-abc', chars: 4, text: 'You are Karen.' },
  }
  const withTheme = (colorTheme: string, level: number, assets: Record<string, unknown> = FULL_ASSETS) =>
    mockUseTheme.mockImplementation(() => ({
      ...DEFAULT_THEME,
      colorTheme,
      allThemes: THEMES,
      customThemeDataMap: new Map([['bikini-bottom', { slug: 'bikini-bottom', level, assets }]]),
    }))
  const part = (name: string) => screen.queryByRole('switch', { name })
  const record = () => JSON.parse(localStorage.getItem(RECORD_KEY) ?? 'null')

  beforeEach(() => {
    displaySub = 'theme'
    vi.clearAllMocks()
    localStorage.clear()
  })

  it('lists only the parts the active pack ships', () => {
    withTheme('custom-bikini-bottom', 2, { overlays: ['bubbles'], hasAudio: true })
    renderPanel()
    expect(screen.getByRole('group', { name: 'Experience' })).toBeInTheDocument()
    expect(part('Sounds')).toBeInTheDocument()
    expect(part('Overlays')).toBeInTheDocument()
    expect(part('Persona')).not.toBeInTheDocument()
  })

  it.each([
    ['the pack is not Level 2', 'custom-bikini-bottom', 1],
    ['the pack is not the active theme', 'default', 2],
  ])('is absent when %s', (_label, colorTheme, level) => {
    withTheme(colorTheme, level)
    renderPanel()
    expect(screen.queryByRole('group', { name: 'Experience' })).not.toBeInTheDocument()
  })

  it('Sounds and Overlays apply as soon as they are toggled, without a grant', () => {
    localStorage.setItem(RECORD_KEY, JSON.stringify({ sounds: false, overlays: false, persona: false }))
    withTheme('custom-bikini-bottom', 2)
    renderPanel()
    fireEvent.click(part('Sounds') as HTMLElement)
    expect(record()).toEqual({ sounds: true, overlays: false, persona: false })
    expect(part('Sounds')).toHaveAttribute('aria-checked', 'true')
    fireEvent.click(part('Overlays') as HTMLElement)
    expect(record()).toEqual({ sounds: true, overlays: true, persona: false })
    expect(localStorage.getItem(GRANT_KEY)).toBeNull()
  })

  it('Persona on stores the persona as wanted without a grant, so the consent dialog asks about it', () => {
    localStorage.setItem(RECORD_KEY, JSON.stringify({ sounds: true, overlays: true, persona: false }))
    withTheme('custom-bikini-bottom', 2)
    renderPanel()
    fireEvent.click(part('Persona') as HTMLElement)
    expect(record()).toEqual({ sounds: true, overlays: true, persona: true })
    expect(localStorage.getItem(GRANT_KEY)).toBeNull()
    expect(readExperience('bikini-bottom', experiencePack(FULL_ASSETS)).ask).toEqual(['persona'])
    // Settings has no confirm step of its own; the switch turns on once the dialog's Save writes the grant.
    expect(screen.queryByLabelText('Persona text')).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Save' })).not.toBeInTheDocument()
    expect(part('Persona')).toHaveAttribute('aria-checked', 'false')
  })

  it('Persona off revokes the grant at once', () => {
    localStorage.setItem(RECORD_KEY, JSON.stringify({ sounds: true, overlays: true, persona: true }))
    localStorage.setItem(GRANT_KEY, 'sha-abc')
    withTheme('custom-bikini-bottom', 2)
    renderPanel()
    expect(part('Persona')).toHaveAttribute('aria-checked', 'true')
    fireEvent.click(part('Persona') as HTMLElement)
    expect(localStorage.getItem(GRANT_KEY)).toBeNull()
    expect(record()).toEqual({ sounds: true, overlays: true, persona: false })
  })

  it('Persona on a changed persona drops the old grant and leaves the persona asked about', () => {
    localStorage.setItem(RECORD_KEY, JSON.stringify({ sounds: true, overlays: true, persona: true }))
    localStorage.setItem(GRANT_KEY, 'sha-OLD')
    withTheme('custom-bikini-bottom', 2)
    renderPanel()
    expect(part('Persona')).toHaveAttribute('aria-checked', 'false')
    fireEvent.click(part('Persona') as HTMLElement)
    expect(record()).toEqual({ sounds: true, overlays: true, persona: true })
    expect(localStorage.getItem(GRANT_KEY)).toBeNull()
    expect(readExperience('bikini-bottom', experiencePack(FULL_ASSETS)).ask).toEqual(['persona'])
  })

  it('follows a choice saved by the layer while the panel is open', () => {
    withTheme('custom-bikini-bottom', 2)
    renderPanel()
    expect(part('Overlays')).toHaveAttribute('aria-checked', 'false')
    act(() => saveExperienceChoice('bikini-bottom', { overlays: true }, null))
    expect(part('Overlays')).toHaveAttribute('aria-checked', 'true')
  })

  it('a toggle storage refuses shows an error under the section until the next stored toggle', () => {
    const SAVE_FAILED = "Couldn't save. Browser storage is full or turned off."
    localStorage.setItem(RECORD_KEY, JSON.stringify({ sounds: false, overlays: false, persona: false }))
    withTheme('custom-bikini-bottom', 2)
    renderPanel()
    expect(screen.queryByText(SAVE_FAILED)).not.toBeInTheDocument()
    const setItem = vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => {
      throw new DOMException('full', 'QuotaExceededError')
    })
    try {
      fireEvent.click(part('Sounds') as HTMLElement)
      // The choice is kept for this tab, so the switch moves and the error says it was not stored.
      expect(part('Sounds')).toHaveAttribute('aria-checked', 'true')
      expect(screen.getByText(SAVE_FAILED)).toBeInTheDocument()
    } finally {
      setItem.mockRestore()
    }
    fireEvent.click(part('Overlays') as HTMLElement)
    expect(record()).toEqual({ sounds: true, overlays: true, persona: false })
    expect(screen.queryByText(SAVE_FAILED)).not.toBeInTheDocument()
  })

  registerThemeBranding({ 'registered-overlay-panel': { overlays: [() => null] } })
  it("lists a registered theme's branding overlays as Overlays alone, on until it is turned off", () => {
    mockUseTheme.mockImplementation(() => ({ ...DEFAULT_THEME, colorTheme: 'registered-overlay-panel' }))
    renderPanel()
    expect(screen.getByRole('group', { name: 'Experience' })).toBeInTheDocument()
    expect(part('Sounds')).not.toBeInTheDocument()
    expect(part('Persona')).not.toBeInTheDocument()
    expect(part('Overlays')).toHaveAttribute('aria-checked', 'true')
    fireEvent.click(part('Overlays') as HTMLElement)
    expect(JSON.parse(localStorage.getItem('mc-theme-experience-registered-overlay-panel') ?? 'null')).toEqual({
      sounds: false,
      overlays: false,
      persona: false,
    })
    expect(part('Overlays')).toHaveAttribute('aria-checked', 'false')
  })
})

describe('DisplayPanel – theme load-error notice', () => {
  // The provider derives `installedThemeLoadFailed` from the selection, the
  // catalog and `customThemeDataMap`: true only while the active pack is listed
  // and its detail is absent, so a failed RELOAD whose last good detail
  // (render-cache seed or carry-forward) is still applied reads false. The
  // panel shows the notice on that boolean alone, and its copy must offer a
  // recovery the pack actually has: reinstall for an installed pack,
  // edit-or-swap for an editor-created one.
  beforeEach(() => {
    displaySub = 'theme'
    vi.clearAllMocks()
  })

  const INSTALLED_COPY = 'The installed theme could not be loaded. Reinstall it or choose another theme.'
  const EDITOR_COPY = 'This theme could not be loaded. Choose another theme or edit this one.'
  const THEMES = [
    { value: 'default', label: 'Default', custom: false },
    { value: 'custom-manrope', label: 'Manrope', custom: true, installed: true },
    { value: 'custom-mine', label: 'Mine', custom: true, installed: false },
  ]

  it('shows the reinstall copy for an unstyled installed theme', () => {
    mockUseTheme.mockImplementation(() => ({
      ...DEFAULT_THEME,
      colorTheme: 'custom-manrope',
      allThemes: THEMES,
      installedThemeLoadFailed: true,
    }))
    renderPanel()
    expect(screen.getByText(INSTALLED_COPY)).toBeInTheDocument()
    expect(screen.queryByText(EDITOR_COPY)).not.toBeInTheDocument()
  })

  it('shows why the gateway refused the pack under the notice', () => {
    mockUseTheme.mockImplementation(() => ({
      ...DEFAULT_THEME,
      colorTheme: 'custom-manrope',
      allThemes: THEMES,
      installedThemeLoadFailed: true,
      installedThemeLoadReason: 'overrides.css: 1 unclosed block',
    }))
    renderPanel()
    expect(screen.getByText(INSTALLED_COPY)).toBeInTheDocument()
    expect(screen.getByText('overrides.css: 1 unclosed block')).toBeInTheDocument()
  })

  it('shows the edit-or-swap copy for an unstyled editor-created theme', () => {
    mockUseTheme.mockImplementation(() => ({
      ...DEFAULT_THEME,
      colorTheme: 'custom-mine',
      allThemes: THEMES,
      installedThemeLoadFailed: true,
    }))
    renderPanel()
    expect(screen.getByText(EDITOR_COPY)).toBeInTheDocument()
    // An editor theme has no install source, so "reinstall" is not a way out.
    expect(screen.queryByText(INSTALLED_COPY)).not.toBeInTheDocument()
  })

  it('renders no notice when the failed reload left the last good detail applied', () => {
    // The provider's derived flag is false while the carried-forward detail is
    // in the map; the panel must not second-guess it into a notice.
    mockUseTheme.mockImplementation(() => ({
      ...DEFAULT_THEME,
      colorTheme: 'custom-manrope',
      allThemes: THEMES,
      installedThemeLoadFailed: false,
      customThemeDataMap: new Map([['manrope', { slug: 'manrope' }]]),
    }))
    renderPanel()
    expect(screen.queryByText(INSTALLED_COPY)).not.toBeInTheDocument()
    expect(screen.queryByText(EDITOR_COPY)).not.toBeInTheDocument()
  })

  it('renders no notice without a load failure', () => {
    mockUseTheme.mockImplementation(() => ({
      ...DEFAULT_THEME,
      colorTheme: 'custom-manrope',
      allThemes: THEMES,
      installedThemeLoadFailed: false,
    }))
    renderPanel()
    expect(screen.queryByText(INSTALLED_COPY)).not.toBeInTheDocument()
    expect(screen.queryByText(EDITOR_COPY)).not.toBeInTheDocument()
  })
})

describe('DisplayPanel – Font Family picker (OpenDyslexic option)', () => {
  beforeEach(() => {
    displaySub = 'zoom'
    vi.clearAllMocks()
  })

  // The Font Family row is a SettingsButtonGroup that lists Sans / Mono /
  // System, plus OpenDyslexic as a fourth built-in a11y option. The buttons
  // render their label as accessible text; asserting on the button role is
  // enough to prove the option is discoverable — actually clicking it would
  // just re-verify the shared SettingsButtonGroup wiring, which has its own
  // tests.
  it('lists OpenDyslexic as a fourth font family option alongside Sans/Mono/System', () => {
    renderPanel()
    expect(screen.getByRole('radio', { name: 'Sans' })).toBeInTheDocument()
    expect(screen.getByRole('radio', { name: 'Mono' })).toBeInTheDocument()
    expect(screen.getByRole('radio', { name: 'System' })).toBeInTheDocument()
    expect(screen.getByRole('radio', { name: 'OpenDyslexic' })).toBeInTheDocument()
  })

  it('lists Atkinson Hyperlegible as a fifth font family option alongside the others', () => {
    // The second built-in a11y option, added after OpenDyslexic. Its label is
    // the proper noun 'Atkinson Hyperlegible' (the CSS family is the longer
    // 'Atkinson Hyperlegible Next'), resolved through the same catalog key as
    // OpenDyslexic.
    renderPanel()
    expect(screen.getByRole('radio', { name: 'Atkinson Hyperlegible' })).toBeInTheDocument()
  })
})

// Session colors now sit at the foot of Settings > Chat > Sessions
// (SessionColorsSettings.tsx), so this block renders that section.
describe('SessionColorsSettings – sidebar session colors', () => {
  beforeEach(() => {
    vi.clearAllMocks()
  })

  // The four sidebar-color controls write straight to the store. The buttons
  // render their labels as accessible text, so clicking each and reading the
  // slice back proves the wiring end to end — the fixed-color swatches and the
  // No color / Auto choices are one exclusive group over the same field.
  it('dispatches palette, intensity, display mode and default color to the store', () => {
    const { store } = renderWithProviders(<SessionColorsSettings />, { route: '/settings?tab=chat&sub=sessions' })
    const state = () => store.getState().dashboard

    fireEvent.click(screen.getByRole('radio', { name: 'Gradient' }))
    expect(state().sessionColorsMode).toBe('gradient')
    fireEvent.click(screen.getByRole('radio', { name: 'Solid Tint' }))
    expect(state().sessionColorsMode).toBe('tint')

    fireEvent.click(screen.getByRole('radio', { name: 'Vivid' }))
    expect(state().sessionColorsIntensity).toBe('vivid')

    fireEvent.click(screen.getByRole('radio', { name: 'Horizon' }))
    expect(state().sessionColorsPalette).toBe('horizon')

    const band = screen.getByRole('switch', { name: 'Color the thread header' })
    expect(band).toHaveAttribute('aria-checked', 'true')
    fireEvent.click(band)
    expect(state().sessionHeaderBand).toBe(false)
    expect(localStorage.getItem('mc-session-header-band')).toBe('0')
    fireEvent.click(band)
    expect(state().sessionHeaderBand).toBe(true)
    expect(localStorage.getItem('mc-session-header-band')).toBe('1')

    const defaults = within(
      screen.getByText('Default for New Sessions').parentElement as HTMLElement,
    )
    fireEvent.click(defaults.getByRole('radio', { name: 'Auto' }))
    expect(state().sessionDefaultColor).toBe('auto')
    fireEvent.click(defaults.getByRole('radio', { name: 'Color 2' }))
    expect(state().sessionDefaultColor).toBe(1)
    expect(defaults.getByRole('radio', { name: 'Color 2' })).toHaveAttribute('aria-checked', 'true')
    fireEvent.click(defaults.getByRole('radio', { name: 'No color' }))
    expect(state().sessionDefaultColor).toBeNull()
  })
})

describe('DisplayPanel – Scheduled mode times', () => {
  beforeEach(() => {
    displaySub = 'theme'
    vi.clearAllMocks()
  })

  // A time field reports each segment it edits, and '' while one is cleared:
  // saving per edit would re-theme and write the workspace once per keystroke.
  it('saves a time once on blur, and keeps the saved one when the field is cleared', () => {
    const setSchedule = vi.fn()
    mockUseTheme.mockImplementation(() => ({
      ...DEFAULT_THEME,
      preference: 'schedule',
      schedule: { light: '07:00', dark: '19:00' },
      setSchedule,
    }))
    renderPanel()
    const light = screen.getByLabelText('Light from')
    fireEvent.change(light, { target: { value: '02:00' } })
    fireEvent.change(light, { target: { value: '21:00' } })
    expect(setSchedule).not.toHaveBeenCalled()
    fireEvent.blur(light)
    expect(setSchedule).toHaveBeenCalledTimes(1)
    expect(setSchedule).toHaveBeenCalledWith({ light: '21:00', dark: '19:00' })

    const dark = screen.getByLabelText('Dark from')
    fireEvent.change(dark, { target: { value: '' } })
    fireEvent.blur(dark)
    expect(setSchedule).toHaveBeenCalledTimes(1)
    expect(dark).toHaveValue('19:00')
  })

  it('shows a refused save under the times, and leaving a field saves the same pair again', () => {
    const setSchedule = vi.fn()
    mockUseTheme.mockImplementation(() => ({
      ...DEFAULT_THEME,
      preference: 'schedule',
      schedule: { light: '07:00', dark: '19:00' },
      setSchedule,
      scheduleSaveFailed: true,
    }))
    renderPanel()
    expect(screen.getByText("Couldn't save these times. This device uses them; other devices keep the old ones. Try again.")).toBeInTheDocument()
    fireEvent.blur(screen.getByLabelText('Light from'))
    expect(setSchedule).toHaveBeenCalledWith({ light: '07:00', dark: '19:00' })
  })

  it('offers Fixed times by default, with the two time fields and no location', () => {
    mockUseTheme.mockImplementation(() => ({
      ...DEFAULT_THEME,
      preference: 'schedule',
      schedule: { light: '07:00', dark: '19:00' },
    }))
    renderPanel()
    expect(screen.getByRole('radio', { name: 'Fixed times' })).toHaveAttribute('aria-checked', 'true')
    expect(screen.getByLabelText('Light from')).toHaveValue('07:00')
    expect(screen.getByLabelText('Dark from')).toHaveValue('19:00')
    expect(screen.queryByLabelText('Latitude')).toBeNull()
  })

  it('choosing Sunrise and sunset keeps it in this browser and says the fixed times apply until a location is typed', () => {
    const setSunSchedule = vi.fn()
    const setSchedule = vi.fn()
    mockUseTheme.mockImplementation(() => ({
      ...DEFAULT_THEME,
      preference: 'schedule',
      schedule: { light: '07:00', dark: '19:00' },
      setSunSchedule,
      setSchedule,
    }))
    const { rerender } = renderPanel()
    fireEvent.click(screen.getByRole('radio', { name: 'Sunrise and sunset' }))
    expect(setSunSchedule).toHaveBeenCalledWith({ method: 'sun' })

    mockUseTheme.mockImplementation(() => ({
      ...DEFAULT_THEME,
      preference: 'schedule',
      schedule: { light: '07:00', dark: '19:00', method: 'sun' },
      setSunSchedule,
      setSchedule,
    }))
    rerender(<DisplayPanel />)
    expect(screen.getByLabelText('Latitude')).toBeInTheDocument()
    expect(screen.getByLabelText('Longitude')).toBeInTheDocument()
    expect(screen.getByText('Your location and this choice stay in this browser or app, at this address. Other addresses use the fixed times.')).toBeInTheDocument()
    expect(screen.getByTestId('theme-schedule-sun-status')).toHaveTextContent('Without a valid latitude and longitude, the Light from and Dark from times below apply.')

    const latitude = screen.getByLabelText('Latitude')
    fireEvent.change(latitude, { target: { value: '95' } })
    fireEvent.blur(latitude)
    expect(setSunSchedule).toHaveBeenCalledTimes(1)
    expect(latitude).toHaveValue(null)
    fireEvent.change(latitude, { target: { value: '47.61' } })
    fireEvent.blur(latitude)
    expect(setSunSchedule).toHaveBeenLastCalledWith({ latitude: 47.61 })
    expect(setSchedule).not.toHaveBeenCalled()
  })

  it("names today's switch times for a valid location", () => {
    vi.useFakeTimers({ toFake: ['Date'] })
    onTestFinished(() => { vi.useRealTimers() })
    vi.setSystemTime(new Date('2026-06-21T12:00:00Z'))
    mockUseTheme.mockImplementation(() => ({
      ...DEFAULT_THEME,
      preference: 'schedule',
      schedule: { light: '07:00', dark: '19:00', method: 'sun', latitude: 51.5074, longitude: -0.1278 },
      setSunSchedule: vi.fn(),
    }))
    renderPanel()
    expect(screen.getByTestId('theme-schedule-sun-status')).toHaveTextContent(/^Today: light from 3:4\d AM, dark from 8:2\d PM\.$/)
  })

  // The row's info tip is its `title` while closed.
  const FALLBACK_HINT = 'Sunrise and sunset decides here. This time applies where no location is set, such as other browsers, and here when Fixed times is chosen.'
  const scheduledWith = (schedule: ThemeSchedule) => mockUseTheme.mockImplementation(() => ({
    ...DEFAULT_THEME, preference: 'schedule', schedule, setSunSchedule: vi.fn(), setSchedule: vi.fn(),
  }))

  it('labels the two times as the fallback while the sun decides at a valid location', () => {
    scheduledWith({ light: '07:00', dark: '19:00', method: 'sun', latitude: 47.61, longitude: -122.33 })
    renderPanel()
    expect(screen.getByLabelText('Light from (without a location)')).toHaveValue('07:00')
    expect(screen.getByLabelText('Dark from (without a location)')).toHaveValue('19:00')
    expect(screen.queryByLabelText('Light from')).toBeNull()
    expect(screen.getAllByTitle(FALLBACK_HINT)).toHaveLength(2)
    expect(screen.queryByTitle("Scheduled mode switches to light at this time, in this device's time zone.")).toBeNull()
  })

  it.each([
    ['Sunrise and sunset without a location', { light: '07:00', dark: '19:00', method: 'sun' as const }],
    ['Sunrise and sunset with only a latitude', { light: '07:00', dark: '19:00', method: 'sun' as const, latitude: 47.61 }],
    ['Fixed times with a stored location', { light: '07:00', dark: '19:00', latitude: 47.61, longitude: -122.33 }],
  ])('keeps the plain time labels and hints for %s', (_, schedule) => {
    scheduledWith(schedule)
    renderPanel()
    expect(screen.getByLabelText('Light from')).toHaveValue('07:00')
    expect(screen.getByLabelText('Dark from')).toHaveValue('19:00')
    expect(screen.getByTitle("Scheduled mode switches to light at this time, in this device's time zone.")).toBeInTheDocument()
    expect(screen.getByTitle("Scheduled mode switches to dark at this time, in this device's time zone.")).toBeInTheDocument()
    expect(screen.queryByTitle(FALLBACK_HINT)).toBeNull()
  })
})

describe('DisplayPanel – refresh an installed theme', () => {
  beforeEach(() => {
    displaySub = 'theme'
    vi.clearAllMocks()
  })

  it('refreshes a refreshable pack from its row, refetches the catalog and keeps the selection', async () => {
    const user = userEvent.setup()
    const loadCustomThemes = vi.fn(async () => true)
    const setColorTheme = vi.fn()
    mockUseTheme.mockImplementation(() => ({
      ...DEFAULT_THEME,
      colorTheme: 'custom-lcars',
      setColorTheme,
      loadCustomThemes,
      allThemes: [
        { value: 'default', label: 'Default', custom: false },
        {
          value: 'custom-lcars', label: '🖖 LCARS', custom: true, installed: true,
          refreshable: true, sourceRecorded: true, sourceLabel: 'https://github.com/o/lcars',
        },
        { value: 'custom-sunset', label: '🌇 Sunset', custom: true, installed: false },
      ],
    }))
    const spy = vi.spyOn(api, 'refreshTheme').mockResolvedValue({
      ok: true,
      slug: 'lcars',
      refresh: { type: 'github', url: 'https://github.com/o/lcars', previous_commit: null, commit: null, changed: false },
    })
    renderPanel()

    // One Refresh: the editor-created theme has none.
    const refresh = screen.getByRole('button', { name: 'Refresh' })
    await user.click(refresh)

    await waitFor(() => expect(loadCustomThemes).toHaveBeenCalledTimes(1))
    expect(spy).toHaveBeenCalledWith('lcars')
    expect(await screen.findByText('Already up to date')).toBeInTheDocument()
    expect(setColorTheme).not.toHaveBeenCalled()
    spy.mockRestore()
  })
})
