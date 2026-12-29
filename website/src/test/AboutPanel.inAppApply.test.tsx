// In-app wheel update (arm + host-local approve) in Settings > About.
//
// Contract under test:
// - the Update button renders ONLY when the backend probed the managed-venv
//   shape (`update_can_arm`); managed_by alone must not summon it
// - clicking it POSTs /api/update/arm; a one-click answer (`status: "applying"`)
//   goes straight to the progress line, and an armed answer shows one line, the
//   approve command and Copy — and NEVER any nonce, countdown or intro
// - an arm refusal surfaces as an inline error, not a dead button
// - no installer fold-out on this path (decision entry "the update panel is one
//   line and one button per step")
import type { ReactNode } from 'react'
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, fireEvent, waitFor, cleanup, act, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { Provider } from 'react-redux'
import { store } from '../store'
import { sseStatus, setUpdateProgress } from '../store/dashboardSlice'
import { MemoryRouter } from 'react-router-dom'
import { AboutPanel, InAppUpdateFlow } from '../pages/settings/AboutPanel'
import { __resetErrorJournalForTests, consumeChatHandoff } from '../utils/errorReport'
import { newQueryClient } from '../api/queryClient'
import { i18nT } from '../i18n/t'

const BLANK_STATUS = {
  uptime: '1m', sessions: 0, messages: 0, cron_jobs: 0, subagents: 0, lessons: 0,
} as const

/** Status shape for a managed-venv install with a pending update. */
const ARMABLE_STATUS = {
  ...BLANK_STATUS,
  update_available: true,
  update_can_apply: false,
  update_can_arm: true,
  update_latest_version: '9.9.9',
  update_channel: 'insider',
  update_managed_by: 'kirocrew',
  update_command: 'curl -fsSL https://example.invalid/cli.sh | sh',
} as const

/** The gateway's `GET /api/update/arm` answer while an in-app (managed-venv) arm is live. */
const LIVE_ARM = {
  armed: true, managed_by: 'kirocrew', request_id: 'r1', version: '9.9.9',
  expires_in: 590, approve_command: 'kirocrew update approve',
} as const

/**
 * The text of the info button inside `el`, read the way a keyboard user reaches
 * it: focus the button, then read the tooltip it now names as its description.
 */
function infoTextIn(el: HTMLElement): string {
  const info = within(el).getByRole('button', { name: i18nT('components.infoTip.more_information') })
  fireEvent.focus(info)
  const tip = screen.getByRole('tooltip')
  expect(info).toHaveAttribute('aria-describedby', tip.id)
  const text = tip.textContent || ''
  fireEvent.blur(info)
  return text
}

function stubFetch(overrides: Record<string, unknown> = {}) {
  const json = (body: unknown) => ({
    ok: true,
    status: 200,
    json: async () => body,
    text: async () => JSON.stringify(body),
    headers: new Headers({ 'content-type': 'application/json' }),
  })
  const spy = vi.fn(async (input: unknown, init?: { method?: string }) => {
    const url = String(input)
    if (url.includes('/api/update/arm') && init?.method === 'POST') {
      if (overrides.armStaleRefusal) {
        // The refusal the pre-arm re-check produces when the offer is gone. `text`
        // must carry the JSON: the panel reads the structured `code` off the raw
        // body, so a stubbed empty body would exercise a path the gateway never
        // sends and quietly prove nothing.
        const body = JSON.stringify(overrides.armStaleRefusal === 'withdrawn'
          ? { error: 'This update is no longer offered', code: 'arm_offer_withdrawn' }
          : {
            error: "This update is no longer offered — you're already up to date",
            code: 'arm_no_longer_offered',
          })
        return {
          ok: false, status: 409,
          json: async () => JSON.parse(body),
          text: async () => body,
          headers: new Headers({ 'content-type': 'application/json' }),
        }
      }
      if (overrides.armFailed) {
        // A failure that is not about the offer, after the pre-arm re-check has
        // already refreshed the cached verdict to a newer version.
        const body = JSON.stringify({ error: 'could not record the pending update request: disk full', code: 'arm_failed' })
        return {
          ok: false, status: 500,
          json: async () => JSON.parse(body),
          text: async () => body,
          headers: new Headers({ 'content-type': 'application/json' }),
        }
      }
      if (overrides.armError) {
        return {
          ok: false, status: 409,
          json: async () => ({ error: 'no update-available verdict', code: 'arm_no_verdict' }),
          text: async () => '',
          headers: new Headers({ 'content-type': 'application/json' }),
        }
      }
      if (overrides.armRefusal) {
        // Any coded refusal, with the gateway's English `error` beside the code.
        const { status = 409, ...refusal } = overrides.armRefusal as { status?: number; code: string; error: string }
        const body = JSON.stringify(refusal)
        return {
          ok: false, status,
          json: async () => JSON.parse(body),
          text: async () => body,
          headers: new Headers({ 'content-type': 'application/json' }),
        }
      }
      return json({
        ok: true, armed: true, request_id: 'r1',
        // The gateway arms whatever its own re-check found, which is not
        // necessarily the version the panel offered — see the stale-verdict
        // test below.
        version: (overrides.armVersion as string) ?? '9.9.9',
        version_display: (overrides.armVersionDisplay as string) ?? '9.9.9',
        expires_in: 600, approve_command: 'kirocrew update approve',
      })
    }
    if (url.includes('/api/update/arm')) {
      if (overrides.armStatus) return json((overrides.armStatus as () => unknown)())
      return json({ armed: true, request_id: 'r1', version: '9.9.9', expires_in: 590, approve_command: 'kirocrew update approve' })
    }
    if (url.includes('/api/update/check')) return json({})
    if (url.includes('/api/changelog')) return json({ content: '' })
    return json({})
  })
  vi.stubGlobal('fetch', spy)
  return spy
}

function mountWeb() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(
    <Provider store={store}>
      <QueryClientProvider client={qc}>
        <MemoryRouter>
          <AboutPanel />
        </MemoryRouter>
      </QueryClientProvider>
    </Provider>,
  )
}

/** Moves the fake clock inside act(): the armed countdown ticks every second and the poll every five. */
const advance = (ms: number) => act(async () => { await vi.advanceTimersByTimeAsync(ms) })

