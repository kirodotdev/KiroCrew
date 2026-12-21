import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, fireEvent, waitFor, act, within } from '@testing-library/react'
import ShareMessageModal from './ShareMessageModal'
import { SHARE_REPO_URL } from './shareSupport'

// The modal imports html-to-image on demand; jsdom has no canvas, so the mock
// stands in for the rasterizer everywhere.
const toBlobMock = vi.fn(async () => new Blob(['png-bytes'], { type: 'image/png' }))
vi.mock('html-to-image', () => ({ toBlob: (...args: unknown[]) => toBlobMock(...args) }))

// The dialog reads `social_share_sites` from the dashboard config. Every site is
// permitted unless a test says otherwise.
const dashCfgMock = vi.fn(async (): Promise<Record<string, unknown>> => ({ social_share_sites: ['x', 'linkedin'] }))
vi.mock('../../../api/dashboardConfigQuery', () => ({ fetchDashboardConfig: () => dashCfgMock() }))

describe('ShareMessageModal', () => {
  // happy-dom serves navigator.clipboard from a prototype getter, so a stub is an
  // own property that shadows it for every later test until it is removed.
  const origClipboard = Object.getOwnPropertyDescriptor(navigator, 'clipboard')
  const stubClipboard = (value: unknown) =>
    Object.defineProperty(navigator, 'clipboard', { value, configurable: true })

  beforeEach(() => {
    // Reset, not clear: a clear keeps a once-implementation that a test queued
    // but stopped before consuming, and the next test's export receives it.
    toBlobMock.mockReset()
    dashCfgMock.mockReset()
    dashCfgMock.mockResolvedValue({ social_share_sites: ['x', 'linkedin'] })
    // jsdom lacks object URLs; downloadBlob needs both halves.
    URL.createObjectURL = vi.fn(() => 'blob:mock')
    URL.revokeObjectURL = vi.fn()
  })
  afterEach(() => {
    vi.restoreAllMocks()
    // The ClipboardItem stubs, and the clipboard itself: neither is a spy.
    vi.unstubAllGlobals()
    if (origClipboard) Object.defineProperty(navigator, 'clipboard', origClipboard)
    else delete (navigator as unknown as Record<string, unknown>).clipboard
  })

  // Async: the dialog reads its site list on mount, and that answer lands inside act.
  const renderModal = async (over: Partial<Parameters<typeof ShareMessageModal>[0]> = {}) => {
    const view = render(
      <ShareMessageModal
        onClose={over.onClose ?? (() => {})}
        messageText={over.messageText ?? 'Triaged 47 issues overnight and opened two PRs.'}
        prevUserText={over.prevUserText}
        shareEnabled={over.shareEnabled ?? true}
        copy={over.copy}
      />,
    )
    await act(async () => { await dashCfgMock.mock.results.at(-1)?.value?.catch(() => {}) })
    return view
  }

  // Every action button is drawn disabled while an action runs or the site list
  // is unread, and React commits the re-enabling render in a later task. A click
  // on a disabled button is dropped, so press it only once the user could.
  const waitEnabled = (testId: string) =>
    waitFor(() => expect(screen.getByTestId(testId)).toBeEnabled())
  const clickWhenEnabled = async (testId: string) => {
    await waitEnabled(testId)
    fireEvent.click(screen.getByTestId(testId))
  }

  it('uses the chat wording when no copy override is given', async () => {
    // The load-bearing half for every existing call site: the defaults ARE the chat
    // strings, so omitting `copy` must change nothing about this dialog.
    await renderModal({ prevUserText: 'How many issues did you triage?' })
    expect(screen.getByText('Turn this reply into a share card you can post anywhere.'))
      .toBeInTheDocument()
    expect(screen.getByText('Include my question')).toBeInTheDocument()
  })

  it('lets a non-chat host replace the two strings that name the shared thing', async () => {
    // A surface sharing something that is not a reply needs its own wording; the chat
    // defaults assert a reply and a question it does not have.
    await renderModal({
      prevUserText: 'Feature videos',
      copy: {
        description: 'Turn this feature video into a share card you can post anywhere.',
        includeQuestion: 'Include the video title',
      },
    })
    expect(screen.getByText('Turn this feature video into a share card you can post anywhere.'))
      .toBeInTheDocument()
    expect(screen.getByText('Include the video title')).toBeInTheDocument()
    // The defaults must be gone, not merely joined.
    expect(screen.queryByText('Turn this reply into a share card you can post anywhere.'))
      .not.toBeInTheDocument()
    expect(screen.queryByText('Include my question')).not.toBeInTheDocument()
  })

  it('leaves the sharing mechanics copy alone when overridden', async () => {
    // Only the two subject-naming strings are parameterised. The export controls and
    // the policy/limit copy describe the mechanics and are identical on every surface.
    await renderModal({
      prevUserText: 'Feature videos',
      copy: { description: 'Custom subtitle', includeQuestion: 'Custom checkbox' },
    })
    expect(screen.getByText('Share to social media')).toBeInTheDocument()
    expect(screen.getByTestId('share-download')).toBeInTheDocument()
    expect(await screen.findByTestId('share-x')).toBeInTheDocument()
  })

  it('renders the card with the message excerpt and a prefilled caption', async () => {
    await renderModal()
    expect(screen.getByTestId('share-card')).toHaveTextContent('Triaged 47 issues overnight')
    const caption = screen.getByRole('textbox', { name: 'Post text' }) as HTMLTextAreaElement
    expect(caption.value).toContain(SHARE_REPO_URL)
    // The template interpolates {{productName}} rather than hardcoding it.
    expect(caption.value).toMatch(/^Kiro Crew /)
  })

  it('seeds the post text from a host caption and hands THAT to the composer', async () => {
    // `messageText` only reaches the card image. The composers and the clipboard
    // receive `caption`, so a host whose subject is not a chat reply has to be
    // able to replace the default sentence, or the post carries the wrong words
    // while the image carries the right ones.
    const tab = { opener: {} as unknown, location: { href: '' } }
    vi.spyOn(window, 'open').mockReturnValue(tab as unknown as Window)
    vi.stubGlobal('ClipboardItem', class { constructor(_items: unknown) {} })
    stubClipboard({ write: vi.fn().mockResolvedValue(undefined) })
    await renderModal({ copy: { caption: 'Feature videos: a clip per feature https://docs.example/x' } })
    const caption = screen.getByRole('textbox', { name: 'Post text' }) as HTMLTextAreaElement
    expect(caption.value).toBe('Feature videos: a clip per feature https://docs.example/x')
    expect(caption.value).not.toMatch(/just did this for me/)
    await clickWhenEnabled('share-x')
    await waitFor(() => expect(tab.location.href).toBe(
      `https://x.com/intent/post?text=${encodeURIComponent('Feature videos: a clip per feature https://docs.example/x')}`,
    ))
  })

  it('pairs the question by default and drops it when unchecked', async () => {
    await renderModal({ prevUserText: 'How did tonight go?' })
    expect(screen.getByTestId('share-card')).toHaveTextContent('How did tonight go?')
    fireEvent.click(screen.getByRole('checkbox', { name: 'Include my question' }))
    expect(screen.getByTestId('share-card')).not.toHaveTextContent('How did tonight go?')
  })

  it('shows no question toggle without a preceding user message', async () => {
    await renderModal()
    expect(screen.queryByRole('checkbox', { name: 'Include my question' })).toBeNull()
  })

  it('warns with CARD location when the shared message looks sensitive', async () => {
    await renderModal({ messageText: 'set AWS_KEY=AKIAIOSFODNN7EXAMPLE' })
    const alert = screen.getByRole('alert')
    expect(alert).toHaveTextContent('the card contains: an AWS access key')
    expect(alert).not.toHaveTextContent('post text')
  })

  it('warns with POST-TEXT location when a sensitive value is typed into the caption', async () => {
    await renderModal()
    expect(screen.queryByRole('alert')).toBeNull()
    fireEvent.change(screen.getByRole('textbox', { name: 'Post text' }), {
      target: { value: 'token ghp_abcdefghijklmnopqrstu0123456789' },
    })
    const alert = screen.getByRole('alert')
    expect(alert).toHaveTextContent('the post text contains: an API token')
    expect(alert).not.toHaveTextContent('the card contains')
  })

  it('pre-opens the composer tab synchronously, copies the card, then navigates it', async () => {
    vi.stubGlobal('ClipboardItem', class { constructor(_items: unknown) {} })
    const write = vi.fn().mockResolvedValue(undefined)
    stubClipboard({ write })
    // The tab is opened blank inside the click's own call stack (what popup
    // blockers judge), with its opener severed, and pointed at the composer
    // only after the export has settled.
    const tab = { opener: {} as unknown, location: { href: '' } }
    const open = vi.spyOn(window, 'open').mockReturnValue(tab as unknown as Window)
    await renderModal()
    fireEvent.change(screen.getByRole('textbox', { name: 'Post text' }), { target: { value: 'wow' } })
    await clickWhenEnabled('share-x')
    expect(open).toHaveBeenCalledWith('', '_blank')
    expect(tab.opener).toBeNull()
    await waitFor(() => expect(tab.location.href).toBe('https://x.com/intent/post?text=wow'))
    expect(write).toHaveBeenCalled()
    await clickWhenEnabled('share-linkedin')
    await waitFor(() => expect(tab.location.href).toBe('https://www.linkedin.com/feed/?shareActive=true&text=wow'))
  })

  it('falls back to a direct open when the blocker refused the pre-opened tab', async () => {
    vi.stubGlobal('ClipboardItem', class { constructor(_items: unknown) {} })
    stubClipboard({ write: vi.fn().mockResolvedValue(undefined) })
    const open = vi.spyOn(window, 'open').mockReturnValue(null)
    await renderModal()
    fireEvent.change(screen.getByRole('textbox', { name: 'Post text' }), { target: { value: 'wow' } })
    await clickWhenEnabled('share-x')
    await waitFor(() => expect(open).toHaveBeenCalledWith('https://x.com/intent/post?text=wow', '_blank', 'noopener,noreferrer'))
    // That late open runs after awaits, where a blocker refuses it too, so the
    // composer address itself is left on screen.
    // Text, never a link: any open of it must re-read the site policy, which
    // the Share on buttons do.
    expect(screen.getByTestId('share-intent-url')).toHaveTextContent('https://x.com/intent/post?text=wow')
    expect(screen.queryByRole('link', { name: 'https://x.com/intent/post?text=wow' })).toBeNull()
  })

  it('shows no composer address when the pre-opened tab carried the open', async () => {
    vi.stubGlobal('ClipboardItem', class { constructor(_items: unknown) {} })
    stubClipboard({ write: vi.fn().mockResolvedValue(undefined) })
    const tab = { opener: {} as unknown, location: { href: '' } }
    vi.spyOn(window, 'open').mockReturnValue(tab as unknown as Window)
    await renderModal()
    fireEvent.change(screen.getByRole('textbox', { name: 'Post text' }), { target: { value: 'wow' } })
    await clickWhenEnabled('share-x')
    await waitFor(() => expect(tab.location.href).toBe('https://x.com/intent/post?text=wow'))
    expect(screen.queryByTestId('share-intent-url')).toBeNull()
  })

  it('shows a focus ring on the editable card text and mirrors edits into the scan', async () => {
    await renderModal()
    const excerptBox = screen.getAllByRole('textbox', { name: /card text/i })[0]
    fireEvent.focus(excerptBox)
    expect(excerptBox.style.boxShadow).toContain('rgba(255,255,255')
    fireEvent.blur(excerptBox)
    expect(excerptBox.style.boxShadow).toBe('')
    // jsdom does not compute innerText from DOM edits; pin the value the
    // handler reads so the mirrored-scan path is what's exercised.
    Object.defineProperty(excerptBox, 'innerText', { value: 'now with AKIAIOSFODNN7EXAMPLE inside', configurable: true })
    fireEvent.input(excerptBox)
    expect(screen.getByRole('alert')).toHaveTextContent('an AWS access key')
  })

  it('scans edits made to the question bubble and clears them when unchecked', async () => {
    await renderModal({ prevUserText: 'How did tonight go?' })
    const questionBox = screen.getAllByRole('textbox', { name: /card text/i })[0]
    Object.defineProperty(questionBox, 'innerText', { value: 'psst ghp_abcdefghijklmnopqrstu0123456789', configurable: true })
    fireEvent.input(questionBox)
    expect(screen.getByRole('alert')).toHaveTextContent('an API token')
    // Unchecking drops the question (and its edit mirror) from the scan.
    fireEvent.click(screen.getByRole('checkbox', { name: 'Include my question' }))
    expect(screen.queryByRole('alert')).toBeNull()
  })

  it('scales the preview to fit a narrow container while keeping the export width', async () => {
    // The suite setup pins a no-op ResizeObserver as an own property of
    // `window`, which is what the component's bare identifier resolves to —
    // so the capturing stub must be installed there, not via stubGlobal.
    const w = window as unknown as { ResizeObserver: unknown }
    const original = w.ResizeObserver
    let roCallback: (() => void) | null = null
    w.ResizeObserver = class {
      constructor(cb: () => void) { roCallback = cb }
      observe() {}
      unobserve() {}
      disconnect() {}
    }
    try {
      await renderModal()
      const card = screen.getByTestId('share-card')
      const scaleWrap = card.parentElement as HTMLElement
      const fitEl = scaleWrap.parentElement as HTMLElement
      Object.defineProperty(fitEl, 'clientWidth', { value: 260, configurable: true })
      Object.defineProperty(card, 'offsetHeight', { value: 400, configurable: true })
      await waitFor(() => expect(roCallback).not.toBeNull())
      act(() => { roCallback!() })
      expect(scaleWrap.style.transform).toBe('scale(0.5)')
      // The spacer takes the scaled height so no dead gap is left below.
      expect(fitEl.style.height).toBe('200px')
      // The card node itself keeps the full export width.
      expect(card.style.width).toBe('520px')
    } finally {
      w.ResizeObserver = original
    }
  })

  it('flags the caption count once it passes the X limit', async () => {
    await renderModal()
    fireEvent.change(screen.getByRole('textbox', { name: 'Post text' }), { target: { value: 'x'.repeat(300) } })
    const counter = screen.getByText(/300 \/ 280/)
    expect(counter.className).toContain('text-danger')
  })

  it('exports at 2x and downloads on the download action', async () => {
    await renderModal()
    fireEvent.click(screen.getByTestId('share-download'))
    await waitFor(() => expect(URL.createObjectURL).toHaveBeenCalled())
    expect(toBlobMock).toHaveBeenCalledWith(expect.anything(), expect.objectContaining({ pixelRatio: 2 }))
  })

  it('in an Android in-app browser downloads from a gateway URL, and reports a failed hand-off', async () => {
    vi.spyOn(navigator, 'userAgent', 'get').mockReturnValue(
      'Mozilla/5.0 (Linux; Android 14; Pixel 8 Build/AP2A; wv) AppleWebKit/537.36 (KHTML, like Gecko) Version/4.0 Chrome/126.0 Mobile Safari/537.36',
    )
    toBlobMock.mockResolvedValue(new Blob([new Uint8Array([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a])], { type: 'image/png' }))
    const { api } = await import('../../../api/client')
    const handOff = vi.spyOn(api, 'artifactDownloadUrl').mockResolvedValueOnce({ url: '/api/artifact-downloads/s' })
    const hrefs: string[] = []
    vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(function click(this: HTMLAnchorElement) {
      hrefs.push(this.getAttribute('href') ?? '')
    })
    await renderModal()
    fireEvent.click(screen.getByTestId('share-download'))
    // Behind saveBlob's dynamic import of the API client, so an explicit ceiling.
    const handOffTimeout = { timeout: 5000 }
    await waitFor(() => expect(hrefs).toEqual(['/api/artifact-downloads/s']), handOffTimeout)
    expect(handOff.mock.calls[0][1]).toBe('image/png')
    expect(URL.createObjectURL).not.toHaveBeenCalled()

    // The link click lands before the handler's `finally` re-enables the button.
    handOff.mockRejectedValueOnce(new Error('offline'))
    await clickWhenEnabled('share-download')
    await waitFor(() => expect(screen.getByText(/render the share card/i)).toBeInTheDocument(), handOffTimeout)
    expect(hrefs).toHaveLength(1)
  })

  it('reports success when the clipboard write goes through', async () => {
    vi.stubGlobal('ClipboardItem', class { constructor(_items: unknown) {} })
    const write = vi.fn().mockResolvedValue(undefined)
    stubClipboard({ write })
    await renderModal()
    fireEvent.click(screen.getByTestId('share-copy'))
    await waitFor(() => expect(screen.getByRole('status')).toHaveTextContent(/paste the image/i))
    expect(write).toHaveBeenCalled()
    expect(URL.createObjectURL).not.toHaveBeenCalled()
  })

  it('falls back to a download when the clipboard write is refused', async () => {
    // Firefox / denied permission: every ClipboardItem write rejects, so the
    // image must still reach the user as a file, never a dead button.
    vi.stubGlobal('ClipboardItem', class { constructor(_items: unknown) {} })
    const write = vi.fn().mockRejectedValue(new Error('NotAllowedError'))
    stubClipboard({ write })
    await renderModal()
    fireEvent.click(screen.getByTestId('share-copy'))
    // The download runs BEFORE setFeedback, whose render is a separate React
    // task: wait for the status it renders, not for the download.
    await waitFor(() => expect(screen.getByRole('status')).toHaveTextContent(/downloaded/i))
    expect(URL.createObjectURL).toHaveBeenCalled()
    expect(write).toHaveBeenCalledTimes(2) // multi-type item, then image-only retry
  })

  it('keeps the compose and its edits when policy withdraws sharing mid-dialog, and says why', async () => {
    // A centrally pushed policy can flip `capabilities.social_share` while this
    // dialog is open. Unmounting would destroy the user's edited caption with
    // no explanation; instead the actions are withdrawn and a notice names the
    // cause, while the text the user typed stays where they left it.
    const onClose = vi.fn()
    const view = render(
      <ShareMessageModal onClose={onClose} messageText="Triaged 47 issues overnight." shareEnabled />,
    )
    const caption = screen.getByRole('textbox', { name: 'Post text' }) as HTMLTextAreaElement
    fireEvent.change(caption, { target: { value: 'my carefully edited caption' } })
    // The card's text is editable too and vanishes on close just like the
    // caption; the salvage copy must carry that edit as well.
    const excerptBox = screen.getAllByRole('textbox', { name: /card text/i })[0]
    Object.defineProperty(excerptBox, 'innerText', { value: 'my edited card excerpt', configurable: true })
    fireEvent.input(excerptBox)
    expect(screen.queryByTestId('share-withdrawn')).toBeNull()
    await waitEnabled('share-x')

    view.rerender(
      <ShareMessageModal onClose={onClose} messageText="Triaged 47 issues overnight." shareEnabled={false} />,
    )
    expect(screen.getByTestId('share-withdrawn')).toHaveTextContent(/policy/i)
    // The notice's warn tint swallows a stock Btn's plain edge.
    expect(screen.getByTestId('share-copy-text')).toHaveClass('bg-bg-elevated', 'border-border-strong')
    expect(screen.getByTestId('share-copy-text')).not.toHaveClass('bg-transparent')
    expect(screen.getByTestId('share-copy-text')).not.toHaveClass('border-border')
    for (const id of ['share-download', 'share-copy', 'share-x', 'share-linkedin']) {
      expect(screen.getByTestId(id)).toBeDisabled()
    }
    // The edit survived the flip; nothing was silently discarded.
    expect((screen.getByRole('textbox', { name: 'Post text' }) as HTMLTextAreaElement).value)
      .toBe('my carefully edited caption')
    // One local salvage path stays: plain-text copy of everything the user
    // could have edited (no image, no third-party site), so Close never means
    // silent loss.
    const writeText = vi.fn().mockResolvedValue(undefined)
    stubClipboard({ writeText })
    fireEvent.click(screen.getByTestId('share-copy-text'))
    await waitFor(() => expect(writeText).toHaveBeenCalledWith('my carefully edited caption\n\nmy edited card excerpt'))
    // The user still decides when to leave.
    expect(onClose).not.toHaveBeenCalled()
  })

  it('says so and selects the caption when the withdrawn-state text copy is refused', async () => {
    // The notice points the user at this one button; on a host where the
    // clipboard refuses (plain HTTP) it must not look like success or sit
    // inert — it reports the failure and leaves the text selected so a
    // keyboard copy is the next keystroke.
    await renderModal({ shareEnabled: false })
    const caption = screen.getByRole('textbox', { name: 'Post text' }) as HTMLTextAreaElement
    fireEvent.change(caption, { target: { value: 'keep this' } })
    // No async Clipboard API, and the legacy fallback reports failure.
    stubClipboard(undefined)
    const execBefore = Object.getOwnPropertyDescriptor(document, 'execCommand')
    const execCommand = vi.fn(() => false)
    Object.defineProperty(document, 'execCommand', { value: execCommand, configurable: true })
    const select = vi.spyOn(caption, 'select')
    try {
      fireEvent.click(screen.getByTestId('share-copy-text'))
      // execCommand runs synchronously inside the click; the "failed" outcome
      // renders from setTextCopy after the awaited copy, in a separate React
      // task. Wait for what only that render produces.
      const unavailable = await screen.findByTestId('share-copy-text-unavailable')
      expect(execCommand).toHaveBeenCalledWith('copy')
      expect(screen.getByTestId('share-copy-text')).toHaveTextContent(/failed/i)
      expect(unavailable).toHaveTextContent(/clipboard is blocked.*Ctrl\+C/i)
      expect(select).toHaveBeenCalled()
      expect(caption.value).toBe('keep this')
    } finally {
      if (execBefore) Object.defineProperty(document, 'execCommand', execBefore)
      else delete (document as unknown as Record<string, unknown>).execCommand
    }
  })

  it('does not hand the caption to the third-party site when policy withdraws sharing mid-export', async () => {
    // The intent click pre-opens a blank tab, then awaits the export. If the
    // permission flips during that await, the navigation that carries the
    // caption off the machine must not happen, and the blank tab is closed.
    vi.stubGlobal('ClipboardItem', class { constructor(_items: unknown) {} })
    stubClipboard({ write: vi.fn().mockResolvedValue(undefined) })
    let releaseExport!: (b: Blob) => void
    toBlobMock.mockImplementationOnce(() => new Promise<Blob>(res => { releaseExport = res }))
    const tab = { opener: {} as unknown, location: { href: '' }, close: vi.fn() }
    vi.spyOn(window, 'open').mockReturnValue(tab as unknown as Window)
    const view = render(
      <ShareMessageModal onClose={() => {}} messageText="Triaged 47 issues overnight." shareEnabled />,
    )
    await clickWhenEnabled('share-x')
    // html-to-image is imported on demand, so the rasterizer is reached a tick
    // after the click; wait for the export to actually be in flight.
    await waitFor(() => expect(toBlobMock).toHaveBeenCalled())
    // Policy lands while the export is still in flight…
    view.rerender(
      <ShareMessageModal onClose={() => {}} messageText="Triaged 47 issues overnight." shareEnabled={false} />,
    )
    await act(async () => { releaseExport(new Blob(['png'], { type: 'image/png' })); await Promise.resolve() })
    await waitFor(() => expect(tab.close).toHaveBeenCalledTimes(1))
    // …so the pre-opened tab never receives the intent URL.
    expect(tab.location.href).toBe('')
  })

  it('draws only the sites the policy list permits', async () => {
    dashCfgMock.mockResolvedValue({ social_share_sites: ['linkedin'] })
    await renderModal()
    expect(await screen.findByTestId('share-linkedin')).toBeInTheDocument()
    expect(screen.queryByTestId('share-x')).toBeNull()
  })

  it('draws both site buttons disabled until the site list is read', async () => {
    let answer!: (cfg: Record<string, unknown>) => void
    dashCfgMock.mockReturnValue(new Promise((res) => { answer = res }))
    render(<ShareMessageModal onClose={() => {}} messageText="Triaged 47 issues." shareEnabled />)
    expect(screen.getByTestId('share-x')).toBeDisabled()
    expect(screen.getByTestId('share-linkedin')).toBeDisabled()
    await act(async () => { answer({ social_share_sites: ['x', 'linkedin'] }) })
    expect(screen.getByTestId('share-x')).not.toBeDisabled()
  })

  it('offers no site when the config read fails, and says why', async () => {
    dashCfgMock.mockRejectedValue(new Error('offline'))
    await renderModal()
    expect(await screen.findByTestId('share-sites-error')).toHaveTextContent(/sites you may share to/i)
    expect(screen.queryByTestId('share-x')).toBeNull()
    expect(screen.queryByTestId('share-linkedin')).toBeNull()
    // The local actions do not depend on the site list.
    expect(screen.getByTestId('share-download')).not.toBeDisabled()
  })

  it('reads the site list again on Retry and draws the sites it returns', async () => {
    dashCfgMock.mockRejectedValueOnce(new Error('offline'))
    await renderModal()
    const retry = await screen.findByTestId('share-sites-retry')
    expect(dashCfgMock).toHaveBeenCalledTimes(1)
    fireEvent.click(retry)
    expect(await screen.findByTestId('share-x')).toBeInTheDocument()
    expect(dashCfgMock).toHaveBeenCalledTimes(2)
    expect(screen.queryByTestId('share-sites-error')).toBeNull()
    expect(screen.queryByTestId('share-sites-retry')).toBeNull()
  })

  it('keeps Retry on the page after the site-list notice is closed', async () => {
    dashCfgMock.mockRejectedValueOnce(new Error('offline'))
    await renderModal()
    const notice = await screen.findByTestId('share-sites-error')
    fireEvent.click(within(notice).getByRole('button', { name: 'Dismiss' }))
    expect(screen.queryByTestId('share-sites-error')).toBeNull()
    // Same shape as its neighbours in the action grid: an icon before the label.
    expect(screen.getByTestId('share-sites-retry').querySelector('svg')).not.toBeNull()
    // Away from the notice, a bare "Retry" would not say what it retries.
    expect(screen.getByTestId('share-sites-retry')).toHaveTextContent('Retry loading sites')
    fireEvent.click(screen.getByTestId('share-sites-retry'))
    expect(await screen.findByTestId('share-x')).toBeInTheDocument()
    expect(screen.getByTestId('share-linkedin')).toBeInTheDocument()
    expect(screen.queryByTestId('share-sites-retry')).toBeNull()
  })

  it('drops the site-list notice and both Retries when policy withdraws sharing after a failed read', async () => {
    dashCfgMock.mockRejectedValue(new Error('offline'))
    const view = render(<ShareMessageModal onClose={() => {}} messageText="Triaged 47 issues." shareEnabled />)
    expect(await screen.findByTestId('share-sites-error')).toBeInTheDocument()
    view.rerender(<ShareMessageModal onClose={() => {}} messageText="Triaged 47 issues." shareEnabled={false} />)
    await act(async () => { await dashCfgMock.mock.results.at(-1)?.value?.catch(() => {}) })
    expect(screen.queryByTestId('share-sites-error')).toBeNull()
    expect(screen.queryByTestId('share-sites-retry')).toBeNull()
    // The text the person wrote can still be copied out.
    expect(screen.getByTestId('share-copy-text')).toBeEnabled()
  })

  it('offers no button-row Retry when policy withdraws sharing after the notice was closed', async () => {
    dashCfgMock.mockRejectedValueOnce(new Error('offline'))
    const view = render(<ShareMessageModal onClose={() => {}} messageText="Triaged 47 issues." shareEnabled />)
    const notice = await screen.findByTestId('share-sites-error')
    fireEvent.click(within(notice).getByRole('button', { name: 'Dismiss' }))
    expect(screen.getByTestId('share-sites-retry')).toBeInTheDocument()
    // The withdrawal's own reread stays unanswered, so the closed notice stays closed.
    dashCfgMock.mockImplementationOnce(() => new Promise(() => {}))
    view.rerender(<ShareMessageModal onClose={() => {}} messageText="Triaged 47 issues." shareEnabled={false} />)
    expect(dashCfgMock).toHaveBeenCalledTimes(2)
    expect(screen.queryByTestId('share-sites-error')).toBeNull()
    expect(screen.queryByTestId('share-sites-retry')).toBeNull()
  })

  it('offers no Retry when the policy permits no site', async () => {
    dashCfgMock.mockResolvedValue({ social_share_sites: [] })
    await renderModal()
    expect(screen.queryByTestId('share-x')).toBeNull()
    expect(screen.queryByTestId('share-sites-error')).toBeNull()
    expect(screen.queryByTestId('share-sites-retry')).toBeNull()
  })

  it('re-reads the site list before navigating and stops when the site was withdrawn', async () => {
    vi.stubGlobal('ClipboardItem', class { constructor(_items: unknown) {} })
    stubClipboard({ write: vi.fn().mockResolvedValue(undefined) })
    const tab = { opener: {} as unknown, location: { href: '' }, close: vi.fn() }
    vi.spyOn(window, 'open').mockReturnValue(tab as unknown as Window)
    await renderModal()
    const x = await screen.findByTestId('share-x')
    dashCfgMock.mockResolvedValue({ social_share_sites: ['linkedin'] })
    fireEvent.click(x)
    await waitFor(() => expect(tab.close).toHaveBeenCalledTimes(1))
    expect(tab.location.href).toBe('')
    await waitFor(() => expect(screen.queryByTestId('share-x')).toBeNull())
  })
})