describe('AboutPanel in-app update (arm + approve)', () => {
  beforeEach(() => {
    delete (window as unknown as { updateAPI?: unknown }).updateAPI
  })
  afterEach(() => {
    cleanup()
    vi.unstubAllGlobals()
    // A faked test that times out never reaches its own `finally`; restore
    // here so its fake clock cannot leak into the next test in the fork.
    vi.useRealTimers()
    store.dispatch(sseStatus({ ...BLANK_STATUS } as never))
    // The store is shared: an install's progress left by one test reads as an
    // install still running in the next.
    store.dispatch(setUpdateProgress(null))
  })

  it('renders the Update button for an armable install and arms on click', async () => {
    const spy = stubFetch()
    store.dispatch(sseStatus({ ...ARMABLE_STATUS } as never))
    mountWeb()

    const flow = await screen.findByTestId('in-app-update')
    expect(flow).toBeTruthy()
    const btn = screen.getByRole('button', { name: /update to v9\.9\.9/i })
    expect(btn).toBe(screen.getByTestId('in-app-update-action'))
    fireEvent.click(btn)

    const armed = await screen.findByTestId('in-app-update-armed')
    expect(armed).toBeTruthy()
    const armedAction = screen.getByTestId('in-app-update-action')
    expect(armedAction).toBe(btn)
    expect(armedAction).toHaveTextContent(/copy command/i)
    expect(armed).toHaveTextContent(/gateway host/i)
    expect(screen.getByTestId('approve-command').textContent).toContain('kirocrew update approve')
    // One short line; what the command installs, and why it takes the host, is
    // in the info button beside it. No countdown, no waiting note.
    const armedLine = screen.getByTestId('armed-version')
    expect(armedLine.textContent).toBe('To install v9.9.9, run this on the gateway host.')
    // The info button holds only why it takes the host.
    expect(infoTextIn(armedLine)).toBe(i18nT('pages.settings.aboutPanel.armed_why_host'))
    expect(screen.queryByTestId('arm-countdown')).toBeNull()
    expect(armed.querySelectorAll('p')).toHaveLength(1)
    // The arm POST went out; nothing in the DOM carries a nonce-shaped secret.
    const armPost = spy.mock.calls.find(
      c => String(c[0]).includes('/api/update/arm') && (c[1] as { method?: string })?.method === 'POST',
    )
    expect(armPost).toBeTruthy()
    // The click names the version its button offered: the gateway reads it to
    // tell an upgrade click from a channel-move click.
    expect(JSON.parse(String((armPost![1] as { body?: unknown }).body))).toEqual({ offered: '9.9.9' })
    expect(document.body.innerHTML).not.toMatch(/[0-9a-f]{64}/)
  })

  it('arms the exact promoted stamp on stable, never a folded display version', async () => {
    // A promoted stable candidate's own update_latest_version still carries
    // its insider/rc stamp (promotion never re-stamps the bytes). The In-App
    // Update flow's version prop, and the arm POST it sends, must be that raw
    // stamp -- the shadow-venv apply step later compares it byte-for-byte
    // against the installed build's own never-folded __version__. Arming a
    // cosmetically-folded "0.4.0" instead of "0.4.0rc14" would make apply
    // fail on the stable channel every time.
    const spy = stubFetch()
    store.dispatch(sseStatus({
      ...ARMABLE_STATUS,
      update_latest_version: '0.4.0rc14',
      update_channel: 'stable',
    } as never))
    mountWeb()

    const btn = await screen.findByRole('button', { name: /update to v0\.4\.0rc14/i })
    fireEvent.click(btn)

    await screen.findByTestId('in-app-update-armed')
    const armPost = spy.mock.calls.find(
      c => String(c[0]).includes('/api/update/arm') && (c[1] as { method?: string })?.method === 'POST',
    )
    expect(armPost).toBeTruthy()
  })

  it('names the version the gateway ACTUALLY armed, not the stale one the button offered', async () => {
    // The panel's offer comes from a verdict refreshed every 12 hours, while the
    // arm re-checks the feed so the approval installs the NEWEST build. When a
    // newer release published in between, the two disagree — and the one that
    // installs is the armed one, so that is the one the armed line names.
    stubFetch({ armVersion: '9.9.10', armVersionDisplay: '9.9.10' })
    store.dispatch(sseStatus({ ...ARMABLE_STATUS } as never))
    mountWeb()

    fireEvent.click(await screen.findByRole('button', { name: /update to v9\.9\.9/i }))

    await screen.findByTestId('in-app-update-armed')
    const line = screen.getByTestId('armed-version').textContent
    expect(line).toMatch(/9\.9\.10/)
    expect(line).not.toMatch(/9\.9\.9(?!\d)/)
  })

  it('keeps naming the armed version when the status frame catches up to it', async () => {
    stubFetch({ armVersion: '9.9.10', armVersionDisplay: '9.9.10' })
    store.dispatch(sseStatus({ ...ARMABLE_STATUS } as never))
    mountWeb()

    fireEvent.click(await screen.findByRole('button', { name: /update to v9\.9\.9/i }))
    await screen.findByTestId('in-app-update-armed')

    await act(async () => {
      store.dispatch(sseStatus({ ...ARMABLE_STATUS, update_latest_version: '9.9.10' } as never))
    })

    expect(screen.getByTestId('armed-version').textContent).toMatch(/9\.9\.10/)
  })

  it('names the offered version for a gateway that predates the armed-version field', async () => {
    stubFetch({ armVersionDisplay: '' })
    store.dispatch(sseStatus({ ...ARMABLE_STATUS } as never))
    mountWeb()

    fireEvent.click(await screen.findByRole('button', { name: /update to v9\.9\.9/i }))

    await screen.findByTestId('in-app-update-armed')
    expect(screen.getByTestId('armed-version').textContent).toMatch(/9\.9\.9/)
  })

  it('a channel move names the version it switches to on the visible line', async () => {
    stubFetch()
    store.dispatch(sseStatus({ ...ARMABLE_STATUS } as never))
    render(withProviders(newQueryClient(), <InAppUpdateFlow version="9.9.9" isChannelMove />))
    fireEvent.click(await screen.findByRole('button', { name: /switch to v9\.9\.9/i }))
    const line = await screen.findByTestId('armed-version')
    expect(line.textContent).toBe('To switch to v9.9.9, run this on the gateway host.')
    expect(infoTextIn(line)).toBe(i18nT('pages.settings.aboutPanel.armed_why_host'))
  })

  describe('one click installs a same-channel release', () => {
    const oneClick = (answer: Record<string, unknown>) => {
      const spy = stubFetch()
      spy.mockImplementation(async (input: unknown, init?: { method?: string }) => {
        const url = String(input)
        const body = url.includes('/api/update/arm') && init?.method === 'POST'
          ? answer
          : url.includes('/api/update/arm') ? { armed: false } : {}
        return {
          ok: true, status: 200, json: async () => body, text: async () => JSON.stringify(body),
          headers: new Headers({ 'content-type': 'application/json' }),
        }
      })
      return spy
    }

    it('goes from the button straight to one progress line, with no command to run', async () => {
      oneClick({ ok: true, status: 'applying', version: '9.9.9', version_display: '9.9.9' })
      store.dispatch(sseStatus({ ...ARMABLE_STATUS } as never))
      mountWeb()

      fireEvent.click(await screen.findByRole('button', { name: /update to v9\.9\.9/i }))

      const applying = await screen.findByTestId('in-app-update-applying')
      expect(screen.getByTestId('apply-progress').textContent).toMatch(/installing v9\.9\.9/i)
      expect(screen.queryByTestId('approve-command')).toBeNull()
      expect(screen.queryByTestId('in-app-update-action')).toBeNull()
      // Its only control is the info button, which says what happens next.
      const controls = within(applying).queryAllByRole('button')
      expect(controls).toHaveLength(1)
      expect(controls[0]).toHaveAccessibleName(i18nT('components.infoTip.more_information'))
      expect(infoTextIn(applying)).toBe(i18nT('pages.settings.aboutPanel.applying_restart_note'))
      // The install's frames keep the one line.
      act(() => {
        store.dispatch(setUpdateProgress({ step: 'building', detail: 'Building the new environment…' } as never))
      })
      expect(screen.getByTestId('apply-progress').textContent).toBe('Installing v9.9.9…')
      expect(applying.querySelectorAll('p')).toHaveLength(1)
      // The card's "is available" line stands down for the installing step.
      expect(screen.queryByText(/is available/i)).toBeNull()
    })

    it('ends on one "Restart to use vX" button once the install is staged', async () => {
      oneClick({ ok: true, status: 'applying', version: '9.9.9', version_display: '9.9.9' })
      store.dispatch(sseStatus({ ...ARMABLE_STATUS } as never))
      mountWeb()

      fireEvent.click(await screen.findByRole('button', { name: /update to v9\.9\.9/i }))
      await screen.findByTestId('in-app-update-applying')
      act(() => {
        store.dispatch(setUpdateProgress({ step: 'done', detail: 'v9.9.9 installed. Restart to use it.' } as never))
      })
      await waitFor(() => expect(screen.getByTestId('in-app-update-done')).toBeTruthy())
      act(() => {
        store.dispatch(sseStatus({
          ...ARMABLE_STATUS, update_restart_ready: true,
          update_restart_ready_version: '9.9.9', update_restart_ready_reason: 'staged',
        } as never))
      })
      const installed = await screen.findByTestId('in-app-update-installed')
      // No line: the one button names the version.
      expect(installed.querySelector('p')).toBeNull()
      expect(within(installed).getAllByRole('button')).toHaveLength(1)
      expect(screen.getByTestId('gateway-restart-installed')).toHaveTextContent('Restart to use v9.9.9')
    })

    it('shows a failed one-click install with its reason and a retry', async () => {
      oneClick({ ok: true, status: 'applying', version: '9.9.9', version_display: '9.9.9' })
      store.dispatch(sseStatus({ ...ARMABLE_STATUS } as never))
      mountWeb()

      fireEvent.click(await screen.findByRole('button', { name: /update to v9\.9\.9/i }))
      await screen.findByTestId('in-app-update-applying')
      act(() => {
        store.dispatch(setUpdateProgress({ step: 'failed', detail: 'wheel SHA-256 mismatch' } as never))
      })
      const failed = await screen.findByTestId('in-app-update-failed')
      expect(failed.textContent).toContain('wheel SHA-256 mismatch')
      expect(screen.getByRole('button', { name: /try again/i })).toBeTruthy()
    })

    it('clears an earlier attempt\'s failure before the click, so its first frame is not lost', async () => {
      oneClick({ ok: true, status: 'applying', version: '9.9.9', version_display: '9.9.9' })
      store.dispatch(setUpdateProgress({ step: 'failed', detail: 'an earlier failure' } as never))
      store.dispatch(sseStatus({ ...ARMABLE_STATUS } as never))
      mountWeb()

      fireEvent.click(await screen.findByRole('button', { name: /update to v9\.9\.9/i }))
      await screen.findByTestId('in-app-update-applying')
      expect(screen.queryByText(/an earlier failure/)).toBeNull()
    })

    it('treats an answer armed for the next start as done, not as an approval to wait for', async () => {
      oneClick({ ok: true, status: 'armed', armed: true, version: '9.9.9' })
      store.dispatch(sseStatus({ ...ARMABLE_STATUS } as never))
      mountWeb()

      fireEvent.click(await screen.findByRole('button', { name: /update to v9\.9\.9/i }))
      await waitFor(() => expect(screen.getByTestId('in-app-update-done')).toBeTruthy())
      expect(screen.queryByTestId('approve-command')).toBeNull()
      expect(screen.queryByTestId('arm-error')?.textContent || '').toBe('')
    })

    it('words a source-pin refusal of the click as a policy-managed host', async () => {
      stubFetch({ armRefusal: { status: 403, code: 'arm_blocked_by_policy', error: 'source not allowed' } })
      store.dispatch(sseStatus({ ...ARMABLE_STATUS } as never))
      mountWeb()

      fireEvent.click(await screen.findByRole('button', { name: /update to v9\.9\.9/i }))
      const err = await screen.findByTestId('arm-error')
      expect(err.textContent).toMatch(/managed by/i)
    })
  })

  it('does not render the flow when the backend did not probe the shape', async () => {
    stubFetch()
    store.dispatch(sseStatus({
      ...ARMABLE_STATUS,
      update_can_arm: false,
    } as never))
    mountWeb()

    // The manual instructions render instead.
    const manual = await screen.findByTestId('manual-update-instructions')
    expect(manual).toBeTruthy()
    expect(screen.queryByTestId('in-app-update')).toBeNull()
  })

  it('stops offering an update the gateway just refused as gone', async () => {
    // The pre-arm re-check is what discovers the offer is stale, so the refusal is
    // a FRESHER fact than the status frame that produced the button. Leaving the
    // button up means the panel says "you're already up to date" directly beneath
    // an action to install an update — a blind reader shown that state could not
    // tell which statement to believe, and the button is the dangerous half,
    // because clicking it can only fail the same way again.
    stubFetch({ armStaleRefusal: true })
    store.dispatch(sseStatus({ ...ARMABLE_STATUS } as never))
    mountWeb()

    fireEvent.click(await screen.findByRole('button', { name: /update to v9\.9\.9/i }))

    const err = await screen.findByTestId('arm-error')
    expect(err.textContent).toMatch(/no longer offered/i)
    // The contradiction is gone: no action to install what does not exist.
    expect(screen.queryByRole('button', { name: /update to v9\.9\.9/i })).toBeNull()
  })

  it('does not claim "already up to date" when the clicked upgrade became a downgrade', async () => {
    // The lane was rolled back below the running build: the clicked offer is gone,
    // but the next status frame offers a channel move, so the refusal names only
    // the withdrawal.
    stubFetch({ armStaleRefusal: 'withdrawn' })
    store.dispatch(sseStatus({ ...ARMABLE_STATUS } as never))
    mountWeb()

    fireEvent.click(await screen.findByRole('button', { name: /update to v9\.9\.9/i }))

    const err = await screen.findByTestId('arm-error')
    expect(err.textContent).toMatch(/no longer offered/i)
    expect(err.textContent).not.toMatch(/up to date/i)
    expect(screen.queryByRole('button', { name: /update to v9\.9\.9/i })).toBeNull()

    // The next status frame carries the channel move the notice announces: the
    // notice stays to explain why the offer changed, and the new offer appears.
    await act(async () => {
      store.dispatch(sseStatus({
        ...ARMABLE_STATUS,
        update_available: false,
        update_channel_move_pending: true,
        update_latest_version: '9.9.6',
      } as never))
    })
    expect(screen.getByTestId('arm-error').textContent).toMatch(/no longer offered/i)
    expect(screen.getByRole('button', { name: /switch to v9\.9\.6/i })).toBeTruthy()
  })

  it('a new offer retires the "no longer offered" notice', async () => {
    stubFetch({ armStaleRefusal: true })
    store.dispatch(sseStatus({ ...ARMABLE_STATUS } as never))
    mountWeb()

    fireEvent.click(await screen.findByRole('button', { name: /update to v9\.9\.9/i }))
    expect((await screen.findByTestId('arm-error')).textContent).toMatch(/no longer offered/i)

    // A newer release ships: the notice would contradict the button now offering it.
    await act(async () => {
      store.dispatch(sseStatus({ ...ARMABLE_STATUS, update_latest_version: '9.9.10' } as never))
    })
    expect(screen.queryByTestId('arm-error')).toBeNull()
    expect(screen.getByRole('button', { name: /update to v9\.9\.10/i })).toBeTruthy()
  })

  it('keeps a failed arm\'s reason when its own re-check moves the offered version', async () => {
    // The arm re-checks before it fails, so the next status frame offers the
    // version that re-check found. The failure is not about the offer, and
    // erasing it would leave a new button with no word on why the click failed.
    stubFetch({ armFailed: true })
    store.dispatch(sseStatus({ ...ARMABLE_STATUS } as never))
    mountWeb()

    fireEvent.click(await screen.findByRole('button', { name: /update to v9\.9\.9/i }))
    expect((await screen.findByTestId('arm-error')).textContent).toMatch(/couldn't prepare the update/i)

    await act(async () => {
      store.dispatch(sseStatus({ ...ARMABLE_STATUS, update_latest_version: '9.9.10' } as never))
    })
    expect(screen.getByTestId('arm-error').textContent).toMatch(/couldn't prepare the update/i)
    expect(screen.getByRole('button', { name: /update to v9\.9\.10/i })).toBeTruthy()
  })

  it('keeps the offer up when the arm\'s own re-check failed, so the click can be retried', async () => {
    // A failed re-check says nothing about the offer: it is not void, and trying
    // again is the remedy, so the button must stay.
    stubFetch({
      armRefusal: { code: 'arm_check_failed', error: 'the update check failed, so nothing was armed — try again' },
    })
    store.dispatch(sseStatus({ ...ARMABLE_STATUS } as never))
    mountWeb()

    fireEvent.click(await screen.findByRole('button', { name: /update to v9\.9\.9/i }))
    const err = await screen.findByTestId('arm-error')
    expect(err.textContent).toMatch(/couldn't check for the latest version/i)
    // The remedy names the button by its own label, so the notice above it does
    // not read as "this button fails".
    expect(err.textContent).toContain('“Update to v9.9.9”')
    expect(err.textContent).not.toMatch(/run a check first|nothing was armed/i)
    expect(screen.getByRole('button', { name: /update to v9\.9\.9/i })).not.toBeDisabled()
  })

  it('words an arm made before the first update check finished as a retry, not the gateway sentence', async () => {
    stubFetch({
      armRefusal: {
        code: 'update_check_pending',
        error: 'The update check has not finished, so nothing was armed: try again',
      },
    })
    store.dispatch(sseStatus({ ...ARMABLE_STATUS } as never))
    mountWeb()

    fireEvent.click(await screen.findByRole('button', { name: /update to v9\.9\.9/i }))
    const err = await screen.findByTestId('arm-error')
    expect(err.textContent).toMatch(/couldn't check for the latest version/i)
    expect(err.textContent).toContain('“Update to v9.9.9”')
    expect(err.textContent).not.toMatch(/nothing was armed/i)
    expect(screen.getByRole('button', { name: /update to v9\.9\.9/i })).not.toBeDisabled()
  })

  for (const [code, line] of [
    ['arm_no_verdict', /no update is ready to install/i],
    ['arm_below_min_version', /older than the minimum version/i],
    ['arm_policy_managed', /managed by an operator-defined update policy/i],
    ['arm_wrong_shape', /works only for the cli\.sh install/i],
  ] as const) {
    it(`words the ${code} refusal from the catalog, not the gateway's English`, async () => {
      stubFetch({ armRefusal: { code, error: 'GATEWAY ENGLISH DETAIL' } })
      store.dispatch(sseStatus({ ...ARMABLE_STATUS } as never))
      mountWeb()

      fireEvent.click(await screen.findByRole('button', { name: /update to v9\.9\.9/i }))
      const err = await screen.findByTestId('arm-error')
      expect(err.textContent).toMatch(line)
      expect(err.textContent).not.toMatch(/GATEWAY ENGLISH DETAIL/)
    })
  }

  it('hands the agent the gateway\'s report for a refusal worded from the catalog', async () => {
    // The transport files the report under the gateway's message, which the
    // notice no longer shows, so the notice must carry the report itself.
    __resetErrorJournalForTests()
    stubFetch({ armFailed: true })
    store.dispatch(sseStatus({ ...ARMABLE_STATUS } as never))
    mountWeb()

    fireEvent.click(await screen.findByRole('button', { name: /update to v9\.9\.9/i }))
    const err = await screen.findByTestId('arm-error')
    expect(err.textContent).not.toMatch(/disk full/)
    fireEvent.click(within(err).getByRole('button', { name: 'Ask the agent' }))
    const prompt = consumeChatHandoff() ?? ''
    expect(prompt).toContain('HTTP 500')
    expect(prompt).toContain('arm_failed')
    expect(prompt).toContain('disk full')
  })

  it('shows the gateway\'s own message for a refusal code this bundle does not know', async () => {
    stubFetch({ armRefusal: { code: 'arm_some_future_refusal', error: 'a newer gateway explains itself' } })
    store.dispatch(sseStatus({ ...ARMABLE_STATUS } as never))
    mountWeb()

    fireEvent.click(await screen.findByRole('button', { name: /update to v9\.9\.9/i }))
    expect((await screen.findByTestId('arm-error')).textContent).toMatch(/a newer gateway explains itself/)
  })

  it('surfaces an arm refusal inline', async () => {
    stubFetch({ armError: true })
    store.dispatch(sseStatus({ ...ARMABLE_STATUS } as never))
    mountWeb()

    fireEvent.click(await screen.findByRole('button', { name: /update to v9\.9\.9/i }))
    const err = await screen.findByTestId('arm-error')
    expect(err.textContent).toMatch(/verdict|refused|failed|409/i)
    // Still un-armed: the button stays available for a retry. A refusal that is NOT
    // "the offer is gone" is worth retrying, so this is the opposite of the case
    // above and the two must not converge.
    expect(screen.queryByTestId('in-app-update-armed')).toBeNull()
    expect(screen.getByRole('button', { name: /update to v9\.9\.9/i })).toBeTruthy()
  })

  it('narrates applying after the approval consumes the request', async () => {
    // shouldAdvanceTime keeps RTL waitFor/findBy live under fake timers;
    // without it every await inside testing-library stalls to its timeout.
    vi.useFakeTimers({ shouldAdvanceTime: true })
    try {
      // armStatus answers armed:false — the approval landed in a terminal.
      const spy = stubFetch()
      spy.mockImplementation(async (input: unknown, init?: { method?: string }) => {
        const url = String(input)
        if (url.includes('/api/update/arm') && init?.method === 'POST') {
          return {
            ok: true, status: 200,
            json: async () => ({ ok: true, armed: true, request_id: 'r1', version: '9.9.9', expires_in: 600, approve_command: 'kirocrew update approve' }),
            text: async () => '', headers: new Headers({ 'content-type': 'application/json' }),
          }
        }
        if (url.includes('/api/update/arm')) {
          return {
            ok: true, status: 200,
            json: async () => ({ armed: false }),
            text: async () => '', headers: new Headers({ 'content-type': 'application/json' }),
          }
        }
        return {
          ok: true, status: 200, json: async () => ({}), text: async () => '',
          headers: new Headers({ 'content-type': 'application/json' }),
        }
      })
      store.dispatch(sseStatus({ ...ARMABLE_STATUS } as never))
      mountWeb()
      fireEvent.click(await screen.findByRole('button', { name: /update to v9\.9\.9/i }))
      await screen.findByTestId('in-app-update-armed')
      // Let the 5s liveness poll fire; the state flip lands on the poll's
      // own microtask, so wait for the rerender rather than asserting inline.
      await advance(5100)
      await waitFor(() => expect(screen.getByTestId('in-app-update-applying')).toBeTruthy())
      // A progress push renders inline.
      act(() => { store.dispatch(setUpdateProgress({ step: 'building', detail: 'Building the new environment…' } as never)) })
      await waitFor(() => expect(screen.getByTestId('apply-progress').textContent).toContain('Installing v9.9.9'))
      // A failed push pins the failure with a retry — never a silent reset.
      act(() => { store.dispatch(setUpdateProgress({ step: 'failed', detail: 'wheel SHA-256 mismatch' } as never)) })
      const failed = await screen.findByTestId('in-app-update-failed')
      expect(failed.textContent).toContain('wheel SHA-256 mismatch')
      expect(screen.getByRole('button', { name: /try again/i })).toBeTruthy()
    } finally {
      vi.useRealTimers()
    }
  })

  it('shows a staged install as done, not as an update that ended without starting', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    try {
      const spy = stubFetch()
      spy.mockImplementation(async (input: unknown, init?: { method?: string }) => {
        const url = String(input)
        const reply = (body: unknown) => ({
          ok: true, status: 200,
          json: async () => body, text: async () => '',
          headers: new Headers({ 'content-type': 'application/json' }),
        })
        if (url.includes('/api/update/arm') && init?.method === 'POST') {
          return reply({ ok: true, armed: true, request_id: 'r1', version: '9.9.9', expires_in: 600, approve_command: 'kirocrew update approve' })
        }
        if (url.includes('/api/update/arm')) return reply({ armed: false })
        return reply({})
      })
      store.dispatch(sseStatus({ ...ARMABLE_STATUS } as never))
      mountWeb()
      fireEvent.click(await screen.findByRole('button', { name: /update to v9\.9\.9/i }))
      await screen.findByTestId('in-app-update-armed')
      await advance(5100)
      await waitFor(() => expect(screen.getByTestId('in-app-update-applying')).toBeTruthy())
      act(() => { store.dispatch(setUpdateProgress({ step: 'building', detail: 'Building the new environment…' } as never)) })
      // The gateway's staged success: the new version is installed beside the
      // running one and starts at the next restart.
      act(() => { store.dispatch(setUpdateProgress({ step: 'done', detail: 'v9.9.9 installed. Restart to use it.' } as never)) })
      // Until the next status push, the flow offers nothing to click.
      await waitFor(() => expect(screen.getByTestId('in-app-update-done')).toBeTruthy())
      expect(screen.queryByTestId('in-app-update-action')).toBeNull()
      // The gateway's next status push carries the staged install.
      act(() => {
        store.dispatch(sseStatus({
          ...ARMABLE_STATUS, update_restart_ready: true,
          update_restart_ready_version: '9.9.9', update_restart_ready_reason: 'staged',
        } as never))
      })
      // The status-driven card takes over: Restart, and no Update to offer again.
      await waitFor(() => expect(screen.getByTestId('in-app-update-installed')).toBeTruthy())
      expect(screen.queryByTestId('in-app-update-action')).toBeNull()
      // Past the grace window that used to turn a silent apply into "ended".
      await advance(60_000)
      expect(screen.queryByTestId('arm-ended-note')).toBeNull()
      expect(screen.getByTestId('gateway-restart-installed')).toBeTruthy()
    } finally {
      vi.useRealTimers()
    }
  })

  describe('done follows the status frame', () => {
    const approveAndApply = async () => {
      const spy = stubFetch()
      spy.mockImplementation(async (input: unknown, init?: { method?: string }) => {
        const url = String(input)
        const reply = (body: unknown) => ({
          ok: true, status: 200,
          json: async () => body, text: async () => '',
          headers: new Headers({ 'content-type': 'application/json' }),
        })
        if (url.includes('/api/update/arm') && init?.method === 'POST') {
          return reply({ ok: true, armed: true, request_id: 'r1', version: '9.9.9', expires_in: 600, approve_command: 'kirocrew update approve' })
        }
        if (url.includes('/api/update/arm')) return reply({ armed: false })
        return reply({})
      })
      store.dispatch(sseStatus({ ...ARMABLE_STATUS } as never))
      mountWeb()
      fireEvent.click(await screen.findByTestId('in-app-update-action'))
      await screen.findByTestId('in-app-update-armed')
      await advance(5100)
      await waitFor(() => expect(screen.getByTestId('in-app-update-applying')).toBeTruthy())
    }

    it('offers Restart, not Update, for an approval armed for the next start, until the arm is cancelled', async () => {
      vi.useFakeTimers({ shouldAdvanceTime: true })
      try {
        await approveAndApply()
        // A gateway that relaunches before applying arms the update for the next
        // start and pushes `done`; the next frame names the arm, never an install.
        act(() => { store.dispatch(setUpdateProgress({ step: 'done', detail: 'armed' } as never)) })
        await waitFor(() => expect(screen.getByTestId('in-app-update-done')).toBeTruthy())
        act(() => { store.dispatch(sseStatus({ ...ARMABLE_STATUS, update_armed_version: '9.9.9' } as never)) })
        await waitFor(() => expect(screen.getByTestId('gateway-restart-armed')).toBeTruthy())
        expect(screen.queryByTestId('in-app-update-action')).toBeNull()
        expect(screen.getByTestId('about-update-armed-restart')).toBeTruthy()
        // The person cancels the arm: the next frame carries no arm and no install.
        act(() => { store.dispatch(sseStatus({ ...ARMABLE_STATUS } as never)) })
        await waitFor(() => expect(screen.getByTestId('in-app-update')).toBeTruthy())
        expect(screen.getByTestId('in-app-update-action')).not.toBeDisabled()
        expect(screen.queryByTestId('gateway-restart-armed')).toBeNull()
      } finally {
        vi.useRealTimers()
      }
    })

    it.each(['armed', 'installed'] as const)('keeps done for a folded label when the raw version is %s', async waiting => {
      stubFetch({ armStatus: () => ({ armed: false }) })
      store.dispatch(sseStatus({ ...ARMABLE_STATUS } as never))
      const qc = newQueryClient()
      render(withProviders(qc, <InAppUpdateFlow version="0.4.0" rawVersion="0.4.0rc14" manualCommand="" />))
      fireEvent.click(await screen.findByTestId('in-app-update-action'))
      await screen.findByTestId('in-app-update-armed')
      act(() => { store.dispatch(setUpdateProgress({ step: 'done', detail: 'complete' } as never)) })
      await screen.findByTestId('in-app-update-done')
      act(() => {
        store.dispatch(sseStatus({
          ...ARMABLE_STATUS,
          update_latest_version: '0.4.0rc14',
          ...(waiting === 'armed'
            ? { update_armed_version: '0.4.0rc14' }
            : { update_restart_ready: true, update_restart_ready_version: '0.4.0rc14' }),
        } as never))
      })
      expect(screen.getByTestId('in-app-update-done')).toBeTruthy()
      expect(screen.queryByTestId('in-app-update')).toBeNull()
      expect(screen.queryByTestId('in-app-update-action')).toBeNull()
    })

    it('shows the new offer\'s Update when the old install finishes after the offer moved', async () => {
      vi.useFakeTimers({ shouldAdvanceTime: true })
      try {
        await approveAndApply()
        // A channel switch moves the offer while 9.9.9 is still installing.
        act(() => { store.dispatch(sseStatus({ ...ARMABLE_STATUS, update_latest_version: '9.10.0' } as never)) })
        act(() => { store.dispatch(setUpdateProgress({ step: 'done', detail: 'v9.9.9 installed' } as never)) })
        await waitFor(() => expect(screen.getByTestId('in-app-update-done')).toBeTruthy())
        // The next frame marks 9.9.9 installed, which is not the version offered now.
        act(() => {
          store.dispatch(sseStatus({
            ...ARMABLE_STATUS, update_latest_version: '9.10.0', update_restart_ready: true,
            update_restart_ready_version: '9.9.9', update_restart_ready_reason: 'staged',
          } as never))
        })
        await waitFor(() => expect(screen.getByTestId('in-app-update')).toBeTruthy())
        expect(screen.getByTestId('in-app-update-action')).not.toBeDisabled()
        expect(screen.queryByTestId('in-app-update-installed')).toBeNull()
      } finally {
        vi.useRealTimers()
      }
    })
  })

  it('leaves applying when the arm went away early and no update started', async () => {
    // A dismissed request, or a gateway that restarted and forgot the arm, also
    // answers armed:false before the deadline. Only an approval starts an apply,
    // so with no progress push in the grace window the panel must not sit on a
    // disabled "Applying" button forever.
    vi.useFakeTimers({ shouldAdvanceTime: true })
    try {
      const spy = stubFetch()
      spy.mockImplementation(async (input: unknown, init?: { method?: string }) => {
        const url = String(input)
        const body = url.includes('/api/update/arm') && init?.method === 'POST'
          ? { ok: true, armed: true, request_id: 'r1', version: '9.9.9', expires_in: 600, approve_command: 'kirocrew update approve' }
          : url.includes('/api/update/arm') ? { armed: false } : {}
        return {
          ok: true, status: 200, json: async () => body, text: async () => '',
          headers: new Headers({ 'content-type': 'application/json' }),
        }
      })
      const { APPLY_START_GRACE_MS } = await import('../pages/settings/AboutPanelUpdateFlow')
      store.dispatch(sseStatus({ ...ARMABLE_STATUS } as never))
      mountWeb()
      fireEvent.click(await screen.findByRole('button', { name: /update to v9\.9\.9/i }))
      await screen.findByTestId('in-app-update-armed')
      await advance(5100)
      await waitFor(() => expect(screen.getByTestId('in-app-update-applying')).toBeTruthy())
      // Installing has its progress line and nothing to press.
      expect(screen.queryByTestId('in-app-update-action')).toBeNull()
      await advance(APPLY_START_GRACE_MS + 100)
      await waitFor(() => expect(screen.getByTestId('in-app-update')).toBeTruthy())
      expect(screen.getByTestId('arm-ended-note')).toBeTruthy()
      expect(screen.getByRole('button', { name: /update to v9\.9\.9/i })).not.toBeDisabled()
    } finally {
      vi.useRealTimers()
    }
  })

  it('decides expiry vs approval by the absolute deadline, not the counter', async () => {
    // The wire cannot distinguish a consumed request from a TTL lapse: both
    // answer armed:false. A throttled background tab misses countdown ticks,
    // so only the absolute deadline separates "approval landed" (applying)
    // from "my own request expired" (expired).
    const { resolveUnarmedPhase } = await import('../pages/settings/AboutPanel')
    const deadline = 1_000_000
    expect(resolveUnarmedPhase(deadline, deadline - 1)).toBe('applying')
    expect(resolveUnarmedPhase(deadline, deadline)).toBe('expired')
    expect(resolveUnarmedPhase(deadline, deadline + 700_000)).toBe('expired')
  })

  it('clears a stale failed push when a fresh arm starts', async () => {
    // A prior attempt's `failed` progress push survives in the store. Without
    // clearing it on arm, the new armed panel is instantly bounced back to
    // the failure screen, making "Try again" a dead loop.
    stubFetch()
    store.dispatch(setUpdateProgress({ step: 'failed', detail: 'old failure' } as never))
    store.dispatch(sseStatus({ ...ARMABLE_STATUS } as never))
    mountWeb()
    fireEvent.click(await screen.findByRole('button', { name: /update to v9\.9\.9/i }))
    await screen.findByTestId('in-app-update-armed')
    expect(screen.queryByTestId('in-app-update-failed')).toBeNull()
    expect(store.getState().dashboard.updateProgress).toBeNull()
  })

  // These run on the dashboard's own client: its cached answers never go stale,
  // which is what a copy mounted later has to read past.
  const withProviders = (qc: QueryClient, ui: ReactNode) => (
    <Provider store={store}>
      <QueryClientProvider client={qc}>
        <MemoryRouter>{ui}</MemoryRouter>
      </QueryClientProvider>
    </Provider>
  )
  const isArmPost = (c: unknown[]) =>
    String(c[0]).includes('/api/update/arm') && (c[1] as { method?: string })?.method === 'POST'

  it('shows an arm another surface made instead of offering a second one', async () => {
    let serverArmed = false
    const spy = stubFetch({ armStatus: () => (serverArmed ? LIVE_ARM : { armed: false }) })
    store.dispatch(sseStatus({ ...ARMABLE_STATUS } as never))
    const qc = newQueryClient()
    // What's new arms the update, then closes.
    const whatsNew = render(withProviders(qc, <InAppUpdateFlow version="9.9.9" manualCommand="" />))
    await waitFor(() => expect(qc.getQueryData(['update-arm-status'])).toEqual({ armed: false }))
    serverArmed = true
    fireEvent.click(screen.getByRole('button', { name: /update to v9\.9\.9/i }))
    await screen.findByTestId('in-app-update-armed')
    whatsNew.unmount()

    // Settings > About mounts its own copy afterwards, while the gateway holds that arm.
    render(withProviders(qc, <AboutPanel />))
    const armed = await screen.findByTestId('in-app-update-armed')
    expect(within(armed).getByTestId('approve-command').textContent).toContain('kirocrew update approve')
    expect(spy.mock.calls.filter(isArmPost)).toHaveLength(1)
  })

  it('a second Update while an install runs is refused with the gateway\'s busy reason', async () => {
    // A one-click install started in another surface holds the update lock, so a
    // click here installs nothing twice and says why.
    stubFetch({ armRefusal: { code: 'arm_busy', error: 'an update is already being applied' } })
    store.dispatch(sseStatus({ ...ARMABLE_STATUS } as never))
    render(withProviders(newQueryClient(), <InAppUpdateFlow version="9.9.9" />))
    fireEvent.click(await screen.findByRole('button', { name: /update to v9\.9\.9/i }))
    expect((await screen.findByTestId('arm-error')).textContent).toMatch(/already being applied/)
  })

  it('a refused second Update leaves the running install\'s progress on screen', async () => {
    // The click clears only a PRIOR attempt's progress. While an install runs
    // its frames are the install's, and the gateway refuses the click.
    stubFetch({ armRefusal: { code: 'arm_busy', error: 'an update is already being applied' } })
    store.dispatch(sseStatus({ ...ARMABLE_STATUS } as never))
    act(() => { store.dispatch(setUpdateProgress({ step: 'building', detail: 'Building the new environment…' } as never)) })
    render(withProviders(newQueryClient(), <InAppUpdateFlow version="9.9.9" />))
    fireEvent.click(await screen.findByRole('button', { name: /update to v9\.9\.9/i }))
    await screen.findByTestId('arm-error')
    expect(store.getState().dashboard.updateProgress).toEqual({ step: 'building', detail: 'Building the new environment…' })
  })

  it('a new Update still clears a finished attempt\'s progress', async () => {
    stubFetch()
    store.dispatch(sseStatus({ ...ARMABLE_STATUS } as never))
    act(() => { store.dispatch(setUpdateProgress({ step: 'failed', detail: 'wheel SHA-256 mismatch' } as never)) })
    render(withProviders(newQueryClient(), <InAppUpdateFlow version="9.9.9" />))
    fireEvent.click(await screen.findByRole('button', { name: /update to v9\.9\.9/i }))
    await screen.findByTestId('in-app-update-armed')
    expect(store.getState().dashboard.updateProgress).toBeNull()
  })

  it('an adopted arm names the release the approval installs, not this copy\'s offer', async () => {
    // The arm's re-check armed 9.9.10 while this copy still offers 9.9.9.
    stubFetch({ armStatus: () => ({ ...LIVE_ARM, version: '9.9.10', version_display: '9.9.10' }) })
    store.dispatch(sseStatus({ ...ARMABLE_STATUS } as never))
    render(withProviders(newQueryClient(), <InAppUpdateFlow version="9.9.9" />))
    const line = (await screen.findByTestId('armed-version')).textContent
    expect(line).toMatch(/9\.9\.10/)
    expect(line).not.toMatch(/9\.9\.9(?!\d)/)
  })

  it('shows one copy\'s arm on another copy that is on screen at the same time', async () => {
    let serverArmed = false
    stubFetch({ armStatus: () => (serverArmed ? LIVE_ARM : { armed: false }) })
    const qc = newQueryClient()
    render(withProviders(qc, (
      <>
        <div data-testid="copy-a"><InAppUpdateFlow version="9.9.9" manualCommand="" /></div>
        <div data-testid="copy-b"><InAppUpdateFlow version="9.9.9" manualCommand="" /></div>
      </>
    )))
    // Both idle copies have read "nothing armed" before the click.
    await waitFor(() => expect(qc.getQueryData(['update-arm-status'])).toEqual({ armed: false }))
    serverArmed = true
    const copyA = screen.getByTestId('copy-a')
    const copyB = screen.getByTestId('copy-b')
    fireEvent.click(within(copyA).getByRole('button', { name: /update to v9\.9\.9/i }))

    await waitFor(() => expect(within(copyB).getByTestId('in-app-update-armed')).toBeTruthy())
    expect(within(copyB).getByTestId('approve-command').textContent).toContain('kirocrew update approve')
    // The copy that armed is waiting for the approval: the earlier "nothing armed"
    // read is not taken for that approval landing.
    expect(within(copyA).getByTestId('in-app-update-armed')).toBeTruthy()
  })

  it('shows an adopted arm instead of an earlier attempt\'s failure', async () => {
    // A failed apply's progress stays in the store (a new tab reads it off the
    // status), but a live arm postdates that attempt.
    stubFetch({ armStatus: () => LIVE_ARM })
    store.dispatch(setUpdateProgress({ step: 'failed', detail: 'old failure' } as never))
    try {
      render(withProviders(newQueryClient(), <InAppUpdateFlow version="9.9.9" manualCommand="" />))
      await waitFor(() => expect(store.getState().dashboard.updateProgress).toBeNull())
      const armed = await screen.findByTestId('in-app-update-armed')
      expect(within(armed).getByTestId('approve-command').textContent).toContain('kirocrew update approve')
      expect(screen.queryByTestId('in-app-update-failed')).toBeNull()
    } finally {
      store.dispatch(setUpdateProgress(null))
    }
  })

  it('does not take a read that began before the arm for its approval', async () => {
    // The mount-time read is still out when the click arms; its `armed: false`
    // predates the arm, so landing after it would read as the approval.
    vi.useFakeTimers({ shouldAdvanceTime: true })
    try {
      let releaseMountRead!: (body: unknown) => void
      const mountRead = new Promise(resolve => { releaseMountRead = resolve })
      let reads = 0
      stubFetch({ armStatus: () => (reads++ === 0 ? mountRead : LIVE_ARM) })
      const qc = newQueryClient()
      render(withProviders(qc, <InAppUpdateFlow version="9.9.9" manualCommand="" />))
      fireEvent.click(screen.getByRole('button', { name: /update to v9\.9\.9/i }))
      await screen.findByTestId('in-app-update-armed')
      releaseMountRead({ armed: false })

      // The next liveness poll still finds the arm, and the panel is still waiting.
      await advance(5100)
      await waitFor(() => expect(qc.getQueryData(['update-arm-status'])).toEqual(LIVE_ARM))
      expect(screen.getByTestId('in-app-update-armed')).toBeTruthy()
      expect(screen.getByTestId('approve-command').textContent).toContain('kirocrew update approve')
    } finally {
      vi.useRealTimers()
    }
  })

  it('says the approval status is unreachable after three failed polls of a 503, not before', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    try {
      const spy = stubFetch({ armStatus: () => ({ armed: false }) })
      const live = spy.getMockImplementation()!
      const qc = newQueryClient()
      render(withProviders(qc, <InAppUpdateFlow version="9.9.9" manualCommand="" />))
      await waitFor(() => expect(qc.getQueryData(['update-arm-status'])).toEqual({ armed: false }))
      fireEvent.click(screen.getByRole('button', { name: /update to v9\.9\.9/i }))
      await screen.findByTestId('in-app-update-armed')

      // From here every arm-status read is refused, as the gateway answers when
      // it cannot read its update state; each poll is one read plus one retry.
      const body = JSON.stringify({ error: 'update state unavailable', code: 'update_state_unavailable' })
      let failedReads = 0
      spy.mockImplementation(async (input: unknown, init?: { method?: string }) => {
        if (!String(input).includes('/api/update/arm') || init?.method === 'POST') return live(input, init)
        failedReads += 1
        return {
          ok: false, status: 503,
          json: async () => JSON.parse(body),
          text: async () => body,
          headers: new Headers({ 'content-type': 'application/json' }),
        } as never
      })
      const pollsFailed = async (polls: number) => {
        const settled = () => failedReads === polls * 2 && qc.getQueryState(['update-arm-status'])?.fetchStatus === 'idle'
        // Bounded: 20 s of fake time (four 5 s poll intervals), in quarter-second steps.
        for (let step = 0; step < 80 && !settled(); step++) await advance(250)
        expect(failedReads).toBe(polls * 2)
        expect(qc.getQueryState(['update-arm-status'])?.fetchStatus).toBe('idle')
        await act(async () => {})
      }

      await pollsFailed(2)
      expect(screen.queryByTestId('arm-poll-error')).toBeNull()
      await pollsFailed(3)
      expect(await screen.findByTestId('arm-poll-error')).toBeTruthy()
      expect(screen.getByTestId('in-app-update-armed')).toBeTruthy()
    } finally {
      vi.useRealTimers()
    }
  })

  it('hands the agent the failed read\'s report, also while the next poll is out', async () => {
    __resetErrorJournalForTests()
    vi.useFakeTimers({ shouldAdvanceTime: true })
    try {
      const spy = stubFetch({ armStatus: () => ({ armed: false }) })
      const live = spy.getMockImplementation()!
      const qc = newQueryClient()
      render(withProviders(qc, <InAppUpdateFlow version="9.9.9" manualCommand="" />))
      await waitFor(() => expect(qc.getQueryData(['update-arm-status'])).toEqual({ armed: false }))
      fireEvent.click(screen.getByRole('button', { name: /update to v9\.9\.9/i }))
      await screen.findByTestId('in-app-update-armed')

      // Three polls of one read plus one retry are refused; the fourth poll's read
      // never answers, and React Query clears `failureReason` when a poll starts.
      const body = JSON.stringify({ error: 'update state unavailable', code: 'update_state_unavailable' })
      let reads = 0
      spy.mockImplementation(async (input: unknown, init?: { method?: string }) => {
        if (!String(input).includes('/api/update/arm') || init?.method === 'POST') return live(input, init)
        reads += 1
        if (reads > 6) return new Promise(() => {}) as never
        return {
          ok: false, status: 503,
          json: async () => JSON.parse(body),
          text: async () => body,
          headers: new Headers({ 'content-type': 'application/json' }),
        } as never
      })
      // Bounded: 25 s of fake time (five 5 s poll intervals), in quarter-second steps.
      for (let step = 0; step < 100 && reads < 7; step++) await advance(250)
      expect(reads).toBe(7)
      expect(qc.getQueryState(['update-arm-status'])?.fetchFailureReason).toBeNull()
      const err = await screen.findByTestId('arm-poll-error')
      fireEvent.click(within(err).getByRole('button', { name: 'Ask the agent' }))
      const prompt = consumeChatHandoff() ?? ''
      expect(prompt).toContain('HTTP 503')
      expect(prompt).toContain('update_state_unavailable')
    } finally {
      vi.useRealTimers()
    }
  })

  it('reads the arm again on Try again, so an arm made by another copy\'s retry shows', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    try {
      let server: unknown = { armed: false }
      const spy = stubFetch({ armStatus: () => server })
      const qc = newQueryClient()
      render(withProviders(qc, <div data-testid="about"><InAppUpdateFlow version="9.9.9" manualCommand="" /></div>))
      const overlayRoot = render(withProviders(qc, <div data-testid="overlay"><InAppUpdateFlow version="9.9.9" manualCommand="" /></div>))
      const about = screen.getByTestId('about')
      const overlay = screen.getByTestId('overlay')
      await waitFor(() => expect(qc.getQueryData(['update-arm-status'])).toEqual({ armed: false }))

      // About arms, the overlay shows that arm, the approval lands, and the apply fails.
      server = LIVE_ARM
      fireEvent.click(within(about).getByRole('button', { name: /update to v9\.9\.9/i }))
      await waitFor(() => expect(within(overlay).getByTestId('in-app-update-armed')).toBeTruthy())
      server = { armed: false }
      await advance(5100)
      await waitFor(() => expect(within(about).getByTestId('in-app-update-applying')).toBeTruthy())
      await waitFor(() => expect(within(overlay).getByTestId('in-app-update-applying')).toBeTruthy())
      act(() => { store.dispatch(setUpdateProgress({ step: 'failed', detail: 'wheel SHA-256 mismatch' } as never)) })
      await waitFor(() => expect(within(about).getByTestId('in-app-update-failed')).toBeTruthy())
      await waitFor(() => expect(within(overlay).getByTestId('in-app-update-failed')).toBeTruthy())

      // The overlay retries and arms again, then closes.
      fireEvent.click(within(overlay).getByRole('button', { name: /try again/i }))
      server = LIVE_ARM
      fireEvent.click(within(overlay).getByRole('button', { name: /update to v9\.9\.9/i }))
      await waitFor(() => expect(within(overlay).getByTestId('in-app-update-armed')).toBeTruthy())
      overlayRoot.unmount()

      // Try again in About, later than every answer already cached.
      vi.setSystemTime(Date.now() + 1000)
      fireEvent.click(within(about).getByRole('button', { name: /try again/i }))
      await waitFor(() => expect(within(about).getByTestId('in-app-update-armed')).toBeTruthy())
      expect(within(about).getByTestId('approve-command').textContent).toContain('kirocrew update approve')
      expect(spy.mock.calls.filter(isArmPost)).toHaveLength(2)
    } finally {
      vi.useRealTimers()
      store.dispatch(setUpdateProgress(null))
    }
  })

  it('shows an arm made elsewhere after this copy\'s own arm expired', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    try {
      let server: unknown = { armed: false }
      const spy = stubFetch({ armStatus: () => server })
      const qc = newQueryClient()
      render(withProviders(qc, <div data-testid="about"><InAppUpdateFlow version="9.9.9" manualCommand="" /></div>))
      const about = screen.getByTestId('about')
      await waitFor(() => expect(qc.getQueryData(['update-arm-status'])).toEqual({ armed: false }))
      fireEvent.click(within(about).getByRole('button', { name: /update to v9\.9\.9/i }))
      await within(about).findByTestId('in-app-update-armed')

      // The arm lapses unapproved. The cache still holds this copy's own live
      // answer from before the lapse, which must not bring it back.
      vi.setSystemTime(Date.now() + 601_000)
      await advance(1000)
      await within(about).findByTestId('arm-expired-note')

      // The update-found dialog opens, reads "nothing armed", arms, and closes.
      const dialogRoot = render(withProviders(qc, <div data-testid="dialog"><InAppUpdateFlow version="9.9.9" manualCommand="" /></div>))
      await waitFor(() => expect(qc.getQueryData(['update-arm-status'])).toEqual({ armed: false }))
      expect(within(about).getByTestId('arm-expired-note')).toBeTruthy()
      expect(within(about).queryByTestId('in-app-update-armed')).toBeNull()
      server = LIVE_ARM
      fireEvent.click(within(screen.getByTestId('dialog')).getByRole('button', { name: /update to v9\.9\.9/i }))
      await waitFor(() => expect(within(about).getByTestId('in-app-update-armed')).toBeTruthy())
      dialogRoot.unmount()

      expect(within(about).getByTestId('approve-command').textContent).toContain('kirocrew update approve')
      expect(spy.mock.calls.filter(isArmPost)).toHaveLength(2)
    } finally {
      vi.useRealTimers()
    }
  })

  it('reads the arm again when its own arm ends without an update', async () => {
    // An arm made outside this client (another tab) writes no seed here, so the
    // copy only learns of it by reading again as the offer comes back.
    vi.useFakeTimers({ shouldAdvanceTime: true })
    try {
      let server: unknown = { armed: false }
      const spy = stubFetch({ armStatus: () => server })
      const { APPLY_START_GRACE_MS } = await import('../pages/settings/AboutPanelUpdateFlow')
      const qc = newQueryClient()
      render(withProviders(qc, <InAppUpdateFlow version="9.9.9" manualCommand="" />))
      await waitFor(() => expect(qc.getQueryData(['update-arm-status'])).toEqual({ armed: false }))
      fireEvent.click(screen.getByRole('button', { name: /update to v9\.9\.9/i }))
      await screen.findByTestId('in-app-update-armed')

      // The arm goes away before its deadline with no apply, and another tab arms.
      await advance(5100)
      await screen.findByTestId('in-app-update-applying')
      server = LIVE_ARM
      await advance(APPLY_START_GRACE_MS + 100)

      await screen.findByTestId('in-app-update-armed')
      expect(screen.getByTestId('approve-command').textContent).toContain('kirocrew update approve')
      expect(spy.mock.calls.filter(isArmPost)).toHaveLength(1)
    } finally {
      vi.useRealTimers()
    }
  })

  it('offers the update with one line and one button: no intro, no installer fold-out', async () => {
    stubFetch()
    store.dispatch(sseStatus({ ...ARMABLE_STATUS } as never))
    mountWeb()

    const flow = await screen.findByTestId('in-app-update')
    expect(flow.querySelector('details')).toBeNull()
    expect(flow.textContent).not.toContain('curl -fsSL')
    expect(flow.querySelectorAll('p')).toHaveLength(0)
    expect(within(flow).getAllByRole('button')).toHaveLength(1)
  })
})
